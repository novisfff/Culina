from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from threading import Event, Thread
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.models.domain import AIImageGenerationJob, MediaAsset
from app.services.media import _object_key_from_public_url, _remove_object

logger = logging.getLogger(__name__)

PROTECTED_IMAGE_JOB_ACTIVE_STATUSES = ("queued", "running")
PROTECTED_IMAGE_JOB_RETRYABLE_ERROR = "image_bind_failed"


@dataclass(frozen=True, slots=True)
class MediaGcSweepResult:
    scanned_candidates: int = 0
    deleted_assets: int = 0
    deleted_objects: int = 0
    skipped_shared_objects: int = 0


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _variant_object_keys(variants: dict[str, Any] | None) -> set[str]:
    if not isinstance(variants, dict):
        return set()
    keys: set[str] = set()
    for value in variants.values():
        if not isinstance(value, dict):
            continue
        url = value.get("url")
        if isinstance(url, str):
            object_key = _object_key_from_public_url(url)
            if object_key:
                keys.add(object_key)
    return keys


def _is_referenced_by_protected_image_job(
    db: Session,
    *,
    family_id: str,
    media_id: str,
) -> bool:
    protected_job_id = db.scalar(
        select(AIImageGenerationJob.id)
        .where(
            AIImageGenerationJob.family_id == family_id,
            or_(
                AIImageGenerationJob.status.in_(PROTECTED_IMAGE_JOB_ACTIVE_STATUSES),
                and_(
                    AIImageGenerationJob.status == "failed",
                    AIImageGenerationJob.error_code == PROTECTED_IMAGE_JOB_RETRYABLE_ERROR,
                ),
            ),
            or_(
                AIImageGenerationJob.reference_media_id == media_id,
                AIImageGenerationJob.generated_media_id == media_id,
                AIImageGenerationJob.replace_anchor_media_id == media_id,
            ),
        )
        .limit(1)
        .with_for_update(read=True)
    )
    return protected_job_id is not None


def _find_orphan_candidates(
    db: Session,
    *,
    cutoff: datetime,
    limit: int,
) -> list[tuple[str, str, str]]:
    statement = (
        select(MediaAsset.id, MediaAsset.family_id, MediaAsset.file_path)
        .where(
            MediaAsset.entity_type.is_(None),
            MediaAsset.entity_id.is_(None),
            or_(
                and_(MediaAsset.detached_at.is_not(None), MediaAsset.detached_at < cutoff),
                and_(MediaAsset.detached_at.is_(None), MediaAsset.created_at < cutoff),
            ),
        )
        .order_by(MediaAsset.created_at.asc(), MediaAsset.id.asc())
        .limit(limit)
    )
    return [(row[0], row[1], row[2]) for row in db.execute(statement).all()]


def _collect_single_orphan(
    session_factory,
    *,
    asset_id: str,
    family_id: str,
    file_path: str,
    cutoff: datetime,
) -> tuple[bool, list[str], int]:
    """Delete one verified orphan DB row under deterministic file_path locking.

    Returns ``(deleted_row, storage_keys_to_remove_after_commit, shared_keys_skipped)``.
    Storage deletion happens strictly AFTER the DB transaction commits so a DB
    failure never destroys live objects and DB row locks are never held across
    external storage RPCs.
    """
    cutoff_utc = _as_utc(cutoff)
    keys_to_remove: list[str] = []
    shared_skipped = 0

    with session_factory() as db:
        with db.begin():
            # Lock every MediaAsset row sharing (family_id, file_path) in
            # deterministic ascending ID order to make multi-worker ref-counting
            # deadlock-free and race-free.
            sibling_rows = list(
                db.scalars(
                    select(MediaAsset)
                    .where(
                        MediaAsset.family_id == family_id,
                        MediaAsset.file_path == file_path,
                    )
                    .order_by(MediaAsset.id.asc())
                    .with_for_update()
                )
            )
            candidate = next((row for row in sibling_rows if row.id == asset_id), None)
            if candidate is None:
                return False, [], 0
            if candidate.entity_type is not None or candidate.entity_id is not None:
                return False, [], 0
            effective_orphan_at = candidate.detached_at or candidate.created_at
            if _as_utc(effective_orphan_at) >= cutoff_utc:
                return False, [], 0
            if _is_referenced_by_protected_image_job(
                db,
                family_id=candidate.family_id,
                media_id=candidate.id,
            ):
                return False, [], 0

            other_rows = [row for row in sibling_rows if row.id != candidate.id]
            other_variant_keys: set[str] = set()
            for row in other_rows:
                other_variant_keys.update(_variant_object_keys(row.variants))

            for variant_key in sorted(_variant_object_keys(candidate.variants)):
                if variant_key in other_variant_keys:
                    shared_skipped += 1
                else:
                    keys_to_remove.append(variant_key)

            if candidate.file_path:
                if other_rows:
                    shared_skipped += 1
                else:
                    keys_to_remove.append(candidate.file_path)

            db.delete(candidate)

    return True, keys_to_remove, shared_skipped


def collect_orphan_media_assets(
    *,
    session_factory=SessionLocal,
    orphan_ttl_hours: int | None = None,
    batch_size: int | None = None,
    now: datetime | None = None,
) -> MediaGcSweepResult:
    settings = get_settings()
    ttl_hours = (
        orphan_ttl_hours
        if orphan_ttl_hours is not None
        else int(getattr(settings, "media_gc_orphan_ttl_hours", 24))
    )
    limit = (
        batch_size
        if batch_size is not None
        else int(getattr(settings, "media_gc_batch_size", 100))
    )
    current = now if now is not None else utcnow()
    cutoff = current - timedelta(hours=ttl_hours)

    with session_factory() as db:
        candidates = _find_orphan_candidates(db, cutoff=cutoff, limit=limit)

    deleted_assets = 0
    deleted_objects = 0
    skipped_shared_objects = 0

    for asset_id, family_id, file_path in candidates:
        deleted, keys_to_remove, shared_skipped = _collect_single_orphan(
            session_factory,
            asset_id=asset_id,
            family_id=family_id,
            file_path=file_path,
            cutoff=cutoff,
        )
        skipped_shared_objects += shared_skipped
        if not deleted:
            continue
        deleted_assets += 1
        for object_key in keys_to_remove:
            try:
                _remove_object(object_key)
                deleted_objects += 1
            except Exception:
                logger.warning(
                    "Failed to delete orphaned media object key=%s after DB cleanup",
                    object_key,
                    exc_info=True,
                )

    return MediaGcSweepResult(
        scanned_candidates=len(candidates),
        deleted_assets=deleted_assets,
        deleted_objects=deleted_objects,
        skipped_shared_objects=skipped_shared_objects,
    )


class MediaGarbageCollector:
    def __init__(self, *, session_factory=SessionLocal) -> None:
        self._session_factory = session_factory
        self._stop = Event()
        self._thread: Thread | None = None

    def run_once(self) -> MediaGcSweepResult:
        result = collect_orphan_media_assets(session_factory=self._session_factory)
        if result.deleted_assets:
            logger.info(
                "Media GC sweep deleted_assets=%s deleted_objects=%s skipped_shared=%s",
                result.deleted_assets,
                result.deleted_objects,
                result.skipped_shared_objects,
            )
        return result

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("Media garbage collection sweep failed")
            interval = int(getattr(get_settings(), "media_gc_interval_seconds", 3600))
            self._stop.wait(max(1, interval))

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = Thread(target=self._loop, name="media-garbage-collector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
