from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import and_, case, select
from sqlalchemy.orm import Session, defer

from app.ai.observability.otel import OTEL_GENAI_SCHEMA_URL, serialize_otel_genai_trace
from app.ai.observability.serializers import serialize_ai_run_llm_exchange, serialize_ai_run_trace_span
from app.ai.skills import build_workspace_skill_registry
from app.ai.tools import build_workspace_tool_registry
from app.ai.workflows.orchestrator.profiles import (
    ORCHESTRATOR_PROFILE_REGISTRY,
    OrchestratorProfile,
    profile_with_skill_route_hints,
)
from app.api.ai_common import (
    ai_facade_attr,
    apply_client_aware_headers,
    rehydrate_ai_media,
)
from app.api.ai_contracts import get_ai_draft_contract_capabilities
from app.core.config import get_settings
from app.core.deps import get_current_auth, require_owner
from app.db.session import get_db
from app.models.domain import AIRunEvent, AIRunLLMExchange, AIRunTraceSpan
from app.schemas.ai import (
    AIQualityMetricsResponse,
    AIRegistryResponse,
    AIRunEventDTO,
    AIRunLLMExchangeDTO,
    AIRunLLMExchangeResponse,
    AIRunTraceOtelResponse,
    AIRunTraceResponse,
    AIRunTraceTreeResponse,
    AIStatusResponse,
)
from app.services.ai_client_projection import project_ai_run_event
from app.services.ai_contracts.access import require_ai_run_access
from app.services.ai_contracts.draft_contracts import (
    DraftContractCapabilities,
    recipe_cook_contracts_probe,
)
from app.services.ai_quality import build_ai_quality_metrics
from app.services.family_model_settings.status import project_member_safe_ai_status
from app.services.serializers import serialize_ai_run_event

router = APIRouter()


def _serialize_orchestrator_profile(profile: OrchestratorProfile, *, default_key: str) -> dict:
    return {
        "key": profile.key,
        "initial_skill_keys": list(profile.initial_skill_keys),
        "response_style": profile.response_style,
        "allowed_surface": profile.allowed_surface,
        "matcher": {
            "quickTasks": list(profile.matcher.quick_tasks),
            "subjectSources": list(profile.matcher.subject_sources),
            "surfaces": list(profile.matcher.surfaces),
            "routeHints": list(profile.matcher.route_hints),
        },
        "capability_policy": profile.capability_policy.to_state(),
        "budget_config": profile.budget_config.to_state(),
        "route_hints": [hint.to_state() for hint in profile.route_hints],
        "system_prompt_addon_present": bool(profile.system_prompt_addon.strip()),
        "default": profile.key == default_key,
    }


