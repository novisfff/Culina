from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from threading import Event, Thread
from typing import Any, Literal

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.models.domain import AIImageGenerationJob, AIMessage, MediaAsset
from app.services.media import (
    MEDIA_GC_DELETING_ENTITY_TYPE,
    _object_key_from_public_url,
    _remove_object,
)
from app.services.media_references import media_reference_id

logger = logging.getLogger(__name__)

PROTECTED_IMAGE_JOB_ACTIVE_STATUSES = ("queued", "running")
PROTECTED_IMAGE_JOB_RETRYABLE_ERROR = "image_bind_failed"
_GC_MAX_SCAN_MULTIPLIER = 10
_GC_MIN_SCAN_CEILING = 500


@dataclass(frozen=True, slots=True)
class MediaGcSweepResult:
    scanned_candidates: int = 0
    deleted_assets: int = 0
    deleted_objects: int = 0
    skipped_shared_objects: int = 0
    failed_objects: int = 0
    reattached_assets: int = 0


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


def _variant_byte_sizes_by_key(variants: dict[str, Any] | None) -> dict[str, int]:
    if not isinstance(variants, dict):
        return {}
    sizes: dict[str, int] = {}
    for value in variants.values():
        if not isinstance(value, dict):
            continue
        url = value.get("url")
        byte_size = value.get("byte_size")
        if isinstance(url, str) and isinstance(byte_size, int) and byte_size > 0:
            object_key = _object_key_from_public_url(url)
            if object_key:
                sizes[object_key] = byte_size
    return sizes


def _protected_image_job_predicate(family_id_expr: Any, media_id_expr: Any):
    """Mirror ``image_job_can_retry`` plus active statuses so GC never deletes
    assets required by queued, running, or retryable AI image jobs.
    """
    return and_(
        AIImageGenerationJob.family_id == family_id_expr,
        or_(
            AIImageGenerationJob.status.in_(PROTECTED_IMAGE_JOB_ACTIVE_STATUSES),
            and_(
                AIImageGenerationJob.status == "failed",
                or_(
                    AIImageGenerationJob.error_code.is_(None),
                    ~AIImageGenerationJob.error_code.startswith("model_usage_", autoescape=True),
                ),
                or_(
                    and_(
                        AIImageGenerationJob.generated_media_id.is_not(None),
                        AIImageGenerationJob.error_code == PROTECTED_IMAGE_JOB_RETRYABLE_ERROR,
                    ),
                    AIImageGenerationJob.provider_execution_status == "confirmed_not_executed",
                ),
            ),
        ),
        or_(
            AIImageGenerationJob.reference_media_id == media_id_expr,
            AIImageGenerationJob.generated_media_id == media_id_expr,
            AIImageGenerationJob.replace_anchor_media_id == media_id_expr,
        ),
    )


def _is_referenced_by_protected_image_job(
    db: Session,
    *,
    family_id: str,
    media_id: str,
) -> bool:
    protected_job_id = db.scalar(
        select(AIImageGenerationJob.id)
        .where(_protected_image_job_predicate(family_id, media_id))
        .limit(1)
        .with_for_update(read=True)
    )
    return protected_job_id is not None


def _extract_image_media_ids_from_parts(parts: object) -> set[str]:
    if not isinstance(parts, list):
        return set()
    ids: set[str] = set()
    for part in parts:
        if not isinstance(part, dict) or part.get("type") != "image":
            continue
        image = part.get("image")
        if not isinstance(image, dict):
            continue
        direct_id = str(image.get("media_id") or "").strip()
        if direct_id:
            ids.add(direct_id)
        ref_id = media_reference_id(image.get("asset"))
        if ref_id:
            ids.add(ref_id)
    return ids


def _message_parts_reference_media_id(parts: object, media_id: str) -> bool:
    return media_id in _extract_image_media_ids_from_parts(parts)


def _family_ai_message_media_refs(db: Session, *, family_id: str) -> dict[str, str]:
    """Load ``media_id -> message_id`` once per family per GC sweep."""
    refs: dict[str, str] = {}
    rows = db.execute(
        select(AIMessage.id, AIMessage.parts).where(AIMessage.family_id == family_id)
    ).all()
    for message_id, parts in rows:
        for media_id in _extract_image_media_ids_from_parts(parts):
            refs.setdefault(media_id, message_id)
    return refs


