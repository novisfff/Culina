from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from typing import Any, Callable

from sqlalchemy import and_, case, exists, or_, select
from sqlalchemy.orm import Session, aliased, selectinload

from app.core.config import get_settings
from app.core.enums import (
    FamilyModelSearchProfileStatus,
    ModelUsageExecutionCertainty,
)
from app.core.utils import create_id, utcnow
from app.db.session import SessionLocal
from app.models.domain import Food, FoodPlanItem, Ingredient, Recipe, SearchDocument, SearchIndexJob
from app.models.family_model_settings import (
    FamilyModelSettings,
    FamilySearchProfile,
    FamilySearchProfileDocument,
)
from app.models.model_usage import ModelUsageEvent
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.model_usage.errors import ModelUsageError
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import EmbeddingUsageSnapshot, ResolvedSearchProfile
from app.repos.family_model_settings.profiles import (
    get_family_model_settings,
    lock_family_model_settings,
)
from app.repos.family_model_settings.search_profiles import (
    candidate_price_version_id,
    get_search_profile,
    list_profiles_accepting_document_updates,
    refresh_profile_progress,
    require_search_profile,
    upsert_profile_document_snapshot,
)
from app.services.search.documents import build_meal_plan_search_document
from app.services.search.embeddings import (
    EmbeddingClient,
    EmbeddingUnavailableError,
    build_embedding_client,
)
from app.services.search.indexing import (
    delete_search_document,
    upsert_food_search_document,
    upsert_ingredient_search_document,
    upsert_meal_plan_search_document,
    upsert_recipe_search_document,
)
from app.services.search.vector_indexing import (
    SearchProfileDocumentSnapshot,
    clear_profile_pending_vector,
    persist_profile_pending_vector,
    prepare_profile_vector_handoff,
    profile_pending_vector_is_current,
    search_point_id,
    snapshot_profile_document,
    system_embedding_attribution,
    write_profile_vector_handoff,
)
from app.services.search.vector_store import (
    VectorStore,
    VectorStoreUnavailableError,
    build_vector_store,
    is_search_vector_backend_enabled,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
JOB_LOCK_STALE_AFTER = timedelta(minutes=15)
FAILED_VECTOR_RETRY_BACKOFF = timedelta(seconds=30)
WORKER_SCAN_INTERVAL_SECONDS = 3
WORKER_MAX_IN_FLIGHT = 2
ACTIVE_COMPLETED_WINDOW = timedelta(hours=24)
SEARCH_INDEX_ENTITY_TYPES = {"ingredient", "food", "recipe", "meal_plan"}
EMBEDDING_OUTPUT_UNAVAILABLE = "embedding_output_unavailable_after_provider_success"
NON_RETRYABLE_SEARCH_INDEX_ERROR_CODES = frozenset(
    {
        EMBEDDING_OUTPUT_UNAVAILABLE,
        "search_index_target_missing",
    }
)
SEARCH_DOCUMENT_DELETE_PENDING = "delete_pending"
SEARCH_PROFILE_POINT_DELETE_PENDING = "point_delete_pending"


@dataclass(frozen=True, slots=True)
class PreparedProfileEmbeddingAttempt:
    family_id: str
    search_profile_id: str
    qdrant_collection: str
    snapshot: SearchProfileDocumentSnapshot
    attempt_key: str
    handoff_only: bool


@dataclass(frozen=True, slots=True)
class SearchDocumentDeletionSnapshot:
    family_id: str
    entity_type: str
    entity_id: str
    search_document_id: str
    profile_collections: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class SearchProfilePointDeletionSnapshot:
    family_id: str
    entity_type: str
    entity_id: str
    qdrant_collection: str


def _search_document_profile_collections(
    db: Session,
    *,
    family_id: str,
    search_document_id: str,
) -> tuple[tuple[str, str], ...]:
    rows = db.execute(
        select(FamilySearchProfile.id, FamilySearchProfile.qdrant_collection)
        .join(
            FamilySearchProfileDocument,
            FamilySearchProfileDocument.search_profile_id == FamilySearchProfile.id,
        )
        .where(
            FamilySearchProfile.family_id == family_id,
            FamilySearchProfileDocument.family_id == family_id,
            FamilySearchProfileDocument.search_document_id == search_document_id,
        )
        .order_by(FamilySearchProfile.id.asc())
    )
    return tuple((str(profile_id), str(collection)) for profile_id, collection in rows)


def _search_document_deletion_is_fenced(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
) -> bool:
    return db.scalar(
        select(SearchIndexJob.id).where(
            SearchIndexJob.family_id == family_id,
            SearchIndexJob.search_profile_id.is_(None),
            SearchIndexJob.entity_type == entity_type,
            SearchIndexJob.entity_id == entity_id,
            SearchIndexJob.vector_status == SEARCH_DOCUMENT_DELETE_PENDING,
        )
    ) is not None


def _search_document_deletion_was_completed(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
) -> bool:
    if entity_type not in SEARCH_INDEX_ENTITY_TYPES:
        return False
    return db.scalar(
        select(SearchIndexJob.id).where(
            SearchIndexJob.family_id == family_id,
            SearchIndexJob.search_profile_id.is_(None),
            SearchIndexJob.entity_type == entity_type,
            SearchIndexJob.entity_id == entity_id,
            SearchIndexJob.status == "succeeded",
            SearchIndexJob.vector_status == "skipped",
        )
    ) is not None


def _search_entity_is_archived(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
) -> bool:
    model_by_type = {
        "ingredient": Ingredient,
        "food": Food,
        "recipe": Recipe,
    }
    model = model_by_type.get(entity_type)
    if model is None:
        return False
    return (
        db.scalar(
            select(model.id).where(
                model.family_id == family_id,
                model.id == entity_id,
                model.archived_at.is_not(None),
            )
        )
        is not None
    )


def _search_entity_still_exists(db: Session, *, job: SearchIndexJob) -> bool:
    # Canonical/profile indexing jobs are allowed to operate on a persisted
    # SearchDocument before the domain fixture is visible in this transaction.
    # Only meal-plan refresh jobs need an entity existence check here, while
    # soft-archived domain entities must never be indexed.
    if job.entity_type in {"ingredient", "food", "recipe"}:
        return not _search_entity_is_archived(
            db,
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
        )
    if job.entity_type != "meal_plan":
        return True
    return _search_entity_exists_for_deletion(db, job=job)


def _search_entity_exists_for_deletion(db: Session, *, job: SearchIndexJob) -> bool:
    model_by_type = {
        "ingredient": Ingredient,
        "food": Food,
        "recipe": Recipe,
        "meal_plan": FoodPlanItem,
    }
    model = model_by_type.get(job.entity_type)
    if model is None:
        return False
    stmt = select(model.id).where(
        model.family_id == job.family_id,
        model.id == job.entity_id,
    )
    if job.entity_type in {"ingredient", "food", "recipe"}:
        stmt = stmt.where(model.archived_at.is_(None))
    return db.scalar(stmt) is not None


def _invalidate_profile_documents_for_restore(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
    now: datetime,
) -> None:
    """Force profile vector rows back to pending so a restored entity always re-upserts vectors."""
    document_id = db.scalar(
        select(SearchDocument.id).where(
            SearchDocument.family_id == family_id,
            SearchDocument.entity_type == entity_type,
            SearchDocument.entity_id == entity_id,
        )
    )
    if document_id is None:
        return
    profile_docs = list(
        db.scalars(
            select(FamilySearchProfileDocument)
            .where(
                FamilySearchProfileDocument.family_id == family_id,
                FamilySearchProfileDocument.search_document_id == document_id,
            )
            .order_by(FamilySearchProfileDocument.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for profile_doc in profile_docs:
        profile_doc.status = "pending"
        profile_doc.content_hash = ""
        profile_doc.indexed_at = None
        profile_doc.generation = int(profile_doc.generation or 0) + 1
        profile_doc.updated_at = now


def clear_search_document_deletion_fence(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
) -> bool:
    """Clear prior archive/deletion fence markers so a restored entity can be re-indexed.

    Returns True when an external vector deletion job is currently ``running`` in flight;
    in that case the deletion job stays fenced until its external ``delete_point()``
    finishes, at which point completion/failure cancels the deletion, invalidates profile
    documents, and enqueues the durable re-index job.
    """
    if entity_type not in SEARCH_INDEX_ENTITY_TYPES:
        return False

    predicate_clause = and_(
        SearchIndexJob.family_id == family_id,
        SearchIndexJob.search_profile_id.is_(None),
        SearchIndexJob.entity_type == entity_type,
        SearchIndexJob.entity_id == entity_id,
        or_(
            SearchIndexJob.vector_status == SEARCH_DOCUMENT_DELETE_PENDING,
            and_(
                SearchIndexJob.status == "succeeded",
                SearchIndexJob.vector_status == "skipped",
            ),
        ),
    )
    id_stmt = select(SearchIndexJob.id).where(predicate_clause)
    probed, probed_ids = probe_committed_mysql_ids(db, id_stmt)
    if probed:
        candidate_ids = sorted(
            {
                *(str(job_id) for job_id in db.scalars(id_stmt) if job_id),
                *probed_ids,
            }
        )
        if not candidate_ids:
            return False
        locked_jobs = list(
            db.scalars(
                select(SearchIndexJob)
                .where(
                    SearchIndexJob.family_id == family_id,
                    SearchIndexJob.id.in_(candidate_ids),
                )
                .order_by(SearchIndexJob.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        jobs = [
            job
            for job in locked_jobs
            if job.search_profile_id is None
            and job.entity_type == entity_type
            and job.entity_id == entity_id
            and (
                job.vector_status == SEARCH_DOCUMENT_DELETE_PENDING
                or (job.status == "succeeded" and job.vector_status == "skipped")
            )
        ]
    else:
        jobs = list(
            db.scalars(
                select(SearchIndexJob)
                .where(predicate_clause)
                .order_by(SearchIndexJob.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    if not jobs:
        return False

    now = utcnow()
    has_in_flight_deletion = False
    cleared_pending_deletion = False
    for job in jobs:
        if job.vector_status == SEARCH_DOCUMENT_DELETE_PENDING and job.status == "running":
            # Keep the in-flight deletion job intact so its completion/failure handler
            # sees the restored entity after external delete_point() returns and triggers
            # durable vector repair.
            has_in_flight_deletion = True
            continue
        if job.vector_status == SEARCH_DOCUMENT_DELETE_PENDING:
            cleared_pending_deletion = True
        job.status = "cancelled"
        job.vector_status = "skipped"
        job.locked_at = None
        job.completed_at = job.completed_at or now
        job.updated_at = now
    if cleared_pending_deletion and not has_in_flight_deletion:
        _invalidate_profile_documents_for_restore(
            db,
            family_id=family_id,
            entity_type=entity_type,
            entity_id=entity_id,
            now=now,
        )
    db.flush()
    return has_in_flight_deletion


def _lock_latest_matching_search_index_job(
    db: Session,
    *,
    family_id: str,
    id_stmt: Any,
    fallback_stmt: Any,
    predicate: Callable[[SearchIndexJob], bool],
) -> SearchIndexJob | None:
    """Lock candidate SearchIndexJob rows by PK to avoid empty-range MySQL gap locks."""
    probed, probed_ids = probe_committed_mysql_ids(db, id_stmt)
    if probed:
        candidate_ids = sorted(
            {
                *(str(job_id) for job_id in db.scalars(id_stmt) if job_id),
                *probed_ids,
            }
        )
        if not candidate_ids:
            return None
        locked_jobs = list(
            db.scalars(
                select(SearchIndexJob)
                .where(
                    SearchIndexJob.family_id == family_id,
                    SearchIndexJob.id.in_(candidate_ids),
                )
                .order_by(SearchIndexJob.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        matching = [job for job in locked_jobs if predicate(job)]
        if not matching:
            return None
        return max(matching, key=lambda job: (job.created_at, job.id))
    return db.scalar(fallback_stmt)


def enqueue_search_index_job(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    entity_type: str,
    entity_id: str,
    target_name: str = "",
) -> SearchIndexJob:
    if entity_type not in SEARCH_INDEX_ENTITY_TYPES:
        raise ValueError("Unsupported search index entity type")
    id_stmt = select(SearchIndexJob.id).where(
        SearchIndexJob.family_id == family_id,
        SearchIndexJob.search_profile_id.is_(None),
        SearchIndexJob.entity_type == entity_type,
        SearchIndexJob.entity_id == entity_id,
        SearchIndexJob.status == "queued",
        SearchIndexJob.vector_status == "pending",
    )
    fallback_stmt = (
        select(SearchIndexJob)
        .where(
            SearchIndexJob.family_id == family_id,
            SearchIndexJob.search_profile_id.is_(None),
            SearchIndexJob.entity_type == entity_type,
            SearchIndexJob.entity_id == entity_id,
            SearchIndexJob.status == "queued",
            SearchIndexJob.vector_status == "pending",
        )
        .order_by(SearchIndexJob.created_at.desc(), SearchIndexJob.id.desc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    existing = _lock_latest_matching_search_index_job(
        db,
        family_id=family_id,
        id_stmt=id_stmt,
        fallback_stmt=fallback_stmt,
        predicate=lambda job: (
            job.search_profile_id is None
            and job.entity_type == entity_type
            and job.entity_id == entity_id
            and job.status == "queued"
            and job.vector_status == "pending"
        ),
    )
    if existing is not None:
        existing.user_id = user_id
        if target_name:
            existing.target_name = target_name[:255]
        existing.updated_at = utcnow()
        db.flush()
        return existing
    now = utcnow()
    job = SearchIndexJob(
        id=create_id("search-index-job"),
        family_id=family_id,
        user_id=user_id,
        status="queued",
        entity_type=entity_type,
        entity_id=entity_id,
        target_name=target_name[:255],
        vector_status="pending",
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    db.flush()
    return job


def enqueue_search_document_deletion_job(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    entity_type: str,
    entity_id: str,
    target_name: str = "",
) -> SearchIndexJob:
    if entity_type not in SEARCH_INDEX_ENTITY_TYPES:
        raise ValueError("Unsupported search document deletion entity type")
    id_stmt = select(SearchIndexJob.id).where(
        SearchIndexJob.family_id == family_id,
        SearchIndexJob.search_profile_id.is_(None),
        SearchIndexJob.entity_type == entity_type,
        SearchIndexJob.entity_id == entity_id,
        SearchIndexJob.vector_status == SEARCH_DOCUMENT_DELETE_PENDING,
        SearchIndexJob.status.in_(("queued", "running", "failed")),
    )
    fallback_stmt = (
        select(SearchIndexJob)
        .where(
            SearchIndexJob.family_id == family_id,
            SearchIndexJob.search_profile_id.is_(None),
            SearchIndexJob.entity_type == entity_type,
            SearchIndexJob.entity_id == entity_id,
            SearchIndexJob.vector_status == SEARCH_DOCUMENT_DELETE_PENDING,
            SearchIndexJob.status.in_(("queued", "running", "failed")),
        )
        .order_by(SearchIndexJob.created_at.desc(), SearchIndexJob.id.desc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    existing = _lock_latest_matching_search_index_job(
        db,
        family_id=family_id,
        id_stmt=id_stmt,
        fallback_stmt=fallback_stmt,
        predicate=lambda job: (
            job.search_profile_id is None
            and job.entity_type == entity_type
            and job.entity_id == entity_id
            and job.vector_status == SEARCH_DOCUMENT_DELETE_PENDING
            and job.status in {"queued", "running", "failed"}
        ),
    )
    if existing is not None:
        return existing
    job = enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type=entity_type,
        entity_id=entity_id,
        target_name=target_name,
    )
    job.vector_status = SEARCH_DOCUMENT_DELETE_PENDING
    db.flush()
    return job


def enqueue_search_profile_document_job(
    db: Session,
    *,
    profile: FamilySearchProfile,
    profile_document: FamilySearchProfileDocument,
    config_revision_id: str | None,
    price_version_id: str,
    user_id: str,
    target_name: str = "",
) -> SearchIndexJob:
    """Create (or coalesce) work for exactly one profile/document pair.

    There is intentionally no global embedding setting in this boundary.  A
    queued/running job can be reused after a text edit because its
    ``FamilySearchProfileDocument`` row is updated first and the worker
    snapshots that latest content under lock.
    """

    if (
        profile.family_id != profile_document.family_id
        or profile.id != profile_document.search_profile_id
        or not price_version_id
    ):
        raise ValueError("search profile job identity invalid")
    document = db.get(SearchDocument, profile_document.search_document_id)
    if document is None or document.family_id != profile.family_id:
        raise ValueError("search profile job document missing")
    existing = db.scalar(
        select(SearchIndexJob)
        .where(
            SearchIndexJob.family_id == profile.family_id,
            SearchIndexJob.search_profile_id == profile.id,
            SearchIndexJob.entity_type == document.entity_type,
            SearchIndexJob.entity_id == document.entity_id,
            SearchIndexJob.status.in_(("queued", "running")),
        )
        .order_by(SearchIndexJob.created_at.desc(), SearchIndexJob.id.desc())
        .with_for_update()
    )
    if existing is not None:
        existing.document_generation = profile_document.generation
        return existing
    now = utcnow()
    job = SearchIndexJob(
        id=create_id("search-index-job"),
        family_id=profile.family_id,
        search_profile_id=profile.id,
        config_revision_id=config_revision_id,
        price_version_id=price_version_id,
        document_generation=profile_document.generation,
        user_id=user_id,
        status="queued",
        entity_type=document.entity_type,
        entity_id=document.entity_id,
        target_name=(target_name or document.title_text)[:255],
        vector_status="pending",
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    db.flush()
    return job


def enqueue_document_for_family_profiles(
    db: Session,
    document: SearchDocument,
    *,
    user_id: str,
) -> tuple[SearchIndexJob, ...]:
    """Fan one canonical document update out to active/provisioning profiles.

    Settings are locked before profile/document rows.  This linearizes an
    active job against a simultaneous price/config publication: whichever
    transaction wins supplies the immutable job snapshot.  A candidate keeps
    its dedicated candidate price pointer regardless of later active reprices.
    """

    if not is_search_vector_backend_enabled():
        return ()
    if get_family_model_settings(db, family_id=document.family_id) is None:
        return ()
    settings = lock_family_model_settings(db, family_id=document.family_id)
    profiles = list_profiles_accepting_document_updates(db, family_id=document.family_id)
    if not profiles:
        return ()
    active_config_revision_id = settings.active_config_revision_id
    active_price_version_id = settings.active_price_version_id
    jobs: list[SearchIndexJob] = []
    for profile in profiles:
        is_active_or_initial = (
            profile.id == settings.active_search_profile_id
            or (
                settings.active_search_profile_id is None
                and profile.base_search_profile_id is None
                and profile.candidate_price_version_id is None
            )
        )
        if is_active_or_initial:
            if active_config_revision_id is None or active_price_version_id is None:
                # A profile cannot be serviceable without its published
                # configuration/price snapshot; leave the canonical document
                # available to keyword search and wait for publication.
                continue
            config_revision_id = active_config_revision_id
            price_version_id = active_price_version_id
        else:
            config_revision_id = None
            price_version_id = candidate_price_version_id(db, profile=profile)
            if price_version_id is None:
                # Re-read the candidate under the project-wide settings ->
                # profile order before making the terminal transition.  A
                # concurrently completed candidate price wins on re-check;
                # otherwise the broken candidate is failed as one unit and
                # the active Embedding card is restored in the saved draft.
                profile = require_search_profile(
                    db,
                    family_id=document.family_id,
                    search_profile_id=profile.id,
                    for_update=True,
                )
                price_version_id = candidate_price_version_id(db, profile=profile)
                if price_version_id is None:
                    if profile.status is FamilyModelSearchProfileStatus.PROVISIONING:
                        upsert_profile_document_snapshot(
                            db,
                            profile=profile,
                            document=document,
                        )
                        _mark_search_candidate_terminal_failure_in_session(
                            db,
                            profile=profile,
                            settings=settings,
                            now=utcnow(),
                        )
                    continue
        profile_document = upsert_profile_document_snapshot(
            db,
            profile=profile,
            document=document,
        )
        if not price_version_id:
            # Defensive narrowing for type-checkers and malformed historical
            # rows.  No profile job may be created without an immutable price
            # snapshot.
            continue
        jobs.append(
            enqueue_search_profile_document_job(
                db,
                profile=profile,
                profile_document=profile_document,
                config_revision_id=config_revision_id,
                price_version_id=price_version_id,
                user_id=user_id,
                target_name=document.title_text,
            )
        )
    return tuple(jobs)


def get_search_index_job(db: Session, *, family_id: str, job_id: str) -> SearchIndexJob | None:
    return db.scalar(select(SearchIndexJob).where(SearchIndexJob.family_id == family_id, SearchIndexJob.id == job_id))


def _profile_document_already_indexed(
    profile_document: FamilySearchProfileDocument,
    document: SearchDocument,
) -> bool:
    return (
        profile_document.status == "indexed"
        and profile_document.content_hash == document.content_hash
    )


def _profile_job_is_superseded(
    db: Session,
    *,
    job: SearchIndexJob,
    profile_document: FamilySearchProfileDocument,
) -> bool:
    if (
        job.search_profile_id is None
        or job.vector_status == SEARCH_PROFILE_POINT_DELETE_PENDING
    ):
        return False
    other = aliased(SearchIndexJob)
    if job.document_generation is not None:
        strictly_newer = or_(
            and_(
                other.document_generation.is_not(None),
                other.document_generation > job.document_generation,
            ),
            and_(
                or_(
                    other.document_generation.is_(None),
                    other.document_generation == job.document_generation,
                ),
                other.created_at > job.created_at,
            ),
        )
    else:
        strictly_newer = other.created_at > job.created_at
    newer_id = db.scalar(
        select(other.id)
        .where(
            other.family_id == job.family_id,
            other.search_profile_id == job.search_profile_id,
            other.entity_type == job.entity_type,
            other.entity_id == job.entity_id,
            other.id != job.id,
            other.vector_status != SEARCH_PROFILE_POINT_DELETE_PENDING,
            other.status.in_(("queued", "running", "succeeded")),
            strictly_newer,
        )
        .limit(1)
    )
    if newer_id is not None:
        return True
    if (
        job.document_generation is not None
        and profile_document.generation is not None
        and job.document_generation < profile_document.generation
    ):
        current_gen_id = db.scalar(
            select(other.id)
            .where(
                other.family_id == job.family_id,
                other.search_profile_id == job.search_profile_id,
                other.entity_type == job.entity_type,
                other.entity_id == job.entity_id,
                other.id != job.id,
                other.vector_status != SEARCH_PROFILE_POINT_DELETE_PENDING,
                other.status.in_(("queued", "running", "succeeded")),
                other.document_generation >= profile_document.generation,
            )
            .limit(1)
        )
        return current_gen_id is not None
    return False


def _profile_job_has_current_pending_vector(
    db: Session,
    *,
    job: SearchIndexJob,
    resolved: tuple[FamilySearchProfile, FamilySearchProfileDocument, SearchDocument] | None = None,
) -> bool:
    pair = resolved if resolved is not None else _profile_job_document(db, job=job, for_update=False)
    if pair is None:
        return False
    profile, profile_document, document = pair
    if profile_document.content_hash != document.content_hash:
        return False
    snapshot = snapshot_profile_document(
        profile_document,
        document=document,
        search_profile=profile,
    )
    return profile_pending_vector_is_current(profile_document, snapshot)


def search_index_job_can_retry(db: Session, job: SearchIndexJob) -> bool:
    if job.status != "failed":
        return False
    if job.vector_status in {
        SEARCH_DOCUMENT_DELETE_PENDING,
        SEARCH_PROFILE_POINT_DELETE_PENDING,
    }:
        return True
    if job.error_code in NON_RETRYABLE_SEARCH_INDEX_ERROR_CODES:
        return False
    if job.search_profile_id is None:
        return True
    resolved = _profile_job_document(db, job=job, for_update=False)
    if resolved is None:
        return False
    _profile, profile_document, document = resolved
    if _profile_document_already_indexed(profile_document, document):
        return False
    if _profile_job_has_current_pending_vector(db, job=job, resolved=resolved):
        return True
    return not _attempt_output_is_unrecoverable(db, job=job)


def retry_failed_search_index_job(db: Session, *, family_id: str, job_id: str) -> SearchIndexJob | None:
    job = db.scalar(
        select(SearchIndexJob)
        .where(SearchIndexJob.family_id == family_id, SearchIndexJob.id == job_id)
        .with_for_update()
    )
    if job is None:
        return None
    if job.status not in {"failed", "budget_blocked"}:
        raise ValueError("Only failed search index jobs can be retried")
    now = utcnow()
    is_delete_job = job.vector_status in {
        SEARCH_DOCUMENT_DELETE_PENDING,
        SEARCH_PROFILE_POINT_DELETE_PENDING,
    }
    if not is_delete_job and job.error_code == "search_index_target_missing":
        raise ValueError("索引对象不存在或已删除，无法重试")
    if not is_delete_job and job.search_profile_id is not None:
        resolved = _profile_job_document(db, job=job, for_update=True)
        if resolved is None:
            raise ValueError("索引对象不存在或已删除，无法重试")
        profile, profile_document, document = resolved
        if _profile_document_already_indexed(profile_document, document):
            # A newer attempt already wrote the current content_hash into Qdrant.
            # Settle this stale failed job cleanly without clobbering indexed state.
            _finish_job_in_session(job, vector_status="skipped", now=now)
            db.flush()
            return job
        has_current_pending = _profile_job_has_current_pending_vector(
            db,
            job=job,
            resolved=resolved,
        )
        superseded = _profile_job_is_superseded(
            db,
            job=job,
            profile_document=profile_document,
        )
        if not has_current_pending and (
            job.error_code == EMBEDDING_OUTPUT_UNAVAILABLE
            or _attempt_output_is_unrecoverable(db, job=job)
        ):
            if superseded:
                _finish_job_in_session(job, vector_status="skipped", now=now)
                db.flush()
                return job
            raise ValueError("嵌入结果无法恢复，请更新内容后重试")
        if job.status == "failed" and superseded:
            _finish_job_in_session(job, vector_status="skipped", now=now)
            db.flush()
            return job
    else:
        resolved = None
        has_current_pending = False
    vector_status = job.vector_status if is_delete_job else "pending"
    job.status = "queued"
    job.vector_status = vector_status
    job.error = None
    job.error_code = None
    _set_job_failure_diagnostics(job, None)
    job.budget_blocked_period_start = None
    job.budget_blocked_policy_version_id = None
    if resolved is not None:
        profile, profile_document, _document = resolved
        # Retain a durable handoff vector so a Qdrant-only retry never
        # sends another embedding request.  Provider failures instead
        # return the row to a fresh profile-local attempt.
        if not has_current_pending:
            clear_profile_pending_vector(profile_document)
            profile_document.status = "pending"
            profile_document.error_code = None
        refresh_profile_progress(db, profile=profile)
    job.locked_at = None
    job.started_at = None
    job.completed_at = None
    job.updated_at = now
    db.flush()
    return job


def list_active_search_index_jobs(db: Session, *, family_id: str) -> list[SearchIndexJob]:
    cutoff = utcnow() - ACTIVE_COMPLETED_WINDOW
    newer_job = aliased(SearchIndexJob)
    is_delete_job = SearchIndexJob.vector_status.in_(
        (SEARCH_DOCUMENT_DELETE_PENDING, SEARCH_PROFILE_POINT_DELETE_PENDING)
    )
    same_profile = or_(
        and_(
            SearchIndexJob.search_profile_id.is_(None),
            newer_job.search_profile_id.is_(None),
        ),
        newer_job.search_profile_id == SearchIndexJob.search_profile_id,
    )
    not_older_generation = or_(
        SearchIndexJob.document_generation.is_(None),
        newer_job.document_generation.is_(None),
        newer_job.document_generation >= SearchIndexJob.document_generation,
    )
    same_or_missing_generation = or_(
        SearchIndexJob.document_generation.is_(None),
        newer_job.document_generation.is_(None),
        newer_job.document_generation == SearchIndexJob.document_generation,
    )
    newer_order = or_(
        and_(
            SearchIndexJob.document_generation.is_not(None),
            newer_job.document_generation.is_not(None),
            newer_job.document_generation > SearchIndexJob.document_generation,
        ),
        and_(
            not_older_generation,
            newer_job.created_at > SearchIndexJob.created_at,
        ),
        and_(
            same_or_missing_generation,
            newer_job.created_at == SearchIndexJob.created_at,
            newer_job.id != SearchIndexJob.id,
            newer_job.status.in_(("queued", "running", "succeeded")),
        ),
    )
    has_newer_superseding_job = exists(
        select(1).where(
            newer_job.family_id == SearchIndexJob.family_id,
            newer_job.entity_type == SearchIndexJob.entity_type,
            newer_job.entity_id == SearchIndexJob.entity_id,
            same_profile,
            newer_job.id != SearchIndexJob.id,
            newer_job.vector_status != "profile_enqueued",
            newer_job.vector_status.not_in(
                (SEARCH_DOCUMENT_DELETE_PENDING, SEARCH_PROFILE_POINT_DELETE_PENDING)
            ),
            newer_job.status != "cancelled",
            newer_order,
        )
    )
    profile_doc_already_indexed = exists(
        select(1)
        .select_from(FamilySearchProfileDocument)
        .join(
            SearchDocument,
            SearchDocument.id == FamilySearchProfileDocument.search_document_id,
        )
        .where(
            SearchIndexJob.search_profile_id.is_not(None),
            FamilySearchProfileDocument.family_id == SearchIndexJob.family_id,
            FamilySearchProfileDocument.search_profile_id == SearchIndexJob.search_profile_id,
            SearchDocument.family_id == SearchIndexJob.family_id,
            SearchDocument.entity_type == SearchIndexJob.entity_type,
            SearchDocument.entity_id == SearchIndexJob.entity_id,
            FamilySearchProfileDocument.status == "indexed",
            FamilySearchProfileDocument.content_hash == SearchDocument.content_hash,
        )
    )
    superseded_failure = and_(
        SearchIndexJob.status.in_(("failed", "budget_blocked")),
        ~is_delete_job,
        or_(has_newer_superseding_job, profile_doc_already_indexed),
    )
    statement = (
        select(SearchIndexJob)
        .where(
            SearchIndexJob.family_id == family_id,
            SearchIndexJob.vector_status != "profile_enqueued",
            ~superseded_failure,
            or_(
                SearchIndexJob.status.in_(("queued", "running", "budget_blocked")),
                and_(
                    SearchIndexJob.status.in_(("succeeded", "failed")),
                    SearchIndexJob.completed_at >= cutoff,
                ),
            ),
        )
        .order_by(SearchIndexJob.created_at.desc(), SearchIndexJob.id)
        .limit(100)
    )
    return list(db.scalars(statement))


def _normalize_utc_datetime(value: datetime | None) -> datetime | None:
    """Compare persisted datetimes consistently across MySQL/SQLite reloads."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def recover_interrupted_search_index_jobs(
    db: Session,
    *,
    limit: int = 100,
) -> int:
    now = utcnow()
    stale_lock_cutoff = now - JOB_LOCK_STALE_AFTER
    restoration_targets: set[tuple[str, str]] = set()
    running_filter = and_(
        SearchIndexJob.status == "running",
        or_(
            SearchIndexJob.locked_at.is_(None),
            SearchIndexJob.locked_at < stale_lock_cutoff,
        ),
    )
    jobs = list(
        db.scalars(
            select(SearchIndexJob)
            .where(running_filter)
            .order_by(SearchIndexJob.created_at, SearchIndexJob.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for job in jobs:
        if job.vector_status == SEARCH_PROFILE_POINT_DELETE_PENDING:
            job.status = "queued"
            job.locked_at = None
            job.completed_at = None
            job.error = None
            job.error_code = None
            job.updated_at = now
            continue
        if job.search_profile_id is None:
            # Canonical refresh jobs have no Provider side effect, while
            # document-deletion jobs only repeat idempotent Qdrant deletes.
            # Both can safely be replayed without a new embedding send.
            job.status = "queued"
            job.locked_at = None
            job.completed_at = None
            job.error = None
            job.error_code = None
            _set_job_failure_diagnostics(job, None)
            job.updated_at = now
            continue
        resolved = _profile_job_document(db, job=job, for_update=True)
        if resolved is None:
            candidate_failed = _mark_candidate_failure_for_job(
                db,
                job=job,
                settings=None,
                now=now,
            )
            if candidate_failed and job.search_profile_id is not None:
                restoration_targets.add((job.family_id, job.search_profile_id))
            _finish_job_in_session(job, vector_status="skipped", now=now)
            continue
        profile, profile_document, _document = resolved
        if profile.status not in {
            FamilyModelSearchProfileStatus.PROVISIONING,
            FamilyModelSearchProfileStatus.ACTIVE,
        }:
            if profile.status is FamilyModelSearchProfileStatus.FAILED:
                _mark_search_candidate_terminal_failure_in_session(
                    db,
                    profile=profile,
                    settings=None,
                    now=now,
                )
                if profile.base_search_profile_id is not None:
                    restoration_targets.add((profile.family_id, profile.id))
                _finish_job_in_session(job, vector_status="skipped", now=now)
                continue
            _finish_job_in_session(job, vector_status="skipped", now=now)
            continue
        if _profile_document_already_indexed(
            profile_document,
            _document,
        ) or _profile_job_is_superseded(
            db,
            job=job,
            profile_document=profile_document,
        ):
            _finish_job_in_session(job, vector_status="skipped", now=now)
            continue
        has_pending = (
            profile_document.status == "pending_handoff"
            and profile_document.vector_json is not None
        )
        if not has_pending and _attempt_output_is_unrecoverable(db, job=job):
            candidate_failed = _mark_profile_terminal_missing_output_in_session(
                db,
                job,
                profile_document=profile_document,
                profile=profile,
                now=now,
            )
            if candidate_failed and profile.base_search_profile_id is not None:
                restoration_targets.add((profile.family_id, profile.id))
            continue
        attempt_count = job.attempt_count or 0
        job.status = "queued" if has_pending or attempt_count < MAX_ATTEMPTS else "failed"
        job.locked_at = None
        job.updated_at = now
        if job.status == "queued":
            job.completed_at = None
            job.error = None
            job.error_code = None
            _set_job_failure_diagnostics(job, None)
        refresh_profile_progress(db, profile=profile)
    if jobs:
        db.commit()
    # The recovery scan locks jobs/profiles first and may cover several
    # families, so draft restoration is deliberately done after that commit.
    # Reacquiring settings before the draft preserves the global lock order
    # and avoids a job/profile -> settings inversion.
    for family_id, profile_id in sorted(restoration_targets):
        settings = get_family_model_settings(db, family_id=family_id, for_update=True)
        profile = (
            get_search_profile(
                db,
                family_id=family_id,
                search_profile_id=profile_id,
                for_update=True,
            )
            if settings is not None
            else None
        )
        if profile is not None and profile.status is FamilyModelSearchProfileStatus.FAILED:
            _mark_search_candidate_terminal_failure_in_session(
                db,
                profile=profile,
                settings=settings,
                now=utcnow(),
            )
        db.commit()
    return len(jobs)


def claim_pending_search_index_jobs(db: Session, *, limit: int = 4) -> list[str]:
    now = utcnow()
    stale_lock_cutoff = now - JOB_LOCK_STALE_AFTER
    failed_vector_retry_cutoff = now - FAILED_VECTOR_RETRY_BACKOFF
    retry_not_cooling_down = or_(
        SearchIndexJob.started_at.is_(None),
        SearchIndexJob.updated_at <= failed_vector_retry_cutoff,
    )
    is_qdrant_retry_state = or_(
        and_(
            SearchIndexJob.vector_status == "pending",
            SearchIndexJob.usage_attempt_key.is_not(None),
        ),
        SearchIndexJob.vector_status.in_(
            (
                SEARCH_PROFILE_POINT_DELETE_PENDING,
                SEARCH_DOCUMENT_DELETE_PENDING,
            )
        ),
    )
    vector_backend_enabled = is_search_vector_backend_enabled()
    is_point_delete = SearchIndexJob.vector_status == SEARCH_PROFILE_POINT_DELETE_PENDING
    is_doc_delete = and_(
        SearchIndexJob.search_profile_id.is_(None),
        SearchIndexJob.vector_status == SEARCH_DOCUMENT_DELETE_PENDING,
    )
    priority_order = case(
        (
            and_(
                SearchIndexJob.status == "queued",
                SearchIndexJob.search_profile_id.is_(None),
                ~is_doc_delete,
            ),
            0,
        ),
        (and_(is_point_delete, SearchIndexJob.status.in_(("queued", "failed"))), 1),
        (and_(SearchIndexJob.status == "queued", is_doc_delete), 2),
        (SearchIndexJob.status == "queued", 3),
        (and_(SearchIndexJob.status == "failed", SearchIndexJob.search_profile_id.is_(None)), 4),
        (SearchIndexJob.status == "running", 5),
        else_=6,
    )
    is_unrecoverable_dispatch = or_(
        and_(
            SearchIndexJob.execution_certainty.is_not(None),
            SearchIndexJob.execution_certainty
            != ModelUsageExecutionCertainty.CONFIRMED_NOT_EXECUTED.value,
        ),
        and_(
            SearchIndexJob.execution_certainty.is_(None),
            SearchIndexJob.request_sent.is_(True),
        ),
    )
    jobs = list(
        db.scalars(
            select(SearchIndexJob)
            .outerjoin(
                FamilySearchProfile,
                FamilySearchProfile.id == SearchIndexJob.search_profile_id,
            )
            .where(
                or_(
                    SearchIndexJob.search_profile_id.is_(None),
                    is_point_delete,
                    FamilySearchProfile.status.in_(
                        (
                            FamilyModelSearchProfileStatus.PROVISIONING,
                            FamilyModelSearchProfileStatus.ACTIVE,
                        )
                    ),
                ),
                or_(
                    SearchIndexJob.status == "queued",
                    # Failed Qdrant-only retries (durable embedding handoff or vector point/doc
                    # deletion) are partitioned cleanly from general retryable failures so every
                    # Qdrant failure enforces the backoff window and cannot starve canonical MySQL indexing.
                    # When the vector backend is explicitly disabled, deletion drain tasks do not
                    # hit Qdrant and should converge immediately without a 30s backoff wait.
                    and_(
                        SearchIndexJob.status == "failed",
                        is_qdrant_retry_state,
                        retry_not_cooling_down
                        if vector_backend_enabled
                        else or_(retry_not_cooling_down, is_point_delete, is_doc_delete),
                    ),
                    and_(
                        SearchIndexJob.status == "failed",
                        ~is_qdrant_retry_state,
                        ~is_unrecoverable_dispatch,
                        SearchIndexJob.attempt_count < MAX_ATTEMPTS,
                    ),
                    and_(SearchIndexJob.status == "running", SearchIndexJob.locked_at < stale_lock_cutoff),
                )
            )
            .order_by(
                priority_order,
                SearchIndexJob.updated_at.asc(),
                SearchIndexJob.created_at,
                SearchIndexJob.id,
            )
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    job_ids: list[str] = []
    for job in jobs:
        job.status = "running"
        job.locked_at = now
        job.started_at = job.started_at or now
        job.updated_at = now
        job_ids.append(job.id)
    if job_ids or db.dirty:
        db.commit()
    return job_ids


def process_search_index_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    claimed: bool = False,
    embedding_client: EmbeddingClient | None = None,
    vector_store: VectorStore | None = None,
) -> None:
    try:
        _process_search_index_job(
            job_id,
            session_factory=session_factory,
            claimed=claimed,
            embedding_client=embedding_client,
            vector_store=vector_store,
        )
    except Exception:
        logger.exception("Search index job crashed job_id=%s", job_id)
        try:
            _mark_unexpected_search_index_job_failure(
                job_id,
                session_factory=session_factory,
            )
        except Exception:
            logger.exception("Search index job crash recovery failed job_id=%s", job_id)


def _process_search_index_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    claimed: bool,
    embedding_client: EmbeddingClient | None,
    vector_store: VectorStore | None,
) -> None:
    if not _start_job(job_id, session_factory=session_factory, claimed=claimed):
        return

    if _job_is_search_profile_point_deletion(
        job_id,
        session_factory=session_factory,
    ):
        _process_search_profile_point_deletion_job(
            job_id,
            session_factory=session_factory,
            vector_store=vector_store,
        )
        return
    if _job_is_search_document_deletion(job_id, session_factory=session_factory):
        _process_search_document_deletion_job(
            job_id,
            session_factory=session_factory,
            vector_store=vector_store,
        )
        return
    if _job_has_search_profile(job_id, session_factory=session_factory):
        _process_family_search_profile_job(
            job_id,
            session_factory=session_factory,
            embedding_client=embedding_client,
            vector_store=vector_store,
        )
        return
    _process_canonical_search_document_job(job_id, session_factory=session_factory)


def _job_is_search_document_deletion(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as db:
        return db.scalar(
            select(SearchIndexJob.vector_status).where(SearchIndexJob.id == job_id)
        ) == SEARCH_DOCUMENT_DELETE_PENDING


def _job_is_search_profile_point_deletion(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as db:
        return db.scalar(
            select(SearchIndexJob.vector_status).where(SearchIndexJob.id == job_id)
        ) == SEARCH_PROFILE_POINT_DELETE_PENDING


def _mark_profile_point_deletion_pending_in_session(
    job: SearchIndexJob,
    *,
    now: datetime,
) -> None:
    _mark_job_failure_in_session(
        job,
        error="索引目标删除期间需要清理晚到的搜索向量",
        error_code="search_vector_delete_pending",
        increment_provider_attempt=False,
        vector_status=SEARCH_PROFILE_POINT_DELETE_PENDING,
        now=now,
    )


def _prepare_search_profile_point_deletion(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> SearchProfilePointDeletionSnapshot | None:
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if (
            job is None
            or job.search_profile_id is None
            or job.vector_status != SEARCH_PROFILE_POINT_DELETE_PENDING
        ):
            return None
        profile = db.scalar(
            select(FamilySearchProfile).where(
                FamilySearchProfile.family_id == job.family_id,
                FamilySearchProfile.id == job.search_profile_id,
            )
        )
        if profile is None:
            _finish_job_in_session(job, vector_status="skipped", now=utcnow())
            db.commit()
            return None
        snapshot = SearchProfilePointDeletionSnapshot(
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
            qdrant_collection=profile.qdrant_collection,
        )
        db.commit()
        return snapshot


def _mark_search_profile_point_deletion_failure(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> None:
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if job is None or job.vector_status != SEARCH_PROFILE_POINT_DELETE_PENDING:
            return
        _mark_job_failure_in_session(
            job,
            error="搜索向量服务暂时不可用",
            error_code="search_vector_unavailable",
            increment_provider_attempt=False,
            vector_status=SEARCH_PROFILE_POINT_DELETE_PENDING,
            now=utcnow(),
        )
        db.commit()


def _finish_search_profile_point_deletion(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> None:
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if job is None or job.vector_status != SEARCH_PROFILE_POINT_DELETE_PENDING:
            return
        _finish_job_in_session(job, vector_status="skipped", now=utcnow())
        db.commit()


def _process_search_profile_point_deletion_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    vector_store: VectorStore | None,
) -> None:
    snapshot = _prepare_search_profile_point_deletion(
        job_id,
        session_factory=session_factory,
    )
    if snapshot is None:
        return
    if vector_store is None and not is_search_vector_backend_enabled():
        _finish_search_profile_point_deletion(
            job_id,
            session_factory=session_factory,
        )
        return
    store = vector_store or build_vector_store(
        get_settings(),
        qdrant_collection=snapshot.qdrant_collection,
    )
    try:
        store.delete_point(
            point_id=search_point_id(snapshot.entity_type, snapshot.entity_id)
        )
    except VectorStoreUnavailableError as exc:
        logger.warning(
            "Search profile point deletion failed; vector store unavailable job_id=%s family_id=%s collection=%s entity=%s:%s error=%s",
            job_id,
            snapshot.family_id,
            snapshot.qdrant_collection,
            snapshot.entity_type,
            snapshot.entity_id,
            exc,
        )
        _mark_search_profile_point_deletion_failure(
            job_id,
            session_factory=session_factory,
        )
        return
    _finish_search_profile_point_deletion(
        job_id,
        session_factory=session_factory,
    )


def _cancel_deletion_and_repair_restored_entity(
    db: Session,
    *,
    job: SearchIndexJob,
    now: datetime,
) -> None:
    """Cancel an obsolete deletion job for a restored entity and trigger durable re-indexing."""
    job.status = "cancelled"
    job.vector_status = "skipped"
    job.error = None
    job.error_code = None
    job.locked_at = None
    job.completed_at = now
    job.updated_at = now
    _invalidate_profile_documents_for_restore(
        db,
        family_id=job.family_id,
        entity_type=job.entity_type,
        entity_id=job.entity_id,
        now=now,
    )
    enqueue_search_index_job(
        db,
        family_id=job.family_id,
        user_id=job.user_id,
        entity_type=job.entity_type,
        entity_id=job.entity_id,
        target_name=job.target_name,
    )


def _prepare_search_document_deletion(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> SearchDocumentDeletionSnapshot | None:
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if (
            job is None
            or job.search_profile_id is not None
            or job.vector_status != SEARCH_DOCUMENT_DELETE_PENDING
        ):
            return None
        if _search_entity_exists_for_deletion(db, job=job):
            _cancel_deletion_and_repair_restored_entity(db, job=job, now=utcnow())
            db.commit()
            return None
        document = db.scalar(
            select(SearchDocument).where(
                SearchDocument.family_id == job.family_id,
                SearchDocument.entity_type == job.entity_type,
                SearchDocument.entity_id == job.entity_id,
            )
        )
        if document is None:
            _finish_job_in_session(job, vector_status="skipped", now=utcnow())
            db.commit()
            return None
        profile_collections = _search_document_profile_collections(
            db,
            family_id=job.family_id,
            search_document_id=document.id,
        )
        snapshot = SearchDocumentDeletionSnapshot(
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
            search_document_id=document.id,
            profile_collections=profile_collections,
        )
        db.commit()
        return snapshot


def _mark_search_document_deletion_failure(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> None:
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if job is None or job.vector_status != SEARCH_DOCUMENT_DELETE_PENDING:
            return
        now = utcnow()
        if _search_entity_exists_for_deletion(db, job=job):
            _cancel_deletion_and_repair_restored_entity(db, job=job, now=now)
            db.commit()
            return
        _mark_job_failure_in_session(
            job,
            error="搜索向量服务暂时不可用",
            error_code="search_vector_unavailable",
            increment_provider_attempt=False,
            vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
            now=now,
        )
        db.commit()


def _profile_point_writes_are_in_flight(
    db: Session,
    *,
    snapshot: SearchDocumentDeletionSnapshot,
) -> bool:
    profile_ids = tuple(profile_id for profile_id, _ in snapshot.profile_collections)
    if not profile_ids:
        return False
    return db.scalar(
        select(SearchIndexJob.id).where(
            SearchIndexJob.family_id == snapshot.family_id,
            SearchIndexJob.search_profile_id.in_(profile_ids),
            SearchIndexJob.entity_type == snapshot.entity_type,
            SearchIndexJob.entity_id == snapshot.entity_id,
            or_(
                SearchIndexJob.status == "running",
                SearchIndexJob.vector_status
                == SEARCH_PROFILE_POINT_DELETE_PENDING,
            ),
        )
    ) is not None


def _complete_search_document_deletion(
    job_id: str,
    *,
    snapshot: SearchDocumentDeletionSnapshot,
    session_factory: Callable[[], Session],
) -> None:
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if (
            job is None
            or job.family_id != snapshot.family_id
            or job.entity_type != snapshot.entity_type
            or job.entity_id != snapshot.entity_id
            or job.vector_status != SEARCH_DOCUMENT_DELETE_PENDING
        ):
            return
        document = db.scalar(
            select(SearchDocument)
            .where(
                SearchDocument.id == snapshot.search_document_id,
                SearchDocument.family_id == snapshot.family_id,
                SearchDocument.entity_type == snapshot.entity_type,
                SearchDocument.entity_id == snapshot.entity_id,
            )
            .with_for_update()
        )
        if document is None:
            now = utcnow()
            if _search_entity_exists_for_deletion(db, job=job):
                _cancel_deletion_and_repair_restored_entity(db, job=job, now=now)
            else:
                _finish_job_in_session(job, vector_status="skipped", now=now)
            db.commit()
            return
        if _search_entity_exists_for_deletion(db, job=job):
            # Entity was restored while external point deletion was in flight;
            # repair immediately instead of requeueing or deleting its SearchDocument.
            _cancel_deletion_and_repair_restored_entity(db, job=job, now=utcnow())
            db.commit()
            return
        current_profile_collections = _search_document_profile_collections(
            db,
            family_id=snapshot.family_id,
            search_document_id=document.id,
        )
        if current_profile_collections != snapshot.profile_collections:
            job.status = "queued"
            job.locked_at = None
            job.completed_at = None
            job.updated_at = utcnow()
            db.commit()
            return
        if _profile_point_writes_are_in_flight(db, snapshot=snapshot):
            job.status = "queued"
            job.locked_at = None
            job.completed_at = None
            job.updated_at = utcnow()
            db.commit()
            return
        delete_search_document(
            db,
            family_id=snapshot.family_id,
            entity_type=snapshot.entity_type,
            entity_id=snapshot.entity_id,
        )
        _finish_job_in_session(job, vector_status="skipped", now=utcnow())
        db.commit()


def _process_search_document_deletion_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    vector_store: VectorStore | None,
) -> None:
    """Delete profile-scoped points before committing durable row cleanup.

    The domain transaction leaves the canonical/profile rows as a durable
    collection identity.  External deletes are idempotent; any failure keeps
    those rows and the deletion marker for a Qdrant-only retry.
    """

    snapshot = _prepare_search_document_deletion(
        job_id,
        session_factory=session_factory,
    )
    if snapshot is None:
        return
    if vector_store is None and not is_search_vector_backend_enabled():
        _complete_search_document_deletion(
            job_id,
            snapshot=snapshot,
            session_factory=session_factory,
        )
        return
    if vector_store is not None and len(snapshot.profile_collections) > 1:
        raise ValueError("an explicit vector store requires exactly one search profile")
    point_id = search_point_id(snapshot.entity_type, snapshot.entity_id)
    try:
        for _profile_id, qdrant_collection in snapshot.profile_collections:
            store = vector_store or build_vector_store(
                get_settings(),
                qdrant_collection=qdrant_collection,
            )
            store.delete_point(point_id=point_id)
    except VectorStoreUnavailableError as exc:
        logger.warning(
            "Search document vector deletion failed; vector store unavailable job_id=%s family_id=%s entity=%s:%s error=%s",
            job_id,
            snapshot.family_id,
            snapshot.entity_type,
            snapshot.entity_id,
            exc,
        )
        _mark_search_document_deletion_failure(
            job_id,
            session_factory=session_factory,
        )
        return
    _complete_search_document_deletion(
        job_id,
        snapshot=snapshot,
        session_factory=session_factory,
    )


def _process_canonical_search_document_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> None:
    """Refresh canonical text and fan it out to serviceable profiles.

    A canonical job deliberately never sends an embedding itself.  Canonical
    documents are shared text records; the resulting vectors, usage snapshot
    and retry state belong to one ``FamilySearchProfileDocument`` each.  When
    a family has no active/provisioning profile, keyword search stays usable
    and this job finishes without reading legacy global-vector fields.
    """

    with session_factory() as db:
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None:
            return
        try:
            document = _upsert_entity_search_document(db, job=job)
        except ValueError as exc:
            _mark_job_failure_in_session(
                job,
                error=str(exc) or "索引对象不存在或已删除",
                error_code="search_index_target_missing",
                increment_provider_attempt=True,
                now=utcnow(),
            )
            db.commit()
            return
        except Exception:
            _mark_job_failure_in_session(
                job,
                error="搜索索引更新失败",
                error_code="search_index_failed",
                increment_provider_attempt=True,
                now=utcnow(),
            )
            db.commit()
            logger.exception("Canonical search document refresh failed job_id=%s", job_id)
            return

        if document is None:
            now = utcnow()
            if _search_document_deletion_is_fenced(
                db,
                family_id=job.family_id,
                entity_type=job.entity_type,
                entity_id=job.entity_id,
            ) and _search_entity_exists_for_deletion(db, job=job):
                # Do not emit succeeded/skipped while an in-flight deletion is repairing a restore.
                job.status = "cancelled"
                job.vector_status = "skipped"
                job.locked_at = None
                job.completed_at = now
                job.updated_at = now
            else:
                _finish_job_in_session(job, vector_status="skipped", now=now)
            db.commit()
            return
        profile_jobs = enqueue_document_for_family_profiles(
            db,
            document,
            user_id=job.user_id,
        )
        _finish_job_in_session(
            job,
            vector_status="profile_enqueued" if profile_jobs else "keyword_only",
            now=utcnow(),
        )
        db.commit()


def _job_has_search_profile(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as db:
        return db.scalar(
            select(SearchIndexJob.search_profile_id).where(SearchIndexJob.id == job_id)
        ) is not None


def _lock_settings_for_profile_job(
    db: Session,
    *,
    job_id: str,
) -> FamilyModelSettings | None:
    """Lock family settings before a profile-job failure transition.

    Search jobs are looked up by an opaque id.  Read the immutable family and
    profile identity first, then acquire the settings row before locking the
    job/profile rows.  This keeps draft restoration on the same
    settings -> profile/job -> draft order as model-setting writes while
    still allowing historical orphan jobs to be marked failed.
    """

    identity = db.execute(
        select(SearchIndexJob.family_id, SearchIndexJob.search_profile_id).where(
            SearchIndexJob.id == job_id
        )
    ).one_or_none()
    if identity is None or identity.search_profile_id is None:
        return None
    return get_family_model_settings(
        db,
        family_id=identity.family_id,
        for_update=True,
    )


def _profile_job_document(
    db: Session,
    *,
    job: SearchIndexJob,
    for_update: bool = False,
) -> tuple[FamilySearchProfile, FamilySearchProfileDocument, SearchDocument] | None:
    if job.search_profile_id is None:
        return None
    profile = get_search_profile(
        db,
        family_id=job.family_id,
        search_profile_id=job.search_profile_id,
        for_update=for_update,
    )
    if profile is None:
        return None
    statement = (
        select(FamilySearchProfileDocument, SearchDocument)
        .join(
            SearchDocument,
            SearchDocument.id == FamilySearchProfileDocument.search_document_id,
        )
        .where(
            FamilySearchProfileDocument.family_id == job.family_id,
            FamilySearchProfileDocument.search_profile_id == profile.id,
            SearchDocument.family_id == job.family_id,
            SearchDocument.entity_type == job.entity_type,
            SearchDocument.entity_id == job.entity_id,
        )
    )
    if for_update:
        statement = statement.with_for_update()
    row = db.execute(statement).first()
    if row is None:
        return None
    profile_document, document = row
    return profile, profile_document, document


def _mark_candidate_failure_for_job(
    db: Session,
    *,
    job: SearchIndexJob,
    settings: FamilyModelSettings | None,
    now: datetime,
) -> bool:
    """Fail a candidate even when its profile-document row is missing."""

    if job.search_profile_id is None:
        return False
    profile = get_search_profile(
        db,
        family_id=job.family_id,
        search_profile_id=job.search_profile_id,
        for_update=True,
    )
    if profile is None:
        return False
    return _mark_search_candidate_terminal_failure_in_session(
        db,
        profile=profile,
        settings=settings,
        now=now,
    )


def _process_family_search_profile_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    embedding_client: EmbeddingClient | None,
    vector_store: VectorStore | None,
) -> None:
    """Execute one durable profile/document index job.

    The provider send and Qdrant handoff are deliberately split.  A persisted
    vector can be retried against Qdrant without a second embedding charge;
    an accounted send lacking durable vector output becomes terminal instead
    of being resent.
    """

    if vector_store is None and not is_search_vector_backend_enabled():
        with session_factory() as db:
            job = db.scalar(
                select(SearchIndexJob)
                .where(SearchIndexJob.id == job_id)
                .with_for_update()
            )
            if job is not None:
                _finish_job_in_session(job, vector_status="skipped", now=utcnow())
                db.commit()
        return

    prepared = _prepare_profile_embedding_attempt(
        job_id,
        session_factory=session_factory,
    )
    if prepared is None:
        return
    snapshot = prepared.snapshot
    store = vector_store or build_vector_store(
        get_settings(),
        qdrant_collection=prepared.qdrant_collection,
    )
    if prepared.handoff_only:
        _handoff_profile_pending_vector(
            job_id,
            snapshot=snapshot,
            vector_store=store,
            session_factory=session_factory,
        )
        return

    dispatched = False
    try:
        client = embedding_client or _build_profile_embedding_client(
            family_id=prepared.family_id,
            search_profile_id=prepared.search_profile_id,
            session_factory=session_factory,
        )
        job = _load_profile_job_snapshot(job_id, session_factory=session_factory)
        if job is None:
            return
        price_version_id = _require_job_price_version_id(job)
        if not _mark_profile_embedding_dispatch_pending(
            job_id,
            attempt_key=prepared.attempt_key,
            session_factory=session_factory,
        ):
            return
        dispatched = True
        result = client.embed_text(
            snapshot.semantic_text,
            attribution=system_embedding_attribution(
                family_id=job.family_id,
                logical_operation_id=prepared.attempt_key,
            ),
            attempt_key=prepared.attempt_key,
            usage_snapshot=EmbeddingUsageSnapshot(
                config_revision_id=job.config_revision_id,
                price_version_id=price_version_id,
                candidate=job.config_revision_id is None,
            ),
        )
    except EmbeddingUnavailableError as exc:
        # The exception carries a bounded provider diagnosis.  Persist it on
        # the job before returning so an Owner can understand a failed
        # candidate after the worker process and its in-memory state are gone.
        logger.warning(
            "Family search profile embedding failed job_id=%s family_id=%s profile_id=%s entity=%s:%s code=%s detail=%s",
            job_id,
            snapshot.family_id,
            snapshot.search_profile_id,
            snapshot.entity_type,
            snapshot.entity_id,
            exc.code,
            exc.safe_detail,
        )
        _mark_profile_job_failure(
            job_id,
            session_factory=session_factory,
            error=exc.safe_detail,
            error_code=exc.code,
            failure=exc,
            profile_status="failed",
            increment_provider_attempt=True,
            preserve_failure_diagnostics=dispatched,
        )
        return
    except ModelUsageError as exc:
        logger.warning(
            "Family search profile usage blocked job_id=%s family_id=%s profile_id=%s code=%s",
            job_id,
            snapshot.family_id,
            snapshot.search_profile_id,
            exc.code,
        )
        _mark_profile_job_failure(
            job_id,
            session_factory=session_factory,
            error="模型用量服务暂时不可用",
            error_code=exc.code,
            profile_status="failed",
            increment_provider_attempt=False,
            preserve_failure_diagnostics=dispatched,
        )
        return
    except Exception:
        _mark_profile_job_failure(
            job_id,
            session_factory=session_factory,
            error="搜索索引更新失败",
            error_code="search_index_failed",
            profile_status="failed",
            increment_provider_attempt=True,
            preserve_failure_diagnostics=dispatched,
        )
        logger.exception("Family search profile index job failed job_id=%s", job_id)
        return

    if len(result.vectors) != 1:
        _mark_profile_job_failure(
            job_id,
            session_factory=session_factory,
            error="嵌入服务返回结果不完整",
            error_code="search_embedding_response_invalid",
            profile_status="failed",
            increment_provider_attempt=True,
            preserve_failure_diagnostics=True,
        )
        return
    _persist_profile_provider_vector(
        job_id,
        snapshot=snapshot,
        attempt_key=prepared.attempt_key,
        vector=result.vectors[0],
        usage_event_id=result.usage_event_id,
        session_factory=session_factory,
    )
    _handoff_profile_pending_vector(
        job_id,
        snapshot=snapshot,
        vector_store=store,
        session_factory=session_factory,
    )


def _load_profile_job_snapshot(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> SearchIndexJob | None:
    with session_factory() as db:
        return db.get(SearchIndexJob, job_id)


def _require_job_price_version_id(job: SearchIndexJob) -> str:
    if not job.price_version_id:
        raise ValueError("search profile job price snapshot missing")
    return job.price_version_id


def _mark_profile_embedding_dispatch_pending(
    job_id: str,
    *,
    attempt_key: str,
    session_factory: Callable[[], Session],
) -> bool:
    """Persist uncertain dispatch state before invoking the embedding provider.

    If the worker exits uncleanly after sending the request and before saving
    the returned vector, startup recovery and stale-lock re-claim both see this
    durable marker and refuse to auto-resend a duplicate billable request.
    """

    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob)
            .where(SearchIndexJob.id == job_id)
            .with_for_update()
        )
        if (
            job is None
            or job.status != "running"
            or job.usage_attempt_key != attempt_key
        ):
            return False
        job.request_sent = True
        job.execution_certainty = ModelUsageExecutionCertainty.UNKNOWN.value
        job.updated_at = utcnow()
        db.commit()
    return True


def _prepare_profile_embedding_attempt(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> PreparedProfileEmbeddingAttempt | None:
    with session_factory() as db:
        settings = _lock_settings_for_profile_job(db, job_id=job_id)
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None or job.search_profile_id is None:
            return None
        resolved = _profile_job_document(db, job=job, for_update=True)
        if resolved is None:
            _mark_job_failure_in_session(
                job,
                error="索引对象不存在或已删除",
                error_code="search_index_target_missing",
                increment_provider_attempt=False,
                now=utcnow(),
            )
            _mark_candidate_failure_for_job(
                db,
                job=job,
                settings=settings,
                now=utcnow(),
            )
            db.commit()
            return None
        profile, profile_document, document = resolved
        if profile.status not in {
            FamilyModelSearchProfileStatus.PROVISIONING,
            FamilyModelSearchProfileStatus.ACTIVE,
        }:
            now = utcnow()
            if profile.status is FamilyModelSearchProfileStatus.FAILED:
                # A failed candidate is paused, not consumed.  Explicit retry
                # restores these jobs to queued so documents that never got a
                # Provider attempt can continue from where the rebuild stopped.
                _mark_search_candidate_terminal_failure_in_session(
                    db,
                    profile=profile,
                    settings=settings,
                    now=now,
                )
                job.status = "cancelled"
                job.vector_status = "pending"
                job.error = "候选搜索索引建立失败，等待重试"
                job.error_code = "search_rebuild_paused"
                _set_job_failure_diagnostics(job, None)
                job.locked_at = None
                job.completed_at = now
                job.updated_at = now
            else:
                _finish_job_in_session(job, vector_status="skipped", now=now)
            db.commit()
            return None
        if _search_document_deletion_is_fenced(
            db,
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
        ):
            _finish_job_in_session(job, vector_status="skipped", now=utcnow())
            db.commit()
            return None
        if not _search_entity_still_exists(db, job=job):
            _mark_job_failure_in_session(
                job,
                error="索引对象不存在或已删除",
                error_code="search_index_target_missing",
                increment_provider_attempt=False,
                now=utcnow(),
            )
            db.commit()
            return None
        if profile_document.content_hash != document.content_hash:
            profile_document = upsert_profile_document_snapshot(
                db,
                profile=profile,
                document=document,
            )
        snapshot = snapshot_profile_document(
            profile_document,
            document=document,
            search_profile=profile,
        )
        if _profile_document_already_indexed(
            profile_document,
            document,
        ) or _profile_job_is_superseded(
            db,
            job=job,
            profile_document=profile_document,
        ):
            _finish_job_in_session(job, vector_status="skipped", now=utcnow())
            db.commit()
            return None
        if profile_pending_vector_is_current(profile_document, snapshot):
            job.vector_status = "pending"
            job.error = None
            job.error_code = None
            _set_job_failure_diagnostics(job, None)
            job.updated_at = utcnow()
            db.commit()
            return PreparedProfileEmbeddingAttempt(
                family_id=profile.family_id,
                search_profile_id=profile.id,
                qdrant_collection=profile.qdrant_collection,
                snapshot=snapshot,
                attempt_key=job.usage_attempt_key or "",
                handoff_only=True,
            )
        if _attempt_output_is_unrecoverable(db, job=job):
            _mark_profile_terminal_missing_output_in_session(
                db,
                job,
                profile_document=profile_document,
                profile=profile,
                settings=settings,
                now=utcnow(),
            )
            db.commit()
            return None
        attempt_key = create_id("search-index-embedding")
        job.usage_attempt_key = attempt_key
        job.usage_event_id = None
        job.vector_status = "pending"
        job.error = None
        job.error_code = None
        _set_job_failure_diagnostics(job, None)
        job.updated_at = utcnow()
        profile_document.status = "indexing"
        profile_document.error_code = None
        profile_document.last_attempt_at = utcnow()
        prepared = PreparedProfileEmbeddingAttempt(
            family_id=profile.family_id,
            search_profile_id=profile.id,
            qdrant_collection=profile.qdrant_collection,
            snapshot=snapshot,
            attempt_key=attempt_key,
            handoff_only=False,
        )
        db.commit()
        return prepared


def _build_profile_embedding_client(
    *,
    family_id: str,
    search_profile_id: str,
    session_factory: Callable[[], Session],
) -> EmbeddingClient:
    """Resolve immutable metadata now; decrypt later through a fresh session."""

    with session_factory() as db:
        resolver = FamilyModelConfigurationResolver(db)
        binding = resolver.resolve_search_profile(family_id, search_profile_id)
        settings = get_settings()
        transport = ProviderTransport.from_settings(settings, policy=resolver.network_policy)

    def resolve_credential(
        search_profile: ResolvedSearchProfile,
        secret_version_id: str | None,
    ):
        with session_factory() as credential_db:
            return FamilyModelConfigurationResolver(
                credential_db
            ).resolve_dispatch_credential(search_profile, secret_version_id)

    return build_embedding_client(
        binding,
        transport=transport,
        resolve_dispatch_credential=resolve_credential,
        session_factory=session_factory,
    )


def _persist_profile_provider_vector(
    job_id: str,
    *,
    snapshot: object,
    attempt_key: str,
    vector: list[float],
    usage_event_id: str | None,
    session_factory: Callable[[], Session],
) -> None:
    from app.services.search.vector_indexing import SearchProfileDocumentSnapshot

    if not isinstance(snapshot, SearchProfileDocumentSnapshot):
        raise TypeError("search profile document snapshot required")
    with session_factory() as db:
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None or job.search_profile_id != snapshot.search_profile_id or job.usage_attempt_key != attempt_key:
            return
        resolved = _profile_job_document(db, job=job, for_update=True)
        if resolved is None:
            _mark_job_failure_in_session(
                job,
                error="索引对象不存在或已删除",
                error_code="search_index_target_missing",
                increment_provider_attempt=False,
                now=utcnow(),
            )
            db.commit()
            return
        profile, profile_document, _document = resolved
        try:
            persist_profile_pending_vector(
                profile_document,
                vector=vector,
                snapshot=snapshot,
                now=utcnow(),
            )
        except ValueError:
            # Content changed while the Provider request was in flight.  The
            # old output may not be attached to new text, so retain neither it
            # nor a retryable send identity.
            job.usage_attempt_key = None
            job.usage_event_id = None
            job.status = "queued"
            job.vector_status = "pending"
            job.error = None
            job.error_code = None
            _set_job_failure_diagnostics(job, None)
            job.locked_at = None
            job.completed_at = None
            job.updated_at = utcnow()
            profile_document.status = "pending"
            profile_document.vector_json = None
            profile_document.vector_dimensions = None
            refresh_profile_progress(db, profile=profile)
            db.commit()
            return
        job.usage_event_id = usage_event_id
        job.vector_status = "pending"
        job.error = None
        job.error_code = None
        _set_job_failure_diagnostics(job, None)
        job.attempt_count = (job.attempt_count or 0) + 1
        job.updated_at = utcnow()
        refresh_profile_progress(db, profile=profile)
        db.commit()


def _handoff_profile_pending_vector(
    job_id: str,
    *,
    snapshot: object,
    vector_store: VectorStore,
    session_factory: Callable[[], Session],
) -> None:
    from app.services.search.vector_indexing import SearchProfileDocumentSnapshot

    if not isinstance(snapshot, SearchProfileDocumentSnapshot):
        raise TypeError("search profile document snapshot required")
    with session_factory() as db:
        job = db.scalar(
            select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update()
        )
        if job is None:
            return
        resolved = _profile_job_document(db, job=job, for_update=True)
        deletion_intent = _search_document_deletion_is_fenced(
            db,
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
        ) or _search_document_deletion_was_completed(
            db,
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
        )
        if resolved is None:
            if deletion_intent:
                _finish_job_in_session(job, vector_status="skipped", now=utcnow())
            else:
                _mark_job_failure_in_session(
                    job,
                    error="索引对象不存在或已删除",
                    error_code="search_index_target_missing",
                    increment_provider_attempt=False,
                    now=utcnow(),
                )
            db.commit()
            return
        live_profile, profile_document, _document = resolved
        if deletion_intent:
            clear_profile_pending_vector(profile_document)
            _finish_job_in_session(job, vector_status="skipped", now=utcnow())
            db.commit()
            return
        if not _search_entity_still_exists(db, job=job):
            _mark_job_failure_in_session(
                job,
                error="索引对象不存在或已删除",
                error_code="search_index_target_missing",
                increment_provider_attempt=False,
                now=utcnow(),
            )
            db.commit()
            return
        handoff = prepare_profile_vector_handoff(
            profile_document,
            snapshot=snapshot,
            search_profile=live_profile,
        )
        if handoff is None:
            # The canonical/profile document changed after the Provider result
            # was persisted.  Never leave the claimed job in ``running`` and
            # never attach an old vector to the new content: discard the old
            # output and let the same job start a fresh attempt.
            clear_profile_pending_vector(profile_document)
            if live_profile.status in {
                FamilyModelSearchProfileStatus.PROVISIONING,
                FamilyModelSearchProfileStatus.ACTIVE,
            }:
                profile_document.status = "pending"
                profile_document.error_code = None
                job.usage_attempt_key = None
                job.usage_event_id = None
                job.status = "queued"
                job.vector_status = "pending"
                job.error = None
                job.error_code = None
                _set_job_failure_diagnostics(job, None)
            else:
                profile_document.status = "failed"
                profile_document.error_code = "search_rebuild_paused"
                _mark_job_failure_in_session(
                    job,
                    error="候选搜索索引建立已停止",
                    error_code="search_rebuild_paused",
                    increment_provider_attempt=False,
                    vector_status="skipped",
                    now=utcnow(),
                )
            job.locked_at = None
            if job.status == "queued":
                job.completed_at = None
            job.updated_at = utcnow()
            refresh_profile_progress(db, profile=live_profile)
            db.commit()
            return
        db.commit()
    try:
        write_profile_vector_handoff(handoff, vector_store=vector_store)
    except VectorStoreUnavailableError as exc:
        logger.warning(
            "Search vector handoff failed; vector store unavailable job_id=%s family_id=%s profile_id=%s collection=%s entity=%s:%s error=%s",
            job_id,
            snapshot.family_id,
            snapshot.search_profile_id,
            getattr(vector_store, "collection", None),
            snapshot.entity_type,
            snapshot.entity_id,
            exc,
        )
        cleanup_required = False
        with session_factory() as db:
            job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
            if job is None:
                return
            resolved = _profile_job_document(db, job=job, for_update=True)
            if _profile_vector_write_requires_cleanup(
                db,
                job=job,
                resolved=resolved,
            ):
                _mark_profile_point_deletion_pending_in_session(job, now=utcnow())
                db.commit()
                cleanup_required = True
            elif resolved is not None:
                live_profile, profile_document, _document = resolved
                if profile_pending_vector_is_current(profile_document, snapshot):
                    profile_document.error_code = "search_vector_unavailable"
                    _mark_job_failure_in_session(
                        job,
                        error="搜索向量服务暂时不可用，内容已保存，服务恢复后会自动补写",
                        error_code="search_vector_unavailable",
                        increment_provider_attempt=False,
                        vector_status="pending",
                        now=utcnow(),
                    )
                    refresh_profile_progress(db, profile=live_profile)
                    db.commit()
        if cleanup_required:
            _process_search_profile_point_deletion_job(
                job_id,
                session_factory=session_factory,
                vector_store=vector_store,
            )
        return
    cleanup_required = False
    with session_factory() as db:
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None:
            return
        resolved = _profile_job_document(db, job=job, for_update=True)
        if _profile_vector_write_requires_cleanup(
            db,
            job=job,
            resolved=resolved,
        ):
            _mark_profile_point_deletion_pending_in_session(job, now=utcnow())
            db.commit()
            cleanup_required = True
        else:
            live_profile, profile_document, _document = resolved
        if not cleanup_required and not profile_pending_vector_is_current(
            profile_document,
            snapshot,
        ):
            job.status = "queued"
            job.vector_status = "pending"
            job.locked_at = None
            job.completed_at = None
            job.updated_at = utcnow()
            db.commit()
            return
        if not cleanup_required:
            clear_profile_pending_vector(profile_document)
            profile_document.status = "indexed"
            profile_document.error_code = None
            profile_document.indexed_at = utcnow()
            _finish_job_in_session(job, vector_status="indexed", now=utcnow())
            refresh_profile_progress(db, profile=live_profile)
            provisioning_profile_id = (
                live_profile.id
                if live_profile.status is FamilyModelSearchProfileStatus.PROVISIONING
                else None
            )
            family_id = live_profile.family_id
            db.commit()
    if cleanup_required:
        _process_search_profile_point_deletion_job(
            job_id,
            session_factory=session_factory,
            vector_store=vector_store,
        )
        return
    if provisioning_profile_id:
        _activate_profile_if_ready(
            family_id=family_id,
            profile_id=provisioning_profile_id,
            session_factory=session_factory,
        )


def _profile_vector_write_requires_cleanup(
    db: Session,
    *,
    job: SearchIndexJob,
    resolved: tuple[
        FamilySearchProfile,
        FamilySearchProfileDocument,
        SearchDocument,
    ]
    | None,
) -> bool:
    return (
        resolved is None
        or _search_document_deletion_is_fenced(
            db,
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
        )
        or _search_document_deletion_was_completed(
            db,
            family_id=job.family_id,
            entity_type=job.entity_type,
            entity_id=job.entity_id,
        )
        or not _search_entity_still_exists(db, job=job)
    )


def _mark_profile_job_failure(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    error: str,
    error_code: str,
    profile_status: str,
    increment_provider_attempt: bool,
    failure: EmbeddingUnavailableError | None = None,
    preserve_failure_diagnostics: bool = False,
) -> None:
    with session_factory() as db:
        settings = _lock_settings_for_profile_job(db, job_id=job_id)
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None:
            return
        resolved = _profile_job_document(db, job=job, for_update=True)
        if resolved is None:
            _mark_job_failure_in_session(
                job,
                error=error,
                error_code=error_code,
                failure=failure,
                preserve_failure_diagnostics=preserve_failure_diagnostics,
                increment_provider_attempt=increment_provider_attempt,
                now=utcnow(),
            )
            if (
                (job.attempt_count or 0) >= MAX_ATTEMPTS
                or _job_has_unrecoverable_dispatch_state(job)
            ):
                _mark_candidate_failure_for_job(
                    db,
                    job=job,
                    settings=settings,
                    now=utcnow(),
                )
            db.commit()
            return
        profile, profile_document, _document = resolved
        profile_document.status = profile_status
        profile_document.error_code = error_code
        if profile_status != "pending_handoff":
            clear_profile_pending_vector(profile_document)
        _mark_job_failure_in_session(
            job,
            error=error,
            error_code=error_code,
            failure=failure,
            preserve_failure_diagnostics=preserve_failure_diagnostics,
            increment_provider_attempt=increment_provider_attempt,
            now=utcnow(),
        )
        if (
            profile.status is FamilyModelSearchProfileStatus.PROVISIONING
            and (
                (job.attempt_count or 0) >= MAX_ATTEMPTS
                or _job_has_unrecoverable_dispatch_state(job)
            )
        ):
            _mark_search_candidate_terminal_failure_in_session(
                db,
                profile=profile,
                settings=settings,
                now=utcnow(),
            )
        else:
            refresh_profile_progress(db, profile=profile)
        db.commit()


def _mark_unexpected_search_index_job_failure(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> None:
    """Make an escaped worker exception durable without risking a duplicate send."""

    with session_factory() as db:
        settings = _lock_settings_for_profile_job(db, job_id=job_id)
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None or job.status == "succeeded":
            return
        if job.vector_status == SEARCH_PROFILE_POINT_DELETE_PENDING:
            _mark_job_failure_in_session(
                job,
                error="搜索索引后台任务异常退出",
                error_code="search_index_worker_failed",
                increment_provider_attempt=True,
                vector_status=SEARCH_PROFILE_POINT_DELETE_PENDING,
                now=utcnow(),
            )
            db.commit()
            return
        if job.vector_status == SEARCH_DOCUMENT_DELETE_PENDING:
            now = utcnow()
            if _search_entity_exists_for_deletion(db, job=job):
                _cancel_deletion_and_repair_restored_entity(db, job=job, now=now)
                db.commit()
                return
            _mark_job_failure_in_session(
                job,
                error="搜索索引后台任务异常退出",
                error_code="search_index_worker_failed",
                increment_provider_attempt=True,
                vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
                now=now,
            )
            db.commit()
            return
        resolved = _profile_job_document(db, job=job, for_update=True) if job.search_profile_id else None
        if resolved is None:
            _mark_job_failure_in_session(
                job,
                error="搜索索引后台任务异常退出",
                error_code="search_index_worker_failed",
                # Canonical jobs and profile jobs whose target disappeared
                # have not sent a Provider request.  Count the local worker
                # attempt so a persistently broken job cannot retry forever.
                increment_provider_attempt=True,
                now=utcnow(),
            )
            if (
                (job.attempt_count or 0) >= MAX_ATTEMPTS
                or _job_has_unrecoverable_dispatch_state(job)
            ):
                _mark_candidate_failure_for_job(
                    db,
                    job=job,
                    settings=settings,
                    now=utcnow(),
                )
            db.commit()
            return

        profile, profile_document, _document = resolved
        if _profile_document_already_indexed(
            profile_document,
            _document,
        ) or _profile_job_is_superseded(
            db,
            job=job,
            profile_document=profile_document,
        ):
            _finish_job_in_session(job, vector_status="skipped", now=utcnow())
        elif profile_document.status == "pending_handoff" and profile_document.vector_json is not None:
            _mark_job_failure_in_session(
                job,
                error="搜索向量写入暂时中断，稍后会继续",
                error_code="search_vector_unavailable",
                increment_provider_attempt=False,
                vector_status="pending",
                now=utcnow(),
            )
            refresh_profile_progress(db, profile=profile)
        elif _attempt_output_is_unrecoverable(db, job=job):
            _mark_profile_terminal_missing_output_in_session(
                db,
                job,
                profile_document=profile_document,
                profile=profile,
                settings=settings,
                now=utcnow(),
            )
        else:
            profile_document.status = "failed"
            profile_document.error_code = "search_index_worker_failed"
            clear_profile_pending_vector(profile_document)
            _mark_job_failure_in_session(
                job,
                error="搜索索引后台任务异常退出",
                error_code="search_index_worker_failed",
                increment_provider_attempt=True,
                now=utcnow(),
            )
            if (job.attempt_count or 0) >= MAX_ATTEMPTS:
                _mark_search_candidate_terminal_failure_in_session(
                    db,
                    profile=profile,
                    settings=settings,
                    now=utcnow(),
                )
            else:
                refresh_profile_progress(db, profile=profile)
        db.commit()


def _mark_profile_terminal_missing_output_in_session(
    db: Session,
    job: SearchIndexJob,
    *,
    profile_document: FamilySearchProfileDocument,
    profile: FamilySearchProfile,
    settings: FamilyModelSettings | None = None,
    now: datetime,
) -> bool:
    profile_document.status = "failed"
    profile_document.error_code = EMBEDDING_OUTPUT_UNAVAILABLE
    clear_profile_pending_vector(profile_document)
    _mark_terminal_missing_output(job, now=now)
    return _mark_search_candidate_terminal_failure_in_session(
        db,
        profile=profile,
        settings=settings,
        now=now,
    )


def _mark_profile_job_terminal_missing_output(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> None:
    with session_factory() as db:
        settings = _lock_settings_for_profile_job(db, job_id=job_id)
        job = db.scalar(select(SearchIndexJob).where(SearchIndexJob.id == job_id).with_for_update())
        if job is None:
            return
        resolved = _profile_job_document(db, job=job, for_update=True)
        if resolved is None:
            _mark_terminal_missing_output(job, now=utcnow())
            _mark_candidate_failure_for_job(
                db,
                job=job,
                settings=settings,
                now=utcnow(),
            )
        else:
            profile, profile_document, _document = resolved
            _mark_profile_terminal_missing_output_in_session(
                db,
                job,
                profile_document=profile_document,
                profile=profile,
                settings=settings,
                now=utcnow(),
            )
        db.commit()


def _start_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    claimed: bool,
) -> bool:
    with session_factory() as db:
        # A job can be submitted by the worker and an explicit retry at the
        # same time.  Lock its state transition so only one caller obtains the
        # provider-send ownership before the external embedding call.
        job = db.scalar(
            select(SearchIndexJob)
            .where(SearchIndexJob.id == job_id)
            .with_for_update()
        )
        if job is None:
            return False
        now = utcnow()
        stale_lock_cutoff = now - JOB_LOCK_STALE_AFTER
        locked_at = _normalize_utc_datetime(job.locked_at)
        if (
            not claimed
            and job.status == "running"
            and locked_at is not None
            and locked_at > stale_lock_cutoff
        ):
            return False
        if job.status in {"succeeded", "budget_blocked"}:
            return False
        if (
            job.status == "failed"
            and (job.attempt_count or 0) >= MAX_ATTEMPTS
            and job.vector_status
            not in {"pending", SEARCH_PROFILE_POINT_DELETE_PENDING}
        ):
            return False
        job.status = "running"
        job.locked_at = now
        job.started_at = job.started_at or now
        if job.search_profile_id is None:
            job.error = None
            job.error_code = None
            _set_job_failure_diagnostics(job, None)
        job.updated_at = now
        db.commit()
    return True


def _job_has_unrecoverable_dispatch_state(job: SearchIndexJob) -> bool:
    if job.execution_certainty is not None:
        return (
            job.execution_certainty
            != ModelUsageExecutionCertainty.CONFIRMED_NOT_EXECUTED.value
        )
    return job.request_sent is True


def _attempt_output_is_unrecoverable(db: Session, *, job: SearchIndexJob) -> bool:
    if _job_has_unrecoverable_dispatch_state(job):
        return True
    if not job.usage_attempt_key:
        return False
    event = db.scalar(
        select(ModelUsageEvent).where(
            ModelUsageEvent.family_id == job.family_id,
            ModelUsageEvent.attempt_key == job.usage_attempt_key,
        )
    )
    if event is not None:
        return event.execution_certainty is not ModelUsageExecutionCertainty.CONFIRMED_NOT_EXECUTED
    return False


def _mark_job_failure_in_session(
    job: SearchIndexJob,
    *,
    error: str,
    error_code: str,
    increment_provider_attempt: bool,
    vector_status: str = "failed",
    failure: EmbeddingUnavailableError | None = None,
    preserve_failure_diagnostics: bool = False,
    now: datetime,
) -> None:
    job.status = "failed"
    job.vector_status = vector_status
    job.error = error
    job.error_code = error_code
    if failure is not None:
        _set_job_failure_diagnostics(
            job,
            failure,
            preserve_dispatch_certainty=preserve_failure_diagnostics,
        )
    elif not preserve_failure_diagnostics:
        _set_job_failure_diagnostics(job, None)
    if increment_provider_attempt:
        job.attempt_count = (job.attempt_count or 0) + 1
    job.locked_at = None
    job.completed_at = now
    job.updated_at = now


def _mark_terminal_missing_output(job: SearchIndexJob, *, now: datetime) -> None:
    _mark_job_failure_in_session(
        job,
        error="嵌入结果无法恢复，请更新内容后重试",
        error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
        increment_provider_attempt=False,
        preserve_failure_diagnostics=True,
        now=now,
    )
    job.attempt_count = max(job.attempt_count or 0, MAX_ATTEMPTS)


def _set_job_failure_diagnostics(
    job: SearchIndexJob,
    failure: EmbeddingUnavailableError | None,
    *,
    preserve_dispatch_certainty: bool = False,
) -> None:
    """Copy only safe embedding diagnostics onto a durable job row."""

    if failure is None:
        job.provider_http_status = None
        job.provider_error_code = None
        job.provider_error_message = None
        job.request_sent = None
        job.execution_certainty = None
        return
    job.provider_http_status = failure.provider_http_status
    job.provider_error_code = failure.provider_error_code
    job.provider_error_message = failure.provider_error_message
    if (
        not preserve_dispatch_certainty
        or failure.request_sent is not None
        or failure.execution_certainty is not None
    ):
        job.request_sent = failure.request_sent
        job.execution_certainty = failure.execution_certainty


def _mark_search_candidate_terminal_failure_in_session(
    db: Session,
    *,
    profile: FamilySearchProfile,
    settings: FamilyModelSettings | None,
    now: datetime,
) -> bool:
    """Converge a provisioning candidate after an unrecoverable job failure.

    A candidate is an all-or-nothing replacement: once one document cannot be
    produced, no remaining queued work should keep running and the draft must
    point back to the active Embedding identity.  Callers that already hold a
    job/profile lock may pass ``settings=None`` and restore the draft in a
    follow-up transaction; callers with the normal settings lock do it here.
    """

    if profile.status not in {
        FamilyModelSearchProfileStatus.PROVISIONING,
        FamilyModelSearchProfileStatus.FAILED,
    }:
        refresh_profile_progress(db, profile=profile)
        return False
    if profile.status is FamilyModelSearchProfileStatus.PROVISIONING:
        profile.status = FamilyModelSearchProfileStatus.FAILED
    _pause_queued_profile_jobs(db, profile=profile, now=now)
    if settings is not None:
        from app.services.family_model_settings.drafts import (
            restore_active_embedding_after_failed_search_replacement,
        )

        restore_active_embedding_after_failed_search_replacement(
            db,
            family_id=profile.family_id,
            failed_search_profile_id=profile.id,
            settings=settings,
        )
    refresh_profile_progress(db, profile=profile)
    return True


def _pause_queued_profile_jobs(
    db: Session,
    *,
    profile: FamilySearchProfile,
    now: datetime,
) -> None:
    """Keep unstarted candidate work recoverable after one terminal failure."""

    queued_jobs = tuple(
        db.scalars(
            select(SearchIndexJob)
            .where(
                SearchIndexJob.family_id == profile.family_id,
                SearchIndexJob.search_profile_id == profile.id,
                SearchIndexJob.status == "queued",
            )
            .with_for_update(skip_locked=True)
        )
    )
    for queued_job in queued_jobs:
        queued_job.status = "cancelled"
        queued_job.vector_status = "pending"
        queued_job.error = "候选搜索索引建立失败，等待重试"
        queued_job.error_code = "search_rebuild_paused"
        _set_job_failure_diagnostics(queued_job, None)
        queued_job.locked_at = None
        queued_job.completed_at = now
        queued_job.updated_at = now


def _finish_job_in_session(job: SearchIndexJob, *, vector_status: str, now: datetime) -> None:
    job.status = "succeeded"
    job.vector_status = vector_status
    job.error = None
    job.error_code = None
    _set_job_failure_diagnostics(job, None)
    job.locked_at = None
    job.completed_at = now
    job.updated_at = now


def _activate_profile_if_ready(
    *,
    family_id: str,
    profile_id: str,
    session_factory: Callable[[], Session],
) -> None:
    """Recount after job commit, then switch or expose a failed cutover."""

    from app.services.family_model_settings.errors import FamilyModelSettingsError
    from app.services.family_model_settings.search_profiles import activate_ready_search_profile

    with session_factory() as db:
        profile = require_search_profile(
            db,
            family_id=family_id,
            search_profile_id=profile_id,
        )
        if profile.status is not FamilyModelSearchProfileStatus.PROVISIONING:
            return
        counts = refresh_profile_progress(db, profile=profile)
        db.commit()
    if not counts.ready:
        return

    try:
        with session_factory() as db:
            activate_ready_search_profile(
                db,
                family_id=family_id,
                profile_id=profile_id,
            )
            db.commit()
    except FamilyModelSettingsError:
        logger.exception(
            "Ready search profile activation failed family_id=%s profile_id=%s",
            family_id,
            profile_id,
        )
        with session_factory() as db:
            settings = lock_family_model_settings(db, family_id=family_id)
            profile = require_search_profile(
                db,
                family_id=family_id,
                search_profile_id=profile_id,
                for_update=True,
            )
            if settings.active_search_profile_id == profile.id:
                return
            if profile.status in {
                FamilyModelSearchProfileStatus.PROVISIONING,
                FamilyModelSearchProfileStatus.FAILED,
            }:
                _mark_search_candidate_terminal_failure_in_session(
                    db,
                    profile=profile,
                    settings=settings,
                    now=utcnow(),
                )
            db.commit()


def _enqueue_stale_meal_plan_jobs_for_food(
    db: Session,
    *,
    food: Food,
    user_id: str,
) -> int:
    """Catch FoodPlanItems whose SearchDocument is missing or stale after a Food/Recipe change.

    Runs inside the post-commit search worker session with a fresh database snapshot, so
    concurrently created plans that a write-time stale snapshot or exhausted MySQL pool
    missed are still converged once the food index job executes.
    """
    plan_items = list(
        db.scalars(
            select(FoodPlanItem)
            .where(
                FoodPlanItem.family_id == food.family_id,
                FoodPlanItem.food_id == food.id,
            )
            .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
            .order_by(FoodPlanItem.id.asc())
        )
    )
    if not plan_items:
        return 0

    plan_ids = [item.id for item in plan_items]
    docs_by_id = {
        doc.entity_id: doc
        for doc in db.scalars(
            select(SearchDocument).where(
                SearchDocument.family_id == food.family_id,
                SearchDocument.entity_type == "meal_plan",
                SearchDocument.entity_id.in_(plan_ids),
            )
        )
    }
    enqueued = 0
    for item in plan_items:
        expected = build_meal_plan_search_document(item)
        existing_doc = docs_by_id.get(item.id)
        if existing_doc is None or existing_doc.content_hash != expected.content_hash:
            enqueue_search_index_job(
                db,
                family_id=food.family_id,
                user_id=user_id,
                entity_type="meal_plan",
                entity_id=item.id,
                target_name=food.name,
            )
            enqueued += 1
    return enqueued


def _upsert_entity_search_document(db: Session, *, job: SearchIndexJob) -> SearchDocument | None:
    if job.entity_type == "ingredient":
        ingredient = db.scalar(select(Ingredient).where(Ingredient.family_id == job.family_id, Ingredient.id == job.entity_id))
        if ingredient is None:
            raise ValueError("索引对象不存在或已删除")
        if ingredient.archived_at is not None:
            delete_search_document(
                db,
                family_id=job.family_id,
                entity_type="ingredient",
                entity_id=job.entity_id,
                delete_vector=True,
                user_id=job.user_id,
            )
            return None
        job.target_name = ingredient.name[:255]
        return upsert_ingredient_search_document(db, ingredient)

    if job.entity_type == "food":
        food = db.scalar(
            select(Food)
            .where(Food.family_id == job.family_id, Food.id == job.entity_id)
            .options(selectinload(Food.recipe))
        )
        if food is None or food.archived_at is not None:
            delete_search_document(
                db,
                family_id=job.family_id,
                entity_type="food",
                entity_id=job.entity_id,
                delete_vector=True,
                user_id=job.user_id,
            )
            return None
        job.target_name = food.name[:255]
        document = upsert_food_search_document(db, food)
        _enqueue_stale_meal_plan_jobs_for_food(db, food=food, user_id=job.user_id)
        return document

    if job.entity_type == "recipe":
        recipe = db.scalar(
            select(Recipe)
            .where(Recipe.family_id == job.family_id, Recipe.id == job.entity_id)
            .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps))
        )
        if recipe is None:
            raise ValueError("索引对象不存在或已删除")
        if recipe.archived_at is not None:
            delete_search_document(
                db,
                family_id=job.family_id,
                entity_type="recipe",
                entity_id=job.entity_id,
                delete_vector=True,
                user_id=job.user_id,
            )
            return None
        job.target_name = recipe.title[:255]
        return upsert_recipe_search_document(db, recipe)

    if job.entity_type == "meal_plan":
        item = db.scalar(
            select(FoodPlanItem)
            .where(FoodPlanItem.family_id == job.family_id, FoodPlanItem.id == job.entity_id)
            .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
        )
        if item is None:
            raise ValueError("索引对象不存在或已删除")
        job.target_name = ((item.food.name if item.food is not None else "") or item.note or "餐食计划")[:255]
        return upsert_meal_plan_search_document(db, item)

    raise ValueError("Unsupported search index entity type")


class SearchIndexWorker:
    def __init__(self, *, session_factory: Callable[[], Session] = SessionLocal) -> None:
        self._session_factory = session_factory
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._futures: set[Future[None]] = set()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._recover_startup_jobs()
        self._executor = ThreadPoolExecutor(
            max_workers=WORKER_MAX_IN_FLIGHT,
            thread_name_prefix="culina-search-index",
        )
        self._thread = Thread(target=self._run, name="culina-search-index-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        self._futures.clear()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                completed = {future for future in self._futures if future.done()}
                for future in completed:
                    try:
                        future.result()
                    except Exception:
                        logger.exception("Search index worker future failed")
                self._futures.difference_update(completed)
                available_slots = WORKER_MAX_IN_FLIGHT - len(self._futures)
                if available_slots <= 0:
                    self._stop_event.wait(WORKER_SCAN_INTERVAL_SECONDS)
                    continue
                with self._session_factory() as db:
                    recover_interrupted_search_index_jobs(db)
                    job_ids = claim_pending_search_index_jobs(db, limit=available_slots)
                if self._executor is None:
                    return
                for job_id in job_ids:
                    self._futures.add(self._executor.submit(
                        process_search_index_job,
                        job_id,
                        session_factory=self._session_factory,
                        claimed=True,
                    ))
            except Exception:
                logger.exception("Search index worker scan failed")
            self._stop_event.wait(WORKER_SCAN_INTERVAL_SECONDS)

    def _recover_startup_jobs(self) -> None:
        try:
            with self._session_factory() as db:
                recovered_count = recover_interrupted_search_index_jobs(db)
            if recovered_count:
                logger.info("Recovered interrupted search index jobs count=%s", recovered_count)
        except Exception:
            logger.exception("Search index worker startup recovery failed")
