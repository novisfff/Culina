from __future__ import annotations

import inspect
import logging
import math
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from time import perf_counter

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.core.config import get_settings
from app.core.enums import (
    FamilyModelSearchProfileStatus,
    FoodType,
    InventoryAvailabilityLevel,
    ModelUsageAttributionKind,
    ModelUsageOperationSource,
)
from app.core.utils import create_id
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    MealLog,
    MealLogFood,
    Recipe,
    RecipeCookLog,
    SearchDocument,
)
from app.db.session import SessionLocal
from app.models.family_model_settings import FamilySearchProfile
from app.repos.family_model_settings.configurations import (
    get_config_revision,
    get_search_profile,
)
from app.repos.family_model_settings.profiles import get_family_model_settings
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    EmbeddingUsageSnapshot,
    ResolvedCapabilityBinding,
    ResolvedSearchProfile,
)
from app.services.clock import today_for_family
from app.services.ingredient_units import UnitConversionError
from app.services.ingredient_inventory_state import state_is_usable
from app.services.inventory_usage import (
    load_available_inventory_by_ingredient,
    load_presence_states_for_ingredients,
    recipe_availability_summary,
    remaining_quantity,
    tracks_quantity,
)
from app.services.model_usage.errors import ModelUsageContractError, ModelUsageError
from app.services.model_usage.pricing import lock_active_model_price_snapshot
from app.services.model_usage.types import UsageAttribution
from app.services.search.embeddings import (
    EmbeddingClient,
    EmbeddingUnavailableError,
    MeteredEmbeddingResult,
    build_embedding_client,
)
from app.services.search.constants import (
    SEARCH_LITERAL_FALLBACK_MIN_SCORE,
    SEARCH_RERANK_CANDIDATE_LIMIT,
    SEARCH_RERANK_MIN_SCORE,
    SEARCH_SEMANTIC_MIN_SCORE,
)
from app.services.search.keyword_store import KeywordMatchMode, KeywordSearchHit, search_exact_name_documents, search_keyword_documents
from app.services.search.local_ranking import SearchConfidenceLevel, rank_local_candidates
from app.services.search.query_analysis import SearchQueryProfile, analyze_search_query
from app.services.search.ranking_features import SearchRankingCandidate, build_ranking_candidate
from app.services.search.rerank import (
    RerankClient,
    RerankDependencies,
    RerankUnavailableError,
    build_rerank_client,
)
from app.services.search.scoring import SearchBusinessSignals, business_score_candidates
from app.services.search.vector_store import (
    VectorSearchHit,
    VectorStore,
    VectorStoreUnavailableError,
    build_vector_store,
    is_search_vector_backend_enabled,
)

logger = logging.getLogger(__name__)

MAX_RERANK_DOCUMENT_CHARS = 2048
_SEMANTIC_RECALL_EXECUTOR = ThreadPoolExecutor(
    max_workers=8,
    thread_name_prefix="search-semantic",
)


@dataclass(frozen=True, slots=True)
class FamilySearchRuntime:
    """One immutable query-time view of a family's search capabilities.

    The active configuration, active price and active search-profile pointers
    are captured together while the settings row is locked.  The object itself
    never includes credential plaintext and remains valid if an Owner changes
    settings while the request is already running.
    """

    family_managed: bool
    embedding: ResolvedSearchProfile | None
    embedding_usage_snapshot: EmbeddingUsageSnapshot | None
    rerank: ResolvedCapabilityBinding | None
    rerank_price_version_id: str | None
    embedding_degradation_code: str | None = None


def _profile_degradation_code(profile: FamilySearchProfile | None) -> str:
    if profile is None:
        return "search_embedding_unavailable"
    if profile.status is FamilyModelSearchProfileStatus.PROVISIONING:
        return "search_embedding_provisioning"
    if profile.status is FamilyModelSearchProfileStatus.FAILED:
        return "search_embedding_failed"
    if profile.status is FamilyModelSearchProfileStatus.CANCELLED:
        return "search_embedding_cancelled"
    return "search_embedding_unavailable"


def _unconfigured_family_search_runtime() -> FamilySearchRuntime:
    """Represent a family with no published model search configuration.

    This is deliberately keyword-only.  In particular, it must not revive the
    removed process-wide provider branch when an older caller creates a family
    row and immediately asks the AI tools to search it.
    """

    return FamilySearchRuntime(
        family_managed=True,
        embedding=None,
        embedding_usage_snapshot=None,
        rerank=None,
        rerank_price_version_id=None,
        embedding_degradation_code="search_embedding_not_configured",
    )


def resolve_family_search_runtime(
    db: Session,
    *,
    family_id: str,
    resolver: FamilyModelConfigurationResolver | None = None,
) -> FamilySearchRuntime:
    """Capture the active family search identities before any provider I/O.

    A missing settings row or an unpublished configuration is deliberately
    keyword-only: no global Provider configuration is consulted for a family.
    """

    settings = get_family_model_settings(db, family_id=family_id)
    if settings is None:
        return _unconfigured_family_search_runtime()

    try:
        active = lock_active_model_price_snapshot(db, family_id=family_id)
    except ModelUsageError as exc:
        # A family that has not published all seven capability prices must
        # retain reliable local search rather than falling back to legacy env.
        degradation_code = (
            "search_configuration_corrupt"
            if exc.code in {
                "family_model_config_pointer_invalid",
                "family_model_price_pointer_invalid",
                "family_model_search_profile_pointer_invalid",
            }
            else "search_embedding_not_configured"
        )
        return FamilySearchRuntime(
            family_managed=True,
            embedding=None,
            embedding_usage_snapshot=None,
            rerank=None,
            rerank_price_version_id=None,
            embedding_degradation_code=degradation_code,
        )

    resolved = resolver or FamilyModelConfigurationResolver(db)
    rerank: ResolvedCapabilityBinding | None
    try:
        rerank = resolved.optional_revision_variant(
            family_id,
            active.config_revision_id,
            "rerank",
            "search",
        )
    except FamilyModelSettingsError:
        rerank = None

    profile_id = active.search_profile_id
    profile: FamilySearchProfile | None = None
    if profile_id is None:
        revision = get_config_revision(
            db,
            family_id=family_id,
            config_revision_id=active.config_revision_id,
        )
        profile_id = revision.search_profile_id if revision is not None else None
    if profile_id is not None:
        profile = get_search_profile(
            db,
            family_id=family_id,
            search_profile_id=profile_id,
        )

    embedding: ResolvedSearchProfile | None = None
    degradation_code: str | None = None
    if profile is not None and profile.status is FamilyModelSearchProfileStatus.ACTIVE:
        try:
            embedding = resolved.resolve_search_profile(family_id, profile.id)
        except FamilyModelSettingsError:
            degradation_code = "search_embedding_unavailable"
    else:
        degradation_code = (
            _profile_degradation_code(profile)
            if profile_id is not None
            else "search_embedding_not_configured"
        )

    return FamilySearchRuntime(
        family_managed=True,
        embedding=embedding,
        embedding_usage_snapshot=(
            EmbeddingUsageSnapshot(
                config_revision_id=active.config_revision_id,
                price_version_id=active.price_version_id,
                candidate=False,
            )
            if embedding is not None
            else None
        ),
        rerank=rerank,
        rerank_price_version_id=active.price_version_id if rerank is not None else None,
        embedding_degradation_code=degradation_code,
    )