def _lock_confirm_ai_message_reference(
    db: Session,
    *,
    family_id: str,
    message_id: str,
    media_id: str,
) -> str | None:
    """Acquire a PK ``FOR SHARE`` lock on one candidate AIMessage and verify it
    still references ``media_id``.

    Locking ``AIMessage`` by primary key BEFORE locking ``MediaAsset`` matches
    ``purge_ai_conversation_user_data`` (``AIMessage -> MediaAsset``) and never
    scans ``ix_ai_messages_family_id`` (so it cannot block new message inserts).
    """
    row = db.execute(
        select(AIMessage.id, AIMessage.parts)
        .where(
            AIMessage.family_id == family_id,
            AIMessage.id == message_id,
        )
        .with_for_update(read=True)
    ).first()
    if row is None:
        return None
    confirmed_id, parts = row
    if _message_parts_reference_media_id(parts, media_id):
        return confirmed_id
    return None


def _is_referenced_by_any_ai_message(
    db: Session,
    *,
    family_id: str,
    media_id: str,
) -> bool:
    parts_rows = db.scalars(
        select(AIMessage.parts).where(AIMessage.family_id == family_id)
    )
    return any(_message_parts_reference_media_id(parts, media_id) for parts in parts_rows)


def _find_orphan_candidates(
    db: Session,
    *,
    cutoff: datetime,
    limit: int,
    after_cursor: tuple[datetime, str] | None = None,
) -> list[tuple[str, str, str, datetime, bool]]:
    protected_job_exists = exists(
        select(1).where(
            _protected_image_job_predicate(MediaAsset.family_id, MediaAsset.id)
        )
    )
    statement = (
        select(
            MediaAsset.id,
            MediaAsset.family_id,
            MediaAsset.file_path,
            MediaAsset.created_at,
            MediaAsset.entity_type,
        )
        .where(
            or_(
                and_(
                    MediaAsset.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE,
                    MediaAsset.entity_id.is_(None),
                ),
                and_(
                    MediaAsset.entity_type.is_(None),
                    MediaAsset.entity_id.is_(None),
                    or_(
                        and_(MediaAsset.detached_at.is_not(None), MediaAsset.detached_at < cutoff),
                        and_(MediaAsset.detached_at.is_(None), MediaAsset.created_at < cutoff),
                    ),
                    ~protected_job_exists,
                ),
            )
        )
        .order_by(MediaAsset.created_at.asc(), MediaAsset.id.asc())
        .limit(limit)
    )
    if after_cursor is not None:
        cursor_created_at, cursor_id = after_cursor
        statement = statement.where(
            or_(
                MediaAsset.created_at > cursor_created_at,
                and_(MediaAsset.created_at == cursor_created_at, MediaAsset.id > cursor_id),
            )
        )
    return [
        (row[0], row[1], row[2], row[3], row[4] == MEDIA_GC_DELETING_ENTITY_TYPE)
        for row in db.execute(statement).all()
    ]


def _handoff_shared_size_bytes(
    *,
    candidate: MediaAsset,
    other_rows: list[MediaAsset],
    keys_to_remove: list[str],
) -> None:
    if not other_rows or not candidate.size_bytes or candidate.size_bytes <= 0:
        return
    if any((row.size_bytes or 0) > 0 for row in other_rows):
        return
    live_siblings = [
        row for row in other_rows if row.entity_type != MEDIA_GC_DELETING_ENTITY_TYPE
    ]
    target = live_siblings[0] if live_siblings else other_rows[0]
    variant_sizes = _variant_byte_sizes_by_key(candidate.variants)
    removed_variant_bytes = sum(
        variant_sizes.get(key, 0)
        for key in keys_to_remove
        if key != candidate.file_path
    )
    retained_bytes = max(0, int(candidate.size_bytes) - removed_variant_bytes)
    if retained_bytes > 0:
        target.size_bytes = retained_bytes
        candidate.size_bytes = max(0, int(candidate.size_bytes) - retained_bytes)