def _require_run_view(db: Session, *, family_id: str, user_id: str, run_id: str):
    require_run = ai_facade_attr("require_ai_run_access", require_ai_run_access)
    try:
        return require_run(
            db,
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


def _load_run_trace_spans(db: Session, *, family_id: str, run_id: str) -> list[AIRunTraceSpan]:
    # MySQL DATETIME stores second-level timestamps; keep the run initializer
    # ahead of same-second orchestrator spans instead of ordering by random ID.
    initialize_first = case(
        (and_(AIRunTraceSpan.span_type == "run", AIRunTraceSpan.name == "initialize"), 0),
        else_=1,
    )
    return list(
        db.scalars(
            select(AIRunTraceSpan)
            .where(AIRunTraceSpan.run_id == run_id, AIRunTraceSpan.family_id == family_id)
            .order_by(
                AIRunTraceSpan.started_at.asc(),
                initialize_first.asc(),
                AIRunTraceSpan.id.asc(),
            )
        )
    )


@router.get("/api/ai/status", response_model=AIStatusResponse)
def get_ai_status(
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    return {
        **project_member_safe_ai_status(db, family_id=membership.family_id),
        "recipe_cook_contracts": recipe_cook_contracts_probe(),
    }


@router.get("/api/ai/registry", response_model=AIRegistryResponse)
def get_ai_registry(auth: tuple = Depends(get_current_auth)) -> dict:
    # Auth dependency scopes this read-only diagnostics view to signed-in family members.
    _, _membership = auth
    skill_registry = build_workspace_skill_registry()
    tool_registry = build_workspace_tool_registry()
    return {
        "skills": [
            {
                "key": manifest.key,
                "name": manifest.name,
                "description": manifest.description,
                "runner": manifest.runner,
                "examples": manifest.examples,
                "context_policy": manifest.context_policy,
                "tools": manifest.tools,
                "output_types": manifest.output_types,
                "draft_types": manifest.draft_types,
                "draft_contract": manifest.draft_contract,
                "route_hints": manifest.route_hints,
                "tool_budget": manifest.tool_budget,
                "completion_policy": manifest.completion_policy.to_record(),
                "approval_policy": manifest.approval_policy,
                "intent": manifest.intent,
                "agent_key": manifest.agent_key,
            }
            for manifest in skill_registry.list_manifests()
        ],
        "tools": [
            {
                "name": tool.name,
                "display_name": tool.display_name,
                "description": tool.description,
                "permission": tool.permission,
                "side_effect": tool.side_effect,
                "requires_confirmation": tool.requires_confirmation,
                "requires_followup": tool.requires_followup,
                "terminal_output": tool.terminal_output,
                "followup_hint": tool.followup_hint,
                "output_types": tool.output_types,
                "draft_types": tool.draft_types,
                "input_schema": tool.input_schema,
                "output_schema": tool.output_schema,
            }
            for tool in tool_registry.list()
        ],
        "profiles": [
            _serialize_orchestrator_profile(
                profile_with_skill_route_hints(profile, skill_registry),
                default_key=ORCHESTRATOR_PROFILE_REGISTRY.default_profile.key,
            )
            for profile in ORCHESTRATOR_PROFILE_REGISTRY.profiles
        ],
        "recipe_cook_contracts": recipe_cook_contracts_probe(),
    }


@router.get("/api/ai/quality-metrics", response_model=AIQualityMetricsResponse)
def get_ai_quality_metrics(
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    days: int | None = Query(default=None, ge=1, le=365),
) -> dict:
    user, membership = auth
    return build_ai_quality_metrics(db, family_id=membership.family_id, user_id=user.id, limit=limit, days=days)


@router.get("/api/ai/runs/{run_id}/events", response_model=list[AIRunEventDTO])
def list_ai_run_events(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> list[dict]:
    user, membership = auth
    _require_run_view(db, family_id=membership.family_id, user_id=user.id, run_id=run_id)
    events = list(
        db.scalars(
            select(AIRunEvent)
            .where(AIRunEvent.run_id == run_id, AIRunEvent.family_id == membership.family_id)
            .order_by(AIRunEvent.created_at.asc())
        )
    )
    apply_client_aware_headers(response)
    return rehydrate_ai_media(
        db,
        family_id=membership.family_id,
        payload=[project_ai_run_event(serialize_ai_run_event(item), capabilities) for item in events],
    )


@router.get("/api/ai/runs/{run_id}/trace", response_model=AIRunTraceResponse)
def get_ai_run_trace(
    run_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    run = _require_run_view(db, family_id=membership.family_id, user_id=user.id, run_id=run_id)
    spans = _load_run_trace_spans(db, family_id=membership.family_id, run_id=run_id)
    trace_id = spans[0].trace_id if spans else ""
    return {
        "runId": run.id,
        "traceId": trace_id,
        "status": run.status,
        "spans": [serialize_ai_run_trace_span(item) for item in spans],
    }


@router.get("/api/ai/runs/{run_id}/trace/tree", response_model=AIRunTraceTreeResponse)
def get_ai_run_trace_tree(
    run_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    run = _require_run_view(db, family_id=membership.family_id, user_id=user.id, run_id=run_id)
    spans = _load_run_trace_spans(db, family_id=membership.family_id, run_id=run_id)
    serialized_by_span_id = {item.span_id: {**serialize_ai_run_trace_span(item), "children": []} for item in spans}
    roots: list[dict] = []
    for item in spans:
        node = serialized_by_span_id[item.span_id]
        if item.parent_span_id and item.parent_span_id in serialized_by_span_id:
            serialized_by_span_id[item.parent_span_id]["children"].append(node)
        else:
            roots.append(node)
    trace_id = spans[0].trace_id if spans else ""
    return {"runId": run.id, "traceId": trace_id, "status": run.status, "tree": roots}


@router.get("/api/ai/runs/{run_id}/trace/otel", response_model=AIRunTraceOtelResponse)
def get_ai_run_trace_otel(
    run_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    run = _require_run_view(db, family_id=membership.family_id, user_id=user.id, run_id=run_id)
    spans = _load_run_trace_spans(db, family_id=membership.family_id, run_id=run_id)
    exchanges = list(
        db.scalars(
            select(AIRunLLMExchange)
            .where(AIRunLLMExchange.run_id == run_id, AIRunLLMExchange.family_id == membership.family_id)
            .order_by(AIRunLLMExchange.started_at.asc(), AIRunLLMExchange.id.asc())
        )
    )
    settings = get_settings()
    service_name = str(getattr(settings, "ai_otel_service_name", "culina-ai") or "culina-ai").strip()
    capture_content = bool(getattr(settings, "ai_otel_capture_content", False))
    trace_id = spans[0].trace_id if spans else (exchanges[0].trace_id if exchanges else "")
    return {
        "runId": run.id,
        "traceId": trace_id,
        "status": run.status,
        "schemaUrl": OTEL_GENAI_SCHEMA_URL,
        "serviceName": service_name,
        "spans": serialize_otel_genai_trace(
            spans,
            exchanges=exchanges,
            service_name=service_name,
            capture_content=capture_content,
        ),
    }


@router.get("/api/ai/runs/{run_id}/llm-exchanges", response_model=AIRunLLMExchangeResponse)
def list_ai_run_llm_exchanges(
    run_id: str,
    include_payload: bool = Query(True, alias="includePayload"),
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    run = _require_run_view(db, family_id=membership.family_id, user_id=user.id, run_id=run_id)
    exchange_ids = list(
        db.scalars(
            select(AIRunLLMExchange.id)
            .where(AIRunLLMExchange.run_id == run_id, AIRunLLMExchange.family_id == membership.family_id)
            .order_by(AIRunLLMExchange.started_at.asc(), AIRunLLMExchange.id.asc())
        )
    )
    exchanges_by_id = {}
    if exchange_ids:
        stmt = select(AIRunLLMExchange).where(AIRunLLMExchange.id.in_(exchange_ids))
        if not include_payload:
            # Skip large prompt/response/stream columns when payload is omitted;
            # keep `request_tools` and `response_tool_calls` loaded because
            # `serialize_ai_run_llm_exchange` computes tool counts/names from them.
            stmt = stmt.options(
                defer(AIRunLLMExchange.request_messages),
                defer(AIRunLLMExchange.request_options),
                defer(AIRunLLMExchange.response_message),
                defer(AIRunLLMExchange.response_text),
                defer(AIRunLLMExchange.stream_chunks),
            )
        exchanges_by_id = {item.id: item for item in db.scalars(stmt)}
    exchanges = [exchanges_by_id[item_id] for item_id in exchange_ids if item_id in exchanges_by_id]
    trace_id = exchanges[0].trace_id if exchanges else ""
    return {
        "runId": run.id,
        "traceId": trace_id,
        "exchanges": [serialize_ai_run_llm_exchange(item, include_payload=include_payload) for item in exchanges],
    }


@router.get("/api/ai/runs/{run_id}/llm-exchanges/{exchange_id}", response_model=AIRunLLMExchangeDTO)
def get_ai_run_llm_exchange(
    run_id: str,
    exchange_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    _require_run_view(db, family_id=membership.family_id, user_id=user.id, run_id=run_id)
    exchange = db.scalar(
        select(AIRunLLMExchange).where(
            AIRunLLMExchange.id == exchange_id,
            AIRunLLMExchange.run_id == run_id,
            AIRunLLMExchange.family_id == membership.family_id,
        )
    )
    if exchange is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI LLM exchange not found")
    return serialize_ai_run_llm_exchange(exchange)