def _family_search_client_dependencies(
    resolver: FamilyModelConfigurationResolver,
) -> tuple[ProviderTransport, object]:
    """Build fresh-session provider dependencies for the threaded query path."""

    settings = get_settings()
    transport = ProviderTransport.from_settings(settings, policy=resolver.network_policy)
    db = getattr(resolver, "db", None)
    get_bind = getattr(db, "get_bind", None)
    bind = get_bind() if callable(get_bind) else None
    credential_session_factory = (
        sessionmaker(
            bind=bind,
            autoflush=False,
            autocommit=False,
            future=True,
            class_=Session,
        )
        if bind is not None
        else SessionLocal
    )

    def resolve_credential(binding, secret_version_id):
        with credential_session_factory() as credential_db:
            return FamilyModelConfigurationResolver(
                credential_db,
                network_policy=resolver.network_policy,
                cipher=resolver.cipher,
            ).resolve_dispatch_credential(binding, secret_version_id)

    return transport, resolve_credential


def _pending_write_search_runtime() -> FamilySearchRuntime:
    """Fail closed when a caller holds uncommitted work in this Session.

    A request-scoped Session with pending ORM writes cannot safely be committed
    just to release the settings-row lock.  Search is read-only, so the safe
    outcome is local keyword ranking rather than holding a DB transaction over
    provider or Qdrant I/O.
    """

    return FamilySearchRuntime(
        family_managed=True,
        embedding=None,
        embedding_usage_snapshot=None,
        rerank=None,
        rerank_price_version_id=None,
        embedding_degradation_code="search_embedding_unavailable",
    )


def _resolve_hybrid_search_runtime(
    db: Session,
    *,
    family_id: str,
    resolver: FamilyModelConfigurationResolver | None,
) -> tuple[FamilySearchRuntime, FamilyModelConfigurationResolver | None]:
    """Capture and release the family settings lock before remote search I/O.

    ``lock_active_model_price_snapshot()`` intentionally takes a row lock so
    a query gets one coherent config/price view.  Leaving that lock open while
    a provider request or Qdrant query is in flight would serialize unrelated
    Owner changes, so a clean request session is committed immediately after
    the immutable runtime object is built.  We never commit a caller's pending
    work merely to make search semantic.
    """

    if db.new or db.dirty or db.deleted:
        with db.no_autoflush:
            settings = get_family_model_settings(db, family_id=family_id)
        if settings is not None:
            return _pending_write_search_runtime(), None
        return _unconfigured_family_search_runtime(), None

    with db.no_autoflush:
        settings = get_family_model_settings(db, family_id=family_id)
    if settings is None:
        # Release the harmless read transaction before local-only ranking.
        if db.in_transaction():
            db.commit()
        return _unconfigured_family_search_runtime(), None

    resolved = resolver or FamilyModelConfigurationResolver(db)
    try:
        runtime = resolve_family_search_runtime(
            db,
            family_id=family_id,
            resolver=resolved,
        )
    except Exception:
        # The precondition above guarantees there is no caller-owned write to
        # discard.  Roll back so a failed snapshot cannot retain a DB lock.
        db.rollback()
        raise
    if db.in_transaction():
        db.commit()
    return runtime, resolved


@dataclass
class HybridSearchResult:
    entity_type: str
    entity_id: str
    score: float
    keyword_score: float = 0.0
    semantic_score: float = 0.0
    business_score: float = 0.0
    exact_name_match: bool = False
    local_score: float = 0.0
    literal_score: float = 0.0
    literal_reason: str = ""
    match_reason: list[str] = field(default_factory=list)


@dataclass
class HybridSearchResponse:
    items: list[HybridSearchResult]
    total: int
    query: str
    search_mode: str = "hybrid"
    degraded: bool = False
    degradation_code: str | None = None


@dataclass(frozen=True)
class HybridSearchDiagnostics:
    query_profile: str
    keyword_candidate_count: int
    semantic_candidate_count: int
    dual_source_count: int
    level_0_count: int
    level_1_count: int
    level_2_count: int
    level_3_count: int
    level_4_count: int
    local_ranking_duration_ms: float

    def as_log_fields(self, *, rerank_used: bool, degradation_code: str | None) -> dict[str, object]:
        return {
            "query_profile": self.query_profile,
            "keyword_candidate_count": self.keyword_candidate_count,
            "semantic_candidate_count": self.semantic_candidate_count,
            "dual_source_count": self.dual_source_count,
            "level_0_count": self.level_0_count,
            "level_1_count": self.level_1_count,
            "level_2_count": self.level_2_count,
            "level_3_count": self.level_3_count,
            "level_4_count": self.level_4_count,
            "local_ranking_duration_ms": round(self.local_ranking_duration_ms, 3),
            "rerank_used": rerank_used,
            "degradation_code": degradation_code,
        }


MAX_SEARCH_OFFSET = 200
MAX_SEARCH_RECALL_LIMIT = 400