def _claim_single_orphan(
    session_factory,
    *,
    asset_id: str,
    family_id: str,
    file_path: str,
    cutoff: datetime,
    already_deleting: bool,
    hinted_ai_message_id: str | None = None,
) -> tuple[Literal["skip", "reattached", "deleted", "claimed"], list[str], int]:
    """Verify and claim one orphan DB row under deterministic locking.

    Lock order is strictly
    ``AIImageGenerationJob (FOR SHARE) -> AIMessage PK (FOR SHARE) -> MediaAsset (FOR UPDATE)``,
    matching both ``ImageGenerationWorker._bind_persisted_generated_image`` and
    ``purge_ai_conversation_user_data`` so concurrent retries, conversation
    cleanups, and GC sweeps never deadlock on MySQL InnoDB.

    When an orphan row is still referenced by a live ``AIMessage`` image part
    (e.g. a chat attachment bound to a Food and later removed from the Food),
    GC heals its binding back to ``entity_type="ai_message"`` so it leaves the
    orphan index permanently and never starves subsequent sweeps.

    When storage objects must be removed, the row is transitioned to the
    inaccessible ``MEDIA_GC_DELETING_ENTITY_TYPE`` tombstone and committed
    before external storage RPCs run. That guarantees:
      1. No DB row locks are held across MinIO/filesystem deletion calls.
      2. Concurrent callers cannot read or re-bind the asset mid-deletion.
      3. Transient storage failures keep the tombstone so subsequent sweeps retry.
    """
    cutoff_utc = _as_utc(cutoff)
    keys_to_remove: list[str] = []
    shared_skipped = 0

    with session_factory() as db:
        with db.begin():
            confirmed_ai_message_id: str | None = None
            if not already_deleting:
                if _is_referenced_by_protected_image_job(
                    db,
                    family_id=family_id,
                    media_id=asset_id,
                ):
                    return "skip", [], 0
                if hinted_ai_message_id is not None:
                    confirmed_ai_message_id = _lock_confirm_ai_message_reference(
                        db,
                        family_id=family_id,
                        message_id=hinted_ai_message_id,
                        media_id=asset_id,
                    )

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
                return "skip", [], 0

            is_tombstone = (
                candidate.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE
                and candidate.entity_id is None
            )
            if not is_tombstone:
                if already_deleting:
                    return "skip", [], 0
                if candidate.entity_type is not None or candidate.entity_id is not None:
                    return "skip", [], 0
                effective_orphan_at = candidate.detached_at or candidate.created_at
                if _as_utc(effective_orphan_at) >= cutoff_utc:
                    return "skip", [], 0
                if confirmed_ai_message_id is not None:
                    candidate.entity_type = "ai_message"
                    candidate.entity_id = confirmed_ai_message_id
                    candidate.detached_at = None
                    return "reattached", [], 0
                if hinted_ai_message_id is not None and _is_referenced_by_any_ai_message(
                    db,
                    family_id=candidate.family_id,
                    media_id=candidate.id,
                ):
                    # Hinted message was concurrently purged, but another live
                    # message still references this asset; skip and let the next
                    # sweep heal against that message under proper lock order.
                    return "skip", [], 0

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

            _handoff_shared_size_bytes(
                candidate=candidate,
                other_rows=other_rows,
                keys_to_remove=keys_to_remove,
            )

            if not keys_to_remove:
                db.delete(candidate)
                return "deleted", [], shared_skipped

            candidate.entity_type = MEDIA_GC_DELETING_ENTITY_TYPE
            candidate.entity_id = None

    return "claimed", keys_to_remove, shared_skipped