def hybrid_search(
    db: Session,
    *,
    family_id: str,
    user_id: str | None = None,
    query: str,
    scopes: list[str],
    limit: int,
    offset: int,
    allowed_entity_ids_by_scope: dict[str, set[str]] | None = None,
    max_recall_limit: int | None = MAX_SEARCH_RECALL_LIMIT,
    embedding_client: EmbeddingClient | None = None,
    vector_store: VectorStore | None = None,
    rerank_client: RerankClient | None = None,
    family_resolver: FamilyModelConfigurationResolver | None = None,
) -> HybridSearchResponse:
    search_started_at = perf_counter()
    response_query = query.strip()
    profile = analyze_search_query(response_query)
    if not profile.compact_text:
        return HybridSearchResponse(items=[], total=0, query=response_query, degraded=False)
    recall_query = profile.normalized_text

    settings = get_settings()
    normalized_offset = max(0, offset)
    effective_limit = max(1, limit)
    capped_window = min(normalized_offset, MAX_SEARCH_OFFSET) + effective_limit
    raw_recall_limit = max(80, capped_window * 4)
    if max_recall_limit is not None:
        keyword_limit = min(max_recall_limit, raw_recall_limit)
        semantic_limit = min(max_recall_limit, raw_recall_limit)
    else:
        keyword_limit = raw_recall_limit
        semantic_limit = raw_recall_limit
    platform_hybrid_enabled = bool(settings.search_hybrid_enabled)
    family_runtime = FamilySearchRuntime(
        family_managed=True,
        embedding=None,
        embedding_usage_snapshot=None,
        rerank=None,
        rerank_price_version_id=None,
    )
    resolved_family: FamilyModelConfigurationResolver | None = None
    if platform_hybrid_enabled:
        family_runtime, resolved_family = _resolve_hybrid_search_runtime(
            db,
            family_id=family_id,
            resolver=family_resolver,
        )

    vector_backend_enabled = is_search_vector_backend_enabled(settings)
    semantic_enabled = (
        platform_hybrid_enabled
        and vector_backend_enabled
        and family_runtime.embedding is not None
    )
    rerank_enabled = platform_hybrid_enabled and family_runtime.rerank is not None
    search_request_id = (
        create_id("search-request") if semantic_enabled or rerank_enabled else None
    )
    degraded = bool(
        platform_hybrid_enabled
        and vector_backend_enabled
        and family_runtime.embedding_degradation_code is not None
    )
    degradation_code: str | None = (
        family_runtime.embedding_degradation_code if vector_backend_enabled else None
    )

    family_dependencies: tuple[ProviderTransport, object] | None = None

    def get_family_dependencies() -> tuple[ProviderTransport, object]:
        nonlocal family_dependencies
        if family_dependencies is not None:
            return family_dependencies
        if resolved_family is None:
            raise ModelUsageContractError("family_search_runtime_snapshot_invalid")
        family_dependencies = _family_search_client_dependencies(resolved_family)
        return family_dependencies

    exact_started_at = perf_counter()
    exact_name_hits = search_exact_name_documents(
        db,
        family_id=family_id,
        user_id=user_id,
        query=recall_query,
        scopes=scopes,
        limit=keyword_limit,
        allowed_entity_ids_by_scope=allowed_entity_ids_by_scope,
    )
    exact_duration_ms = (perf_counter() - exact_started_at) * 1000
    semantic_future: Future[list[VectorSearchHit]] | None = None
    if semantic_enabled:
        assert search_request_id is not None
        try:
            if (
                family_runtime.embedding is None
                or family_runtime.embedding_usage_snapshot is None
            ):
                raise ModelUsageContractError("family_search_runtime_snapshot_invalid")
            transport, resolve_credential = get_family_dependencies()
            embedding_client = embedding_client or build_embedding_client(
                family_runtime.embedding,
                transport=transport,
                resolve_dispatch_credential=resolve_credential,  # type: ignore[arg-type]
                session_factory=SessionLocal,
            )
            vector_store = vector_store or build_vector_store(
                settings,
                qdrant_collection=family_runtime.embedding.qdrant_collection,
            )
            semantic_future = _SEMANTIC_RECALL_EXECUTOR.submit(
                _semantic_recall,
                embedding_client=embedding_client,
                vector_store=vector_store,
                family_id=family_id,
                user_id=user_id,
                scopes=scopes,
                recall_query=recall_query,
                semantic_limit=semantic_limit,
                search_request_id=search_request_id,
                usage_snapshot=family_runtime.embedding_usage_snapshot,
            )
        except (
            EmbeddingUnavailableError,
            FamilyModelSettingsError,
            ModelUsageError,
            ValueError,
            VectorStoreUnavailableError,
        ) as exc:
            degraded = True
            if degradation_code is None:
                degradation_code = getattr(exc, "code", "search_embedding_unavailable")
            logger.warning(
                "Hybrid search semantic setup degraded family_id=%s code=%s",
                family_id,
                degradation_code,
                exc_info=True,
            )
    keyword_started_at = perf_counter()
    keyword_hits = search_keyword_documents(
        db,
        family_id=family_id,
        user_id=user_id,
        query=recall_query,
        scopes=scopes,
        limit=keyword_limit,
        allowed_entity_ids_by_scope=allowed_entity_ids_by_scope,
    )
    keyword_duration_ms = (perf_counter() - keyword_started_at) * 1000

    semantic_hits: list[VectorSearchHit] = []
    semantic_wait_duration_ms = 0.0
    semantic_used = False
    if semantic_future is not None:
        semantic_wait_started_at = perf_counter()
        try:
            semantic_hits = semantic_future.result()
            semantic_used = True
        except ModelUsageError as exc:
            degraded = True
            if degradation_code is None:
                degradation_code = exc.code
            logger.warning(
                "Hybrid search semantic recall degraded by model usage family_id=%s code=%s",
                family_id,
                exc.code,
            )
        except EmbeddingUnavailableError as exc:
            degraded = True
            if degradation_code is None:
                degradation_code = "search_embedding_unavailable"
            logger.warning(
                "Hybrid search semantic recall degraded family_id=%s code=%s detail=%s",
                family_id,
                exc.code,
                exc.safe_detail,
                exc_info=True,
            )
        except VectorStoreUnavailableError as exc:
            degraded = True
            if degradation_code is None:
                degradation_code = "search_vector_unavailable"
            logger.warning(
                "Hybrid search vector lookup degraded family_id=%s code=search_vector_unavailable error=%s",
                family_id,
                exc,
                exc_info=True,
            )
        finally:
            semantic_wait_duration_ms = (perf_counter() - semantic_wait_started_at) * 1000

    rerank_setup_degraded = False
    rerank_setup_degradation_code: str | None = None
    if platform_hybrid_enabled:
        if family_runtime.rerank is None:
            rerank_client = None
        elif rerank_client is None:
            try:
                transport, resolve_credential = get_family_dependencies()
                rerank_client = build_rerank_client(
                    family_runtime.rerank,
                    dependencies=RerankDependencies(
                        transport=transport,
                        resolve_dispatch_credential=resolve_credential,  # type: ignore[arg-type]
                        session_factory=SessionLocal,
                        price_version_id=family_runtime.rerank_price_version_id,
                    ),
                )
            except (
                FamilyModelSettingsError,
                ModelUsageError,
                ValueError,
            ) as exc:
                rerank_client = None
                rerank_setup_degraded = True
                rerank_setup_degradation_code = getattr(
                    exc,
                    "code",
                    "search_rerank_unavailable",
                )
                logger.warning(
                    "Hybrid search rerank setup degraded family_id=%s code=%s",
                    family_id,
                    rerank_setup_degradation_code,
                    exc_info=True,
                )
    else:
        rerank_client = None
    rerank_attribution = (
        _query_usage_attribution(
            family_id=family_id,
            user_id=user_id,
            logical_operation_id=search_request_id,
        )
        if search_request_id is not None
        else None
    )
    if allowed_entity_ids_by_scope is not None:
        semantic_hits = [
            hit
            for hit in semantic_hits
            if hit.entity_id in (allowed_entity_ids_by_scope.get(hit.entity_type) or ())
        ]
    merge_started_at = perf_counter()
    local_results, documents_by_key, diagnostics = _merge_and_rank_hits(
        db,
        family_id=family_id,
        user_id=user_id,
        profile=profile,
        exact_name_hits=exact_name_hits,
        keyword_hits=keyword_hits,
        semantic_hits=semantic_hits,
        semantic_min_score=SEARCH_SEMANTIC_MIN_SCORE,
    )
    merge_duration_ms = (perf_counter() - merge_started_at) * 1000
    rerank_started_at = perf_counter()
    merged, rerank_degraded, rerank_degradation_code, rerank_used = _sort_with_rerank(
        query=recall_query,
        results=local_results,
        documents_by_key=documents_by_key,
        rerank_client=rerank_client,
        rerank_min_score=SEARCH_RERANK_MIN_SCORE,
        literal_fallback_min_score=SEARCH_LITERAL_FALLBACK_MIN_SCORE,
        rerank_candidate_limit=SEARCH_RERANK_CANDIDATE_LIMIT,
        rerank_attribution=rerank_attribution,
        rerank_attempt_key=f"{search_request_id}:rerank" if search_request_id is not None else None,
    )
    rerank_duration_ms = (perf_counter() - rerank_started_at) * 1000
    degraded = degraded or rerank_setup_degraded or rerank_degraded
    if degradation_code is None:
        degradation_code = rerank_setup_degradation_code or rerank_degradation_code
    logger.info(
        "Hybrid search local ranking completed",
        extra={
            "search_diagnostics": diagnostics.as_log_fields(
                rerank_used=rerank_used,
                degradation_code=degradation_code,
            ),
            "search_timing": {
                "exact_recall_ms": round(exact_duration_ms, 3),
                "keyword_recall_ms": round(keyword_duration_ms, 3),
                "semantic_wait_ms": round(semantic_wait_duration_ms, 3),
                "merge_and_rank_ms": round(merge_duration_ms, 3),
                "rerank_ms": round(rerank_duration_ms, 3),
                "total_ms": round((perf_counter() - search_started_at) * 1000, 3),
            },
        },
    )
    paged = merged[normalized_offset : normalized_offset + effective_limit]
    return HybridSearchResponse(
        items=paged,
        total=len(merged),
        query=response_query,
        search_mode="hybrid" if semantic_used else "keyword",
        degraded=degraded,
        degradation_code=degradation_code,
    )


def _semantic_recall(
    *,
    embedding_client: EmbeddingClient,
    vector_store: VectorStore,
    family_id: str,
    user_id: str | None,
    scopes: list[str],
    recall_query: str,
    semantic_limit: int,
    search_request_id: str,
    usage_snapshot: EmbeddingUsageSnapshot | None = None,
) -> list[VectorSearchHit]:
    started_at = perf_counter()
    try:
        embedding_kwargs: dict[str, object] = {
            "attribution": _query_usage_attribution(
                family_id=family_id,
                user_id=user_id,
                logical_operation_id=search_request_id,
            ),
            "attempt_key": f"{search_request_id}:embedding:query",
        }
        if usage_snapshot is not None:
            embedding_kwargs["usage_snapshot"] = usage_snapshot
        try:
            sig = inspect.signature(embedding_client.embed_text)
            if "text_type" in sig.parameters or any(
                param.kind is inspect.Parameter.VAR_KEYWORD
                for param in sig.parameters.values()
            ):
                embedding_kwargs["text_type"] = "query"
        except (TypeError, ValueError):
            pass
        query_embedding = embedding_client.embed_text(recall_query, **embedding_kwargs)  # type: ignore[arg-type]
        return _search_vectors(
            vector_store=vector_store,
            family_id=family_id,
            user_id=user_id,
            scopes=scopes,
            vector=_require_single_vector(query_embedding),
            limit=semantic_limit,
        )
    finally:
        logger.info(
            "Hybrid search semantic recall completed",
            extra={
                "search_timing": {
                    "semantic_recall_ms": round((perf_counter() - started_at) * 1000, 3),
                }
            },
        )


def _query_usage_attribution(
    *,
    family_id: str,
    user_id: str | None,
    logical_operation_id: str,
) -> UsageAttribution:
    """Build only trusted search attribution from the route/tool context.

    Runtime request paths pass ``user_id`` and therefore create a user event.
    The system branch keeps direct service callers deterministic while callers
    are migrated; it never derives a user identity from request content.
    """

    if user_id:
        return UsageAttribution(
            family_id=family_id,
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id=user_id,
            operation_source=ModelUsageOperationSource.INTERACTIVE,
            logical_operation_id=logical_operation_id,
        )
    return UsageAttribution(
        family_id=family_id,
        attribution_kind=ModelUsageAttributionKind.SYSTEM,
        actor_user_id=None,
        operation_source=ModelUsageOperationSource.BACKGROUND_INDEX,
        logical_operation_id=logical_operation_id,
    )


def _require_single_vector(result: MeteredEmbeddingResult) -> list[float]:
    if len(result.vectors) != 1:
        raise EmbeddingUnavailableError("embedding response count mismatch")
    return result.vectors[0]