def _finalize_claimed_orphan(
    session_factory,
    *,
    asset_id: str,
    family_id: str,
) -> bool:
    with session_factory() as db:
        with db.begin():
            candidate = db.scalar(
                select(MediaAsset)
                .where(
                    MediaAsset.family_id == family_id,
                    MediaAsset.id == asset_id,
                )
                .with_for_update()
            )
            if (
                candidate is None
                or candidate.entity_type != MEDIA_GC_DELETING_ENTITY_TYPE
                or candidate.entity_id is not None
            ):
                return False
            db.delete(candidate)
    return True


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
    limit = max(
        1,
        batch_size
        if batch_size is not None
        else int(getattr(settings, "media_gc_batch_size", 100)),
    )
    current = now if now is not None else utcnow()
    cutoff = current - timedelta(hours=ttl_hours)

    scanned_candidates = 0
    deleted_assets = 0
    deleted_objects = 0
    skipped_shared_objects = 0
    failed_objects = 0
    reattached_assets = 0
    actioned_assets = 0
    max_scans = max(limit * _GC_MAX_SCAN_MULTIPLIER, _GC_MIN_SCAN_CEILING)
    cursor: tuple[datetime, str] | None = None
    ai_message_refs_by_family: dict[str, dict[str, str]] = {}

    while actioned_assets < limit and scanned_candidates < max_scans:
        page_limit = min(limit, max_scans - scanned_candidates)
        with session_factory() as db:
            candidates = _find_orphan_candidates(
                db,
                cutoff=cutoff,
                limit=page_limit,
                after_cursor=cursor,
            )
            missing_families = {
                family_id
                for _asset_id, family_id, _fp, _created_at, already_deleting in candidates
                if not already_deleting and family_id not in ai_message_refs_by_family
            }
            for fam_id in missing_families:
                ai_message_refs_by_family[fam_id] = _family_ai_message_media_refs(
                    db,
                    family_id=fam_id,
                )
        if not candidates:
            break

        for asset_id, family_id, file_path, created_at, already_deleting in candidates:
            cursor = (created_at, asset_id)
            scanned_candidates += 1
            hinted_message_id = (
                None
                if already_deleting
                else ai_message_refs_by_family.get(family_id, {}).get(asset_id)
            )
            try:
                action, keys_to_remove, shared_skipped = _claim_single_orphan(
                    session_factory,
                    asset_id=asset_id,
                    family_id=family_id,
                    file_path=file_path,
                    cutoff=cutoff,
                    already_deleting=already_deleting,
                    hinted_ai_message_id=hinted_message_id,
                )
            except SQLAlchemyError:
                logger.warning(
                    "Transient DB error while claiming orphan media asset id=%s; skipping",
                    asset_id,
                    exc_info=True,
                )
                continue

            skipped_shared_objects += shared_skipped
            if action == "reattached":
                reattached_assets += 1
                continue
            if action == "skip":
                continue

            actioned_assets += 1
            if action == "deleted":
                deleted_assets += 1
                if actioned_assets >= limit:
                    break
                continue

            all_removed = True
            for object_key in keys_to_remove:
                try:
                    if _remove_object(object_key, ignore_errors=False):
                        deleted_objects += 1
                except Exception:
                    all_removed = False
                    failed_objects += 1
                    logger.warning(
                        "Failed to delete orphaned media object key=%s; keeping tombstone for retry",
                        object_key,
                        exc_info=True,
                    )

            if all_removed:
                try:
                    if _finalize_claimed_orphan(
                        session_factory,
                        asset_id=asset_id,
                        family_id=family_id,
                    ):
                        deleted_assets += 1
                except SQLAlchemyError:
                    logger.warning(
                        "Failed to finalize deleted media asset id=%s; will retry next sweep",
                        asset_id,
                        exc_info=True,
                    )

            if actioned_assets >= limit:
                break

    return MediaGcSweepResult(
        scanned_candidates=scanned_candidates,
        deleted_assets=deleted_assets,
        deleted_objects=deleted_objects,
        skipped_shared_objects=skipped_shared_objects,
        failed_objects=failed_objects,
        reattached_assets=reattached_assets,
    )


class MediaGarbageCollector:
    def __init__(self, *, session_factory=SessionLocal) -> None:
        self._session_factory = session_factory
        self._stop = Event()
        self._thread: Thread | None = None

    def run_once(self) -> MediaGcSweepResult:
        result = collect_orphan_media_assets(session_factory=self._session_factory)
        if result.deleted_assets or result.failed_objects:
            logger.info(
                "Media GC sweep deleted_assets=%s deleted_objects=%s skipped_shared=%s failed_objects=%s",
                result.deleted_assets,
                result.deleted_objects,
                result.skipped_shared_objects,
                result.failed_objects,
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