def _merge_and_rank_hits(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    profile: SearchQueryProfile,
    exact_name_hits: list[KeywordSearchHit],
    keyword_hits: list[KeywordSearchHit],
    semantic_hits: list[VectorSearchHit],
    semantic_min_score: float,
) -> tuple[list[HybridSearchResult], dict[tuple[str, str], SearchDocument], HybridSearchDiagnostics]:
    exact_by_key = {(hit.entity_type, hit.entity_id): hit for hit in exact_name_hits}
    keyword_by_key = {(hit.entity_type, hit.entity_id): hit for hit in keyword_hits}
    keyword_rank_by_key = {
        (hit.entity_type, hit.entity_id): rank for rank, hit in enumerate(keyword_hits, start=1)
    }
    exact_rank_by_key = {
        (hit.entity_type, hit.entity_id): rank for rank, hit in enumerate(exact_name_hits, start=1)
    }
    semantic_by_key: dict[tuple[str, str], VectorSearchHit] = {}
    for hit in semantic_hits:
        key = (hit.entity_type, hit.entity_id)
        existing = semantic_by_key.get(key)
        if existing is None or (
            _normalized_semantic_sort_score(hit.semantic_score), -hit.semantic_rank
        ) > (
            _normalized_semantic_sort_score(existing.semantic_score), -existing.semantic_rank
        ):
            semantic_by_key[key] = hit
    keys = set(exact_by_key) | set(keyword_by_key)
    keys.update(
        key for key, hit in semantic_by_key.items()
        if key in exact_by_key
        or key in keyword_by_key
        or _normalized_semantic_sort_score(hit.semantic_score) >= semantic_min_score
    )
    documents_by_key = _load_candidate_documents(db, family_id=family_id, keys=sorted(keys))
    keys = {key for key in keys if key in documents_by_key or key in exact_by_key}
    existing_keys = _load_existing_business_keys(
        db, family_id=family_id, user_id=user_id, keys=sorted(keys),
    )
    keys &= existing_keys
    business_signals = _load_business_signals(
        db, family_id=family_id, user_id=user_id, keys=sorted(keys),
    )

    def combined_keyword_hit(key: tuple[str, str]) -> KeywordSearchHit | None:
        hits = [hit for hit in (keyword_by_key.get(key), exact_by_key.get(key)) if hit is not None]
        if not hits:
            return None
        field_order = ("title_text", "keyword_text", "detail_text")
        mode_order = (
            KeywordMatchMode.MYSQL_FULLTEXT,
            KeywordMatchMode.SUBSTRING,
            KeywordMatchMode.SAFE_COMPACT,
        )
        return KeywordSearchHit(
            entity_type=key[0],
            entity_id=key[1],
            keyword_score=max(hit.keyword_score for hit in hits),
            matched_fields=tuple(field for field in field_order if any(field in hit.matched_fields for hit in hits)),
            match_modes=tuple(mode for mode in mode_order if any(mode in hit.match_modes for hit in hits)),
        )

    candidates: list[SearchRankingCandidate] = []
    for key in sorted(keys):
        document = documents_by_key.get(key)
        keyword_hit = combined_keyword_hit(key)
        semantic_hit = semantic_by_key.get(key)
        reasons = business_score_candidates(
            entity_type=key[0],
            profile=profile,
            metadata=(document.metadata_json if document is not None else {}) or {},
            signals=business_signals.get(key),
        )
        candidates.append(build_ranking_candidate(
            profile=profile,
            entity_type=key[0],
            entity_id=key[1],
            document=document,
            exact_name_match=key in exact_by_key,
            keyword_hit=keyword_hit,
            keyword_rank=keyword_rank_by_key.get(key, exact_rank_by_key.get(key)),
            semantic_score=semantic_hit.semantic_score if semantic_hit is not None else 0.0,
            semantic_rank=semantic_hit.semantic_rank if semantic_hit is not None else None,
            business_reasons=reasons,
        ))
    ranking_started_at = perf_counter()
    ranked = rank_local_candidates(
        profile,
        candidates,
        semantic_min_score=semantic_min_score,
    )
    ranking_duration_ms = (perf_counter() - ranking_started_at) * 1000
    level_counts = Counter(score.confidence_level for _candidate, score in ranked)
    results = [
        HybridSearchResult(
            entity_type=candidate.entity_type,
            entity_id=candidate.entity_id,
            score=score.final_score,
            keyword_score=candidate.keyword_score,
            semantic_score=candidate.semantic_score,
            business_score=candidate.signed_business_score,
            exact_name_match=candidate.literal_match.value == "exact_name",
            local_score=score.final_score,
            literal_score=candidate.literal_confidence,
            literal_reason=candidate.positive_reasons[0] if candidate.literal_confidence > 0 and candidate.positive_reasons else "",
            match_reason=list(candidate.positive_reasons),
        )
        for candidate, score in ranked
    ]
    diagnostics = HybridSearchDiagnostics(
        query_profile=profile.kind.value,
        keyword_candidate_count=len(keyword_hits),
        semantic_candidate_count=len(semantic_hits),
        dual_source_count=sum(candidate.dual_source_match for candidate in candidates),
        level_0_count=level_counts[SearchConfidenceLevel.EXACT],
        level_1_count=level_counts[SearchConfidenceLevel.TITLE],
        level_2_count=level_counts[SearchConfidenceLevel.STRONG],
        level_3_count=level_counts[SearchConfidenceLevel.RELEVANT],
        level_4_count=level_counts[SearchConfidenceLevel.WEAK],
        local_ranking_duration_ms=ranking_duration_ms,
    )
    return results, documents_by_key, diagnostics


def _normalized_semantic_sort_score(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    score = float(value)
    return score if math.isfinite(score) else 0.0


def _with_global_semantic_ranks(hits: list[VectorSearchHit], *, limit: int) -> list[VectorSearchHit]:
    ordered = sorted(
        hits,
        key=lambda item: (
            -_normalized_semantic_sort_score(item.semantic_score),
            item.semantic_rank,
            item.entity_type,
            item.entity_id,
        ),
    )[:limit]
    return [
        VectorSearchHit(hit.entity_type, hit.entity_id, hit.semantic_score, rank)
        for rank, hit in enumerate(ordered, start=1)
    ]


def _search_vectors(
    *,
    vector_store: VectorStore,
    family_id: str,
    user_id: str | None,
    scopes: list[str],
    vector: list[float],
    limit: int,
) -> list[VectorSearchHit]:
    return _with_global_semantic_ranks(
        vector_store.search(family_id=family_id, scopes=scopes, vector=vector, limit=limit),
        limit=limit,
    )


def _load_candidate_documents(
    db: Session,
    *,
    family_id: str,
    keys: list[tuple[str, str]],
) -> dict[tuple[str, str], SearchDocument]:
    if not keys:
        return {}
    conditions = [
        (SearchDocument.entity_type == entity_type) & (SearchDocument.entity_id == entity_id)
        for entity_type, entity_id in keys
    ]
    documents = db.scalars(
        select(SearchDocument).where(
            SearchDocument.family_id == family_id,
            or_(*conditions),
        )
    )
    return {
        (document.entity_type, document.entity_id): document
        for document in documents
    }


def _sort_with_rerank(
    *,
    query: str,
    results: list[HybridSearchResult],
    documents_by_key: dict[tuple[str, str], SearchDocument],
    rerank_client: RerankClient | None,
    rerank_min_score: float,
    literal_fallback_min_score: float,
    rerank_candidate_limit: int,
    rerank_attribution: UsageAttribution | None,
    rerank_attempt_key: str | None,
) -> tuple[list[HybridSearchResult], bool, str | None, bool]:
    local_sorted = list(results)
    local_position_by_key = {
        (item.entity_type, item.entity_id): position
        for position, item in enumerate(local_sorted)
    }
    if rerank_client is None or not rerank_client.enabled or not local_sorted:
        return _local_rerank_fallback(local_sorted), False, None, False

    configured_limit = getattr(rerank_client, "candidate_limit", rerank_candidate_limit)
    if isinstance(configured_limit, int) and not isinstance(configured_limit, bool) and configured_limit > 0:
        rerank_candidate_limit = min(configured_limit, 200)

    rerank_doc_keys: list[tuple[str, str]] = []
    rerank_documents: list[str] = []
    rerank_candidate_count = 0
    for result in local_sorted:
        if result.exact_name_match:
            continue
        key = (result.entity_type, result.entity_id)
        document = documents_by_key.get(key)
        if document is None:
            continue
        rerank_doc_keys.extend([key, key])
        rerank_documents.extend(_rerank_document_texts(document))
        rerank_candidate_count += 1
        if rerank_candidate_count >= rerank_candidate_limit:
            break
    if rerank_candidate_count <= 0:
        return local_sorted, False, None, False

    try:
        rerank_results = rerank_client.rerank(
            query=query,
            documents=rerank_documents,
            top_n=len(rerank_documents),
            attribution=rerank_attribution,
            attempt_key=rerank_attempt_key,
        )
    except ModelUsageError as exc:
        logger.warning("Hybrid search rerank degraded by model usage code=%s", exc.code)
        return _local_rerank_fallback(local_sorted), True, exc.code, True
    except RerankUnavailableError as exc:
        logger.warning(
            "Hybrid search rerank degraded code=%s error=%s",
            exc.code,
            exc,
            exc_info=True,
        )
        return _local_rerank_fallback(local_sorted), True, exc.code, True

    rerank_scores: dict[tuple[str, str], float] = {}
    for item in rerank_results:
        if item.index >= len(rerank_doc_keys):
            continue
        key = rerank_doc_keys[item.index]
        rerank_scores[key] = max(rerank_scores.get(key, 0.0), item.relevance_score)

    def result_bucket(item: HybridSearchResult) -> int | None:
        key = (item.entity_type, item.entity_id)
        if item.exact_name_match:
            item.score = item.local_score
            return 0
        rerank_score = rerank_scores.get(key, 0.0)
        if rerank_score >= rerank_min_score:
            item.score = round(2.0 + rerank_score, 6)
            return 1
        if item.literal_score >= literal_fallback_min_score:
            item.score = round(1.0 + item.literal_score, 6)
            if item.literal_reason and item.literal_reason not in item.match_reason:
                item.match_reason = [item.literal_reason, *item.match_reason][:3]
            return 2
        return None

    bucket_by_key: dict[tuple[str, str], int] = {}
    filtered_results: list[HybridSearchResult] = []
    for item in results:
        bucket = result_bucket(item)
        if bucket is None:
            continue
        bucket_by_key[(item.entity_type, item.entity_id)] = bucket
        filtered_results.append(item)

    def sort_key(item: HybridSearchResult) -> tuple[int, float, float, int]:
        key = (item.entity_type, item.entity_id)
        bucket = bucket_by_key[key]
        return (bucket, -item.score, -item.local_score, local_position_by_key[key])

    return sorted(filtered_results, key=sort_key), False, None, True


def _local_rerank_fallback(results: list[HybridSearchResult]) -> list[HybridSearchResult]:
    """Return the unfiltered local ranking after a remote rerank is skipped.

    Rerank normally replaces ``score`` with a provider bucket score.  A
    blocked or unavailable provider must not leave stale/zero scores behind or
    drop local candidates; the local score remains the response score.
    """

    for item in results:
        item.score = item.local_score
    return results


def _rerank_document_texts(document: SearchDocument) -> list[str]:
    entity_label = {"ingredient": "食材", "food": "食物", "recipe": "菜谱", "meal_plan": "餐食计划"}.get(document.entity_type, document.entity_type)
    name_text = _build_limited_rerank_document(
        [
            ("类型", entity_label),
            ("名称", document.title_text),
        ]
    )
    parts = [
        ("类型", entity_label),
        ("名称", document.title_text),
        ("关键词", document.keyword_text),
        ("详情", document.detail_text),
        ("语义描述", document.semantic_text),
    ]
    full_text = _build_limited_rerank_document(parts)
    return [name_text, full_text]


def _build_limited_rerank_document(fields: list[tuple[str, str]]) -> str:
    lines: list[str] = []
    for label, raw_value in fields:
        value = str(raw_value or "").strip()
        if not value:
            continue
        prefix = f"{label}："
        separator_length = 1 if lines else 0
        remaining = MAX_RERANK_DOCUMENT_CHARS - len("\n".join(lines)) - separator_length
        if remaining <= len(prefix) + 1:
            break
        available_value_chars = remaining - len(prefix)
        if len(value) > available_value_chars:
            value = _truncate_rerank_field(value, available_value_chars)
        lines.append(f"{prefix}{value}")
    return "\n".join(lines)


def _truncate_rerank_field(value: str, max_chars: int) -> str:
    if max_chars <= 1:
        return "…"[:max_chars]
    if len(value) <= max_chars:
        return value
    boundary_limit = max_chars - 1
    boundary = max(
        value.rfind(separator, 0, boundary_limit)
        for separator in ("\n", "；", "。", "，", "、", " ")
    )
    if boundary >= max(12, boundary_limit // 2):
        return value[:boundary].rstrip() + "…"
    return value[:boundary_limit].rstrip() + "…"


def _load_existing_business_keys(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    keys: list[tuple[str, str]],
) -> set[tuple[str, str]]:
    if not keys:
        return set()
    ingredient_ids = [entity_id for entity_type, entity_id in keys if entity_type == "ingredient"]
    food_ids = [entity_id for entity_type, entity_id in keys if entity_type == "food"]
    recipe_ids = [entity_id for entity_type, entity_id in keys if entity_type == "recipe"]
    meal_plan_ids = [entity_id for entity_type, entity_id in keys if entity_type == "meal_plan"]
    existing: set[tuple[str, str]] = set()
    if ingredient_ids:
        existing.update(
            ("ingredient", entity_id)
            for entity_id in db.scalars(
                select(Ingredient.id).where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(ingredient_ids),
                    Ingredient.archived_at.is_(None),
                )
            )
        )
    if food_ids:
        existing.update(
            ("food", entity_id)
            for entity_id in db.scalars(
                select(Food.id).where(
                    Food.family_id == family_id,
                    Food.id.in_(food_ids),
                    Food.archived_at.is_(None),
                )
            )
        )
    if recipe_ids:
        existing.update(
            ("recipe", entity_id)
            for entity_id in db.scalars(
                select(Recipe.id).where(
                    Recipe.family_id == family_id,
                    Recipe.id.in_(recipe_ids),
                    Recipe.archived_at.is_(None),
                )
            )
        )
    if meal_plan_ids:
        existing.update(
            ("meal_plan", entity_id)
            for entity_id in db.scalars(
                select(FoodPlanItem.id).where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(meal_plan_ids),
                )
            )
        )
    return existing


def _load_business_signals(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    keys: list[tuple[str, str]],
) -> dict[tuple[str, str], SearchBusinessSignals]:
    recipe_ids = [entity_id for entity_type, entity_id in keys if entity_type == "recipe"]
    food_ids = [entity_id for entity_type, entity_id in keys if entity_type == "food"]
    ingredient_ids = [entity_id for entity_type, entity_id in keys if entity_type == "ingredient"]
    meal_plan_ids = [entity_id for entity_type, entity_id in keys if entity_type == "meal_plan"]
    if not recipe_ids and not food_ids and not ingredient_ids and not meal_plan_ids:
        return {}
    today = today_for_family(family_id)
    signals: dict[tuple[str, str], SearchBusinessSignals] = {}
    if ingredient_ids:
        signals.update(_load_ingredient_business_signals(db, family_id=family_id, ingredient_ids=ingredient_ids, today=today))
    if food_ids:
        signals.update(_load_food_business_signals(db, family_id=family_id, food_ids=food_ids, today=today))
    if meal_plan_ids:
        signals.update(_load_meal_plan_business_signals(db, family_id=family_id, user_id=user_id, meal_plan_ids=meal_plan_ids, today=today))
    if not recipe_ids:
        return signals
    recipes = list(
        db.scalars(
            select(Recipe)
            .where(Recipe.family_id == family_id, Recipe.id.in_(recipe_ids))
            .options(selectinload(Recipe.ingredient_items))
        )
    )
    if not recipes:
        return signals
    ingredients_by_id, inventory_by_ingredient, presence_states = _load_recipe_inventory_context(
        db,
        family_id=family_id,
        recipes=recipes,
        today=today,
    )
    availability_by_id: dict[str, dict] = {}
    for recipe in recipes:
        try:
            availability_by_id[recipe.id] = recipe_availability_summary(
                db,
                family_id=family_id,
                recipe=recipe,
                today=today,
                inventory_by_ingredient=inventory_by_ingredient,
                ingredients_by_id=ingredients_by_id,
                presence_states_by_ingredient=presence_states,
            )
        except UnitConversionError:
            continue
    meal_log_last_used = dict(
        db.execute(
            select(Food.recipe_id, func.max(MealLog.date))
            .join(MealLogFood, MealLogFood.food_id == Food.id)
            .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
            .where(
                Food.family_id == family_id,
                MealLog.family_id == family_id,
                Food.recipe_id.in_(recipe_ids),
            )
            .group_by(Food.recipe_id)
        ).tuples().all()
    )
    cook_log_last_used = dict(
        db.execute(
            select(RecipeCookLog.recipe_id, func.max(RecipeCookLog.cook_date))
            .where(
                RecipeCookLog.family_id == family_id,
                RecipeCookLog.recipe_id.in_(recipe_ids),
                RecipeCookLog.status != "reverted",
            )
            .group_by(RecipeCookLog.recipe_id)
        ).tuples().all()
    )
    for recipe in recipes:
        availability = availability_by_id.get(recipe.id)
        usage_dates = [
            value
            for value in (meal_log_last_used.get(recipe.id), cook_log_last_used.get(recipe.id))
            if value is not None
        ]
        last_used = max(usage_dates) if usage_dates else None
        signals[("recipe", recipe.id)] = SearchBusinessSignals(
            availability=str(availability.get("availability")) if availability else None,
            availability_score=float(availability.get("availability_score", 0)) if availability else None,
            days_since_used=(today - last_used).days if last_used is not None else None,
            never_used=last_used is None,
        )
    return signals


def _load_ingredient_business_signals(
    db: Session,
    *,
    family_id: str,
    ingredient_ids: list[str],
    today,
) -> dict[tuple[str, str], SearchBusinessSignals]:
    ingredients = list(db.scalars(select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.id.in_(ingredient_ids))))
    if not ingredients:
        return {}
    ingredients_by_id = {ingredient.id: ingredient for ingredient in ingredients}
    inventory_by_ingredient = load_available_inventory_by_ingredient(
        db,
        family_id=family_id,
        ingredient_ids=[ingredient.id for ingredient in ingredients],
        today=today,
        ingredients_by_id=ingredients_by_id,
    )
    presence_states = load_presence_states_for_ingredients(
        db,
        family_id=family_id,
        ingredient_ids=[ingredient.id for ingredient in ingredients if not tracks_quantity(ingredient)],
    )
    signals: dict[tuple[str, str], SearchBusinessSignals] = {}
    for ingredient in ingredients:
        if tracks_quantity(ingredient):
            available_items = inventory_by_ingredient.get(ingredient.id, [])
            signals[("ingredient", ingredient.id)] = SearchBusinessSignals(
                inventory_available=bool(available_items),
                days_until_expiry=_nearest_expiry_days(available_items, today=today),
                low_stock=_has_low_stock_item(ingredient, available_items),
            )
            continue
        state = presence_states.get(ingredient.id)
        usable = state is not None and state_is_usable(state, business_date=today)
        days_until_expiry = None
        if state is not None and state.expiry_date is not None:
            days_until_expiry = (state.expiry_date - today).days
        signals[("ingredient", ingredient.id)] = SearchBusinessSignals(
            inventory_available=usable,
            days_until_expiry=days_until_expiry,
            low_stock=(
                state is not None
                and state.availability_level is InventoryAvailabilityLevel.LOW
            ),
        )
    return signals


def _load_food_business_signals(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
    today,
) -> dict[tuple[str, str], SearchBusinessSignals]:
    foods = list(
        db.scalars(
            select(Food)
            .where(Food.family_id == family_id, Food.id.in_(food_ids))
            .options(selectinload(Food.recipe).selectinload(Recipe.ingredient_items))
        )
    )
    if not foods:
        return {}
    last_used_by_food_id = dict(
        db.execute(
            select(MealLogFood.food_id, func.max(MealLog.date))
            .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
            .where(
                MealLog.family_id == family_id,
                MealLogFood.food_id.in_(food_ids),
            )
            .group_by(MealLogFood.food_id)
        ).tuples().all()
    )
    logged_today = {
        str(meal_type.value if hasattr(meal_type, "value") else meal_type)
        for meal_type in db.scalars(
            select(MealLog.meal_type)
            .where(MealLog.family_id == family_id, MealLog.date == today)
            .distinct()
        )
    }
    target_meal_type = _target_meal_type_from_logged_types(logged_today)
    recipe_availability_by_id: dict[str, dict] = {}
    recipes = [food.recipe for food in foods if food.recipe is not None]
    if recipes:
        ingredients_by_id, inventory_by_ingredient, presence_states = _load_recipe_inventory_context(
            db,
            family_id=family_id,
            recipes=recipes,
            today=today,
        )
        for recipe in recipes:
            try:
                recipe_availability_by_id[recipe.id] = recipe_availability_summary(
                    db,
                    family_id=family_id,
                    recipe=recipe,
                    today=today,
                    inventory_by_ingredient=inventory_by_ingredient,
                    ingredients_by_id=ingredients_by_id,
                    presence_states_by_ingredient=presence_states,
                )
            except UnitConversionError:
                continue
    from app.services.food_inventory import load_food_stock_summaries

    stock_summaries = load_food_stock_summaries(
        db,
        family_id=family_id,
        foods=foods,
        today=today,
    )
    signals = {}
    for food in foods:
        last_used = last_used_by_food_id.get(food.id)
        days_since_used = (today - last_used).days if last_used is not None else None
        availability = recipe_availability_by_id.get(food.recipe.id, {}).get("availability") if food.recipe is not None else None
        stock_summary = stock_summaries.get(food.id)
        effective_expiry = (
            stock_summary.earliest_expiry_date
            if stock_summary is not None and stock_summary.has_batches
            else None
        )
        signals[("food", food.id)] = SearchBusinessSignals(
            availability=str(availability) if availability else None,
            days_since_used=days_since_used,
            never_used=days_since_used is None,
            target_meal_type=target_meal_type,
            inventory_available=_food_inventory_available(food, stock_summary=stock_summary),
            days_until_expiry=(effective_expiry - today).days if effective_expiry is not None else None,
        )
    return signals


def _load_recipe_inventory_context(
    db: Session,
    *,
    family_id: str,
    recipes: list[Recipe],
    today,
) -> tuple[
    dict[str, Ingredient],
    dict[str, list[InventoryItem]],
    dict[str, IngredientInventoryState],
]:
    ingredient_ids = list(
        dict.fromkeys(
            item.ingredient_id
            for recipe in recipes
            for item in recipe.ingredient_items
            if item.ingredient_id
        )
    )
    ingredients_by_id = {
        ingredient.id: ingredient
        for ingredient in db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == family_id,
                Ingredient.id.in_(ingredient_ids),
            )
        )
    } if ingredient_ids else {}
    inventory_by_ingredient = load_available_inventory_by_ingredient(
        db,
        family_id=family_id,
        ingredient_ids=ingredient_ids,
        today=today,
        ingredients_by_id=ingredients_by_id,
    )
    presence_states = load_presence_states_for_ingredients(
        db,
        family_id=family_id,
        ingredient_ids=[
            ingredient_id
            for ingredient_id, ingredient in ingredients_by_id.items()
            if not tracks_quantity(ingredient)
        ],
    )
    return ingredients_by_id, inventory_by_ingredient, presence_states


def _load_meal_plan_business_signals(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    meal_plan_ids: list[str],
    today,
) -> dict[tuple[str, str], SearchBusinessSignals]:
    items = list(
        db.scalars(
            select(FoodPlanItem).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id.in_(meal_plan_ids),
            )
        )
    )
    signals: dict[tuple[str, str], SearchBusinessSignals] = {}
    for item in items:
        meal_type = item.meal_type.value if hasattr(item.meal_type, "value") else str(item.meal_type)
        signals[("meal_plan", item.id)] = SearchBusinessSignals(
            plan_date_delta=(item.plan_date - today).days if item.plan_date is not None else None,
            meal_type=meal_type,
            plan_status=str(item.status or ""),
        )
    return signals


def _nearest_expiry_days(items: list[InventoryItem], *, today) -> int | None:
    expiry_days = [(item.expiry_date - today).days for item in items if item.expiry_date is not None]
    return min(expiry_days) if expiry_days else None


def _has_low_stock_item(ingredient: Ingredient, items: list[InventoryItem]) -> bool:
    if not tracks_quantity(ingredient):
        return False
    for item in items:
        threshold = item.low_stock_threshold
        if threshold is not None and threshold > 0 and remaining_quantity(item) <= threshold:
            return True
    return False


def _food_inventory_available(food: Food, *, stock_summary=None) -> bool | None:
    food_type = food.type.value if hasattr(food.type, "value") else str(food.type)
    if food_type not in {FoodType.READY_MADE.value, FoodType.INSTANT.value, FoodType.PACKAGED.value}:
        return None
    if stock_summary is not None and stock_summary.has_batches:
        return stock_summary.usable_quantity > 0
    return None


def _target_meal_type_from_logged_types(logged_today: set[str]) -> str:
    for meal_type in ("breakfast", "lunch", "dinner", "snack"):
        if meal_type not in logged_today:
            return meal_type
    return "snack"
