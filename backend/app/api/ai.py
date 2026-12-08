from __future__ import annotations

import asyncio
import logging
from time import monotonic

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
import json
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.deps import bearer_scheme, get_current_auth, require_owner
from app.core.security import AccessTokenInvalid, decode_access_token
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIConversationEvent,
    AIMessage,
    AIRunExecutionLease,
    AIRunLLMExchange,
    AIRunEvent,
    AIRunTraceSpan,
    User,
)
from app.repos.auth import get_active_membership, get_user_by_id
from app.services.ai_event_broker import get_conversation_event_broker
from app.services.auth_sessions import get_active_auth_session
from app.schemas.ai import (
    AIApprovalDecisionRequest,
    AIApprovalDecisionResponse,
    AIApprovalRequestDTO,
    AIChangesetRevertRequest,
    AIChangesetRevertResponse,
    AIChatRequest,
    AIChatResponse,
    AIConversationOut,
    AIConversationThinkingTierRequest,
    AIConversationVisibilityRequest,
    AIConversationReplayDTO,
    AIConversationSnapshotDTO,
    AIMessageDTO,
    AITimelineEventDTO,
    AIInventoryQuickDraftRequest,
    AIHumanInputResponseRequest,
    AIQualityMetricsResponse,
    AIRecommendationSelectionRequest,
    AIRegistryResponse,
    AIRunLLMExchangeDTO,
    AIRunLLMExchangeResponse,
    AIRunCancellationResponse,
    AIRunRetryRequest,
    AIRunSteerRequest,
    AIRunSteerResponse,
    AIStatusResponse,
    AIRunEventDTO,
    AIRunTraceOtelResponse,
    AIRunTraceResponse,
    AIRunTraceTreeResponse,
    GenerateRecipeDraftRequest,
    GenerateRecipeDraftResponse,
)
from app.ai.draft_contracts import (
    AI_DRAFT_CONTRACTS_HEADER,
    ClientContractUpgradeRequired,
    DraftContractCapabilities,
    recipe_cook_contracts_probe,
)
from app.ai.errors import AIConflictError, ChangesetCommitConflictError
from app.api.ai_auto_execution import permanent_revert_conflict_exception
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.ai.skills import build_workspace_skill_registry
from app.ai.tools import build_workspace_tool_registry
from app.ai.workspace_service import AIApplicationService
from app.api.ai_contracts import (
    get_ai_draft_contract_capabilities,
    set_ai_client_aware_headers,
)
from app.ai.workflows.conversation_access import (
    accessible_ai_conversation_clause,
    require_ai_conversation_access,
    require_ai_run_access,
)
from app.ai.workflows.conversations import find_active_conversation_run
from app.ai.workflows.orchestrator.profiles import ORCHESTRATOR_PROFILE_REGISTRY, OrchestratorProfile, profile_with_skill_route_hints
from app.ai.observability.otel import OTEL_GENAI_SCHEMA_URL, serialize_otel_genai_trace
from app.ai.observability.serializers import serialize_ai_run_llm_exchange, serialize_ai_run_trace_span
from app.services.ai_client_projection import (
    project_ai_chat_response,
    project_ai_conversation,
    project_ai_decision_response,
    project_ai_message,
    project_ai_run_event,
    project_ai_sse_event,
    project_ai_timeline_event,
    require_viewer_contract,
)
from app.services.serializers import serialize_ai_conversation, serialize_ai_message, serialize_ai_run_event
from app.services.ai_timeline import AITimelineService
from app.services.ai_quality import build_ai_quality_metrics
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_operations.result_projection import hydrate_operation_result_server_now
from app.services.family_model_settings.status import project_member_safe_ai_status
from app.services.media_access_projection import (
    rehydrate_media_access,
    rehydrate_media_access_ephemeral,
)

router = APIRouter(tags=["ai"])
logger = logging.getLogger(__name__)


def _discard_transient_chat_history(db: Session, *, family_id: str, response: dict) -> None:
    conversation_id = str(response.get("conversation_id") or "")
    run = response.get("run") if isinstance(response.get("run"), dict) else {}
    run_id = str(run.get("id") or "")
    if not conversation_id or not run_id:
        return
    purge_ai_conversation_user_data(
        db,
        family_id=family_id,
        conversation_id=conversation_id,
        expected_run_id=run_id,
    )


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


@router.get("/api/ai/conversations", response_model=list[AIConversationOut])
def list_ai_conversations(
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> list[dict]:
    user, membership = auth
    rows = list(
        db.execute(
            select(AIConversation, User.display_name)
            .join(User, User.id == AIConversation.owner_user_id)
            .where(
                AIConversation.family_id == membership.family_id,
                accessible_ai_conversation_clause(user.id),
            )
            .order_by(func.coalesce(AIConversation.last_message_at, AIConversation.created_at).desc(), AIConversation.created_at.desc())
            .limit(20)
        )
    )
    set_ai_client_aware_headers(response)
    return [
        project_ai_conversation(
            serialize_ai_conversation(item, owner_display_name=display_name or "", current_user_id=user.id),
            capabilities,
        )
        for item, display_name in rows
    ]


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
                "scripts": [
                    function.tool_name
                    for function in skill_registry.get(manifest.key).script_catalog.functions()
                ],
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


@router.patch("/api/ai/conversations/{conversation_id}/visibility", response_model=AIConversationOut)
def update_ai_conversation_visibility(
    conversation_id: str,
    payload: AIConversationVisibilityRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        conversation = require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            capability="manage",
            for_update=True,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    active = find_active_conversation_run(db, family_id=membership.family_id, conversation_id=conversation.id)
    if (
        conversation.last_run_status in {"pending", "running", "cancelling"}
        or (active is not None and active.status in {"pending", "running", "cancelling"})
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="会话正在生成回复，请先等待完成或取消当前任务")
    if conversation.visibility != payload.visibility:
        conversation.visibility = payload.visibility
        conversation.compacted_summary_json = None
    commit_session(db)
    set_ai_client_aware_headers(response)
    return project_ai_conversation(
        serialize_ai_conversation(
            conversation,
            owner_display_name=user.display_name,
            current_user_id=user.id,
        ),
        capabilities,
    )


@router.patch("/api/ai/conversations/{conversation_id}/thinking-tier", response_model=AIConversationOut)
def update_ai_conversation_thinking_tier(
    conversation_id: str,
    payload: AIConversationThinkingTierRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        conversation = require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            capability="contribute",
            for_update=True,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    active = find_active_conversation_run(db, family_id=membership.family_id, conversation_id=conversation.id)
    if (
        conversation.last_run_status in {"pending", "running", "cancelling"}
        or (active is not None and active.status in {"pending", "running", "cancelling"})
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="会话正在生成回复，请先等待完成或取消当前任务")
    next_context = dict(conversation.context) if isinstance(conversation.context, dict) else {}
    next_context["thinking_tier"] = payload.thinking_tier
    conversation.context = next_context
    owner_name = (
        user.display_name
        if conversation.owner_user_id == user.id
        else (
            db.scalar(select(User.display_name).where(User.id == conversation.owner_user_id))
            or ""
        )
    )
    commit_session(db)
    set_ai_client_aware_headers(response)
    return project_ai_conversation(
        serialize_ai_conversation(
            conversation,
            owner_display_name=owner_name,
            current_user_id=user.id,
        ),
        capabilities,
    )


@router.delete("/api/ai/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_conversation(
    conversation_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Response:
    user, membership = auth
    try:
        # 1. Verify ownership non-locking before acquiring row locks.
        require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            capability="manage",
            for_update=False,
        )
        # 2. Enforce global lock order (§3.6: AIAgentRun ASC -> AIConversation)
        #    so purging conversation runs cannot deadlock with concurrent
        #    Run-first writers such as `POST /api/ai/runs/{run_id}/steer`.
        db.scalars(
            select(AIAgentRun.id)
            .where(
                AIAgentRun.family_id == membership.family_id,
                AIAgentRun.conversation_id == conversation_id,
            )
            .order_by(AIAgentRun.id.asc())
            .with_for_update()
        ).all()
        conversation = require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            capability="manage",
            for_update=True,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    active = find_active_conversation_run(db, family_id=membership.family_id, conversation_id=conversation.id)
    if (
        conversation.last_run_status in {"pending", "running", "cancelling"}
        or (active is not None and active.status in {"pending", "running", "cancelling"})
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="会话正在生成回复，请先等待完成或取消当前任务")

    purge_ai_conversation_user_data(
        db,
        family_id=membership.family_id,
        conversation_id=conversation.id,
    )
    commit_session(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/api/ai/chat", response_model=AIChatResponse)
def chat_ai(
    payload: AIChatRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).chat(
            family_id=membership.family_id,
            user_id=user.id,
            message=payload.message,
            conversation_id=payload.conversation_id,
            client_message_id=payload.client_message_id,
            client_run_id=payload.client_run_id,
            quick_task=payload.quick_task,
            subject=payload.subject.model_dump() if payload.subject else {},
            attachments=[attachment.model_dump() for attachment in payload.attachments],
            thinking_tier=payload.thinking_tier,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except AIConflictError as exc:
        logger.warning(
            "AI chat request rejected status=409 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        logger.warning(
            "AI chat request rejected status=400 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        logger.warning(
            "AI chat request rejected status=404 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception:
        logger.exception(
            "AI chat request failed family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
        )
        raise
    if not payload.persist_history:
        _discard_transient_chat_history(db, family_id=membership.family_id, response=result)
    commit_session(db)
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=project_ai_chat_response(result, capabilities),
    )


@router.post("/api/ai/chat/stream")
def stream_chat_ai(
    payload: AIChatRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id

    def encode(event: str, data: dict) -> str:
        encoded = jsonable_encoder(data)
        event_id = None
        if isinstance(encoded, dict):
            nested = encoded.get("timeline_event") if isinstance(encoded.get("timeline_event"), dict) else None
            event_id = encoded.get("event_id") or (nested or {}).get("event_id")
        prefix = f"id: {event_id}\n" if isinstance(event_id, str) and event_id else ""
        return f"{prefix}event: {event}\ndata: {json.dumps(encoded, ensure_ascii=False)}\n\n"

    db_bind = db.get_bind()

    def generate():
        try:
            service = AIApplicationService(db)
            for event, data in service.stream_chat(
                family_id=family_id,
                user_id=user_id,
                message=payload.message,
                conversation_id=payload.conversation_id,
                client_message_id=payload.client_message_id,
                client_run_id=payload.client_run_id,
                quick_task=payload.quick_task,
                subject=payload.subject.model_dump() if payload.subject else {},
                attachments=[attachment.model_dump() for attachment in payload.attachments],
                thinking_tier=payload.thinking_tier,
                generation_contracts=capabilities.values,
                discard_history_on_terminal=not payload.persist_history,
                emit_timeline_prelude=True,
            ):
                if event == "response" and db.in_transaction():
                    commit_session(db)
                projected_event, projected_data = project_ai_sse_event(
                    event,
                    data,
                    viewer_capabilities=capabilities,
                )
                yield encode(
                    projected_event,
                    rehydrate_media_access_ephemeral(db_bind, family_id=family_id, payload=projected_data),
                )
        except ClientContractUpgradeRequired as exc:
            yield encode("error", {"detail": exc.to_detail(), "status": 409})
            return
        except AIConflictError as exc:
            logger.warning(
                "AI stream chat request rejected status=409 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
                exc,
            )
            yield encode("error", {"detail": str(exc), "status": 409})
            return
        except ValueError as exc:
            logger.warning(
                "AI stream chat request rejected status=400 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
                exc,
            )
            yield encode("error", {"detail": str(exc), "status": 400})
            return
        except LookupError as exc:
            logger.warning(
                "AI stream chat request rejected status=404 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
                exc,
            )
            yield encode("error", {"detail": str(exc), "status": 404})
            return
        except Exception:
            logger.exception(
                "AI stream chat request failed family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
            )
            yield encode("error", {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500})
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Vary": AI_DRAFT_CONTRACTS_HEADER,
        },
    )


@router.get(
    "/api/ai/conversations/{conversation_id}/messages",
    response_model=AIConversationSnapshotDTO,
)
def list_ai_messages(
    conversation_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        conversation = require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    version_before = int(conversation.timeline_version or 0)
    messages = list(
        db.scalars(
            select(AIMessage)
            .where(AIMessage.conversation_id == conversation_id, AIMessage.family_id == membership.family_id)
            .order_by(AIMessage.timeline_position.asc(), AIMessage.id.asc())
        )
    )
    response_now = utcnow()
    serialized_messages = [
        serialize_ai_message(item, response_now=response_now)
        for item in messages
    ]
    set_ai_client_aware_headers(response)
    projected_messages = [
        project_ai_message(item, capabilities)
        for item in serialized_messages
    ]
    snapshot_sequence = max(
        [version_before, *(int(getattr(item, "snapshot_sequence", 0) or 0) for item in messages)]
    )
    payload = {
        "conversation_id": conversation.id,
        "snapshot_sequence": snapshot_sequence,
        "messages": projected_messages,
    }
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=payload,
    )


@router.get(
    "/api/ai/conversations/{conversation_id}/events",
    response_model=AIConversationReplayDTO,
)
def list_ai_timeline_events(
    conversation_id: str,
    response: Response,
    after_sequence: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            capability="view",
        )
        events = AITimelineService(db).replay(
            family_id=membership.family_id,
            conversation_id=conversation_id,
            after_sequence=after_sequence,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    response_now = utcnow()
    projected_events = [
        hydrate_operation_result_server_now(
            project_ai_timeline_event(event.to_dict(), capabilities),
            response_now,
        )
        for event in events
    ]
    payload = (
        rehydrate_media_access(
            db,
            family_id=membership.family_id,
            payload=projected_events,
        )
        if projected_events
        else []
    )
    set_ai_client_aware_headers(response)
    return {
        "conversation_id": conversation_id,
        "from_sequence": payload[0]["sequence"] if payload else after_sequence + 1,
        "to_sequence": payload[-1]["sequence"] if payload else after_sequence,
        "events": payload,
    }


_ACTIVE_SSE_RUN_STATUSES = ("pending", "running", "cancelling")
_SSE_BROKER_FALLBACK_POLL_SECONDS = 1.5
_SSE_HEARTBEAT_INTERVAL_SECONDS = 15.0


@router.get("/api/ai/conversations/{conversation_id}/events/stream")
async def stream_ai_timeline_events(
    conversation_id: str,
    request: Request,
    after_sequence: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    follow: bool = Query(default=True),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id
    auth_session_id: str | None = None
    auth_token_exp = None
    if credentials is not None:
        try:
            claims = decode_access_token(credentials.credentials)
            auth_session_id = claims.session_id
            auth_token_exp = claims.expires_at
        except AccessTokenInvalid as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "access_token_invalid", "message": "登录已失效，请重新登录"},
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    db_bind = db.get_bind()
    # Always release the request-scoped DB session off the event loop BEFORE
    # entering the long-lived async Live-Tail generator so idle SSE holds 0 DB connections.
    await run_in_threadpool(db.close)

    def encode(projected_event: dict) -> str:
        return (
            f"id: {projected_event['event_id']}\n"
            "event: timeline\n"
            f"data: {json.dumps(jsonable_encoder(projected_event), ensure_ascii=False)}\n\n"
        )

    def _verify_live_auth(short_db: Session) -> None:
        if auth_token_exp is not None and utcnow() >= auth_token_exp:
            raise PermissionError("登录已失效，请重新登录")
        active_user = get_user_by_id(short_db, user_id)
        if active_user is None or getattr(active_user, "must_change_password", False):
            raise PermissionError("登录已失效，请重新登录")
        active_membership = get_active_membership(short_db, user_id)
        if active_membership is None or active_membership.family_id != family_id:
            raise PermissionError("登录已失效，请重新登录")
        if auth_session_id is not None:
            active_session = get_active_auth_session(
                short_db,
                session_id=auth_session_id,
                user_id=user_id,
            )
            if active_session is None:
                raise PermissionError("登录已失效，请重新登录")

    def _resolve_initial_cursor() -> int:
        short_db = Session(
            bind=db_bind,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )
        try:
            _verify_live_auth(short_db)
            require_ai_conversation_access(
                short_db,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                capability="view",
            )
            resolved_cursor = max(after_sequence, 0)
            if last_event_id:
                try:
                    # Last-Event-ID is resolved strictly AFTER authorization checks.
                    event_row = short_db.scalar(
                        select(AIConversationEvent.sequence).where(
                            AIConversationEvent.id == last_event_id,
                            AIConversationEvent.family_id == family_id,
                            AIConversationEvent.conversation_id == conversation_id,
                        )
                    )
                    if event_row is not None:
                        resolved_cursor = max(resolved_cursor, int(event_row))
                except Exception:
                    pass
            return resolved_cursor
        finally:
            short_db.close()

    def _fetch_batch(after_seq: int) -> tuple[list[dict], bool]:
        short_db = Session(
            bind=db_bind,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )
        try:
            _verify_live_auth(short_db)
            require_ai_conversation_access(
                short_db,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                capability="view",
            )
            # Check active runs AND active execution leases BEFORE reading timeline
            # events so READ COMMITTED / two-commit finalization can never miss
            # a terminal event committed between the two queries.
            now = utcnow()
            active_run_id = short_db.scalar(
                select(AIAgentRun.id)
                .where(
                    AIAgentRun.family_id == family_id,
                    AIAgentRun.conversation_id == conversation_id,
                    AIAgentRun.status.in_(_ACTIVE_SSE_RUN_STATUSES),
                )
                .limit(1)
            )
            has_active_work = active_run_id is not None
            if not has_active_work:
                active_lease_run_id = short_db.scalar(
                    select(AIRunExecutionLease.run_id)
                    .join(AIAgentRun, AIAgentRun.id == AIRunExecutionLease.run_id)
                    .where(
                        AIAgentRun.family_id == family_id,
                        AIAgentRun.conversation_id == conversation_id,
                        AIRunExecutionLease.family_id == family_id,
                        AIRunExecutionLease.worker_id.is_not(None),
                        AIRunExecutionLease.lease_until > now,
                    )
                    .limit(1)
                )
                has_active_work = active_lease_run_id is not None
            events = AITimelineService(short_db).replay(
                family_id=family_id,
                conversation_id=conversation_id,
                after_sequence=after_seq,
                limit=limit,
            )
            response_now = utcnow()
            projected_batch = [
                hydrate_operation_result_server_now(
                    project_ai_timeline_event(event.to_dict(), capabilities),
                    response_now,
                )
                for event in events
            ]
            if projected_batch:
                projected_batch = rehydrate_media_access(
                    short_db,
                    family_id=family_id,
                    payload=projected_batch,
                )
            return projected_batch, has_active_work
        finally:
            short_db.close()

    async def generate():
        broker = get_conversation_event_broker()
        last_activity_at = monotonic()
        # Subscribe BEFORE resolving initial cursor / first batch so zero commits can be missed.
        with broker.subscribe(family_id=family_id, conversation_id=conversation_id) as wakeup:
            try:
                current_cursor = await run_in_threadpool(_resolve_initial_cursor)
            except PermissionError as exc:
                yield f"event: error\ndata: {json.dumps({'detail': str(exc), 'status': 401}, ensure_ascii=False)}\n\n"
                return
            except LookupError as exc:
                yield f"event: error\ndata: {json.dumps({'detail': str(exc), 'status': 404}, ensure_ascii=False)}\n\n"
                return

            while True:
                wakeup.clear()
                try:
                    batch, has_active_run = await run_in_threadpool(_fetch_batch, current_cursor)
                except PermissionError as exc:
                    yield f"event: error\ndata: {json.dumps({'detail': str(exc), 'status': 401}, ensure_ascii=False)}\n\n"
                    return
                except LookupError as exc:
                    yield f"event: error\ndata: {json.dumps({'detail': str(exc), 'status': 404}, ensure_ascii=False)}\n\n"
                    return

                for event_dict in batch:
                    current_cursor = max(current_cursor, int(event_dict.get("sequence") or current_cursor))
                    yield encode(event_dict)
                    last_activity_at = monotonic()

                if not follow:
                    return
                # Drain any remaining backlog pages immediately without waiting or truncating on prior runs' terminal events.
                if len(batch) >= limit:
                    if await request.is_disconnected():
                        return
                    continue
                if not has_active_run:
                    return
                if await request.is_disconnected():
                    return

                # Wait asynchronously with ZERO DB connections held; 1.5s low-frequency
                # fallback poll guarantees multi-process visibility, 15s SSE keepalive.
                try:
                    await asyncio.wait_for(wakeup.wait(), timeout=_SSE_BROKER_FALLBACK_POLL_SECONDS)
                except TimeoutError:
                    if await request.is_disconnected():
                        return
                    if monotonic() - last_activity_at >= _SSE_HEARTBEAT_INTERVAL_SECONDS:
                        yield ": keepalive\n\n"
                        last_activity_at = monotonic()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Vary": AI_DRAFT_CONTRACTS_HEADER,
        },
    )


@router.post("/api/ai/messages/{message_id}/recommendation-selection", response_model=AIMessageDTO)
def record_ai_recommendation_selection(
    message_id: str,
    payload: AIRecommendationSelectionRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        message = AIApplicationService(db).record_recommendation_selection(
            family_id=membership.family_id,
            user_id=user.id,
            message_id=message_id,
            part_id=payload.part_id,
            card_id=payload.card_id,
            entity_id=payload.entity_id,
            food_plan_item_id=payload.food_plan_item_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    commit_session(db)
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=project_ai_message(serialize_ai_message(message), capabilities),
    )


@router.post("/api/ai/messages/{message_id}/inventory-operation-draft", response_model=AIMessageDTO)
def create_ai_inventory_operation_draft(
    message_id: str,
    payload: AIInventoryQuickDraftRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        message = AIApplicationService(db).create_inventory_quick_draft(
            family_id=membership.family_id,
            user_id=user.id,
            message_id=message_id,
            part_id=payload.part_id,
            card_id=payload.card_id,
            item_id=payload.item_id,
            action=payload.action,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    commit_session(db)
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=project_ai_message(serialize_ai_message(message), capabilities),
    )


@router.get("/api/ai/runs/{run_id}/events", response_model=list[AIRunEventDTO])
def list_ai_run_events(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> list[dict]:
    user, membership = auth
    try:
        require_ai_run_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    events = list(
        db.scalars(
            select(AIRunEvent)
            .where(AIRunEvent.run_id == run_id, AIRunEvent.family_id == membership.family_id)
            .order_by(AIRunEvent.created_at.asc())
        )
    )
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=[project_ai_run_event(serialize_ai_run_event(item), capabilities) for item in events],
    )


@router.get("/api/ai/runs/{run_id}/events/stream")
def stream_ai_run_events(
    run_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth

    def encode(event: str, data: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"

    def generate():
        try:
            require_ai_run_access(
                db,
                family_id=membership.family_id,
                user_id=user.id,
                run_id=run_id,
                capability="view",
            )
        except LookupError as exc:
            yield encode("error", {"detail": str(exc), "status": 404})
            return
        events = list(
            db.scalars(
                select(AIRunEvent)
                .where(AIRunEvent.run_id == run_id, AIRunEvent.family_id == membership.family_id)
                .order_by(AIRunEvent.created_at.asc())
            )
        )
        for item in events:
            projected_event, projected_data = project_ai_sse_event(
                "progress",
                serialize_ai_run_event(item),
                viewer_capabilities=capabilities,
            )
            yield encode(
                projected_event,
                rehydrate_media_access(db, family_id=membership.family_id, payload=projected_data),
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Vary": AI_DRAFT_CONTRACTS_HEADER,
        },
    )


@router.get("/api/ai/runs/{run_id}/trace", response_model=AIRunTraceResponse)
def get_ai_run_trace(
    run_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        run = require_ai_run_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    spans = list(
        db.scalars(
            select(AIRunTraceSpan)
            .where(AIRunTraceSpan.run_id == run_id, AIRunTraceSpan.family_id == membership.family_id)
            .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
        )
    )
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
    try:
        run = require_ai_run_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    spans = list(
        db.scalars(
            select(AIRunTraceSpan)
            .where(AIRunTraceSpan.run_id == run_id, AIRunTraceSpan.family_id == membership.family_id)
            .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
        )
    )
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
    try:
        run = require_ai_run_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    spans = list(
        db.scalars(
            select(AIRunTraceSpan)
            .where(AIRunTraceSpan.run_id == run_id, AIRunTraceSpan.family_id == membership.family_id)
            .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
        )
    )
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
    try:
        run = require_ai_run_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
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
    try:
        require_ai_run_access(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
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


@router.post("/api/ai/runs/{run_id}/cancel", response_model=AIRunCancellationResponse)
def cancel_ai_run(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    service = AIApplicationService(db)
    try:
        service.record_run_cancellation(family_id=membership.family_id, user_id=user.id, run_id=run_id)
        commit_session(db)
        result = service.apply_run_cancellation(family_id=membership.family_id, user_id=user.id, run_id=run_id)
        commit_session(db)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if result["outcome"] == "run_not_cancellable":
        run_status = result["run"]["status"] if isinstance(result.get("run"), dict) else ""
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "run_not_cancellable",
                "run_status": run_status,
                "recovery_hint": "refresh",
            },
        )
    response.status_code = (
        status.HTTP_202_ACCEPTED
        if result["outcome"] == "cancel_requested"
        else status.HTTP_200_OK
    )
    return result


@router.post("/api/ai/runs/{run_id}/steer", response_model=AIRunSteerResponse)
def steer_ai_run(
    run_id: str,
    payload: AIRunSteerRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).enqueue_run_steer(
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            content=payload.content,
            client_message_id=payload.client_message_id,
        )
        if result.get("outcome") != "run_not_steerable":
            commit_session(db)
        else:
            db.rollback()
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    if result.get("outcome") == "run_not_steerable":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "run_not_steerable",
                "run_status": str(result.get("run_status") or ""),
                "recovery_hint": "refresh",
            },
        )
    response.status_code = int(result.get("http_status") or status.HTTP_202_ACCEPTED)
    return {
        "outcome": result["outcome"],
        "steer": result["steer"],
        "run": result["run"],
    }


@router.get("/api/ai/runs/{run_id}/cancellation", response_model=AIRunCancellationResponse)
def get_ai_run_cancellation(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).get_run_cancellation(
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if result["outcome"] == "run_not_cancellable":
        run_status = result["run"]["status"] if isinstance(result.get("run"), dict) else ""
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "run_not_cancellable",
                "run_status": run_status,
                "recovery_hint": "refresh",
            },
        )
    response.status_code = (
        status.HTTP_202_ACCEPTED
        if result["outcome"] == "cancel_requested"
        else status.HTTP_200_OK
    )
    return result


@router.post("/api/ai/runs/{run_id}/retry", response_model=AIChatResponse)
def retry_ai_run(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).retry_run(
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    commit_session(db)
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=project_ai_chat_response(result, capabilities),
    )


@router.post("/api/ai/runs/{run_id}/retry/stream")
def stream_retry_ai_run(
    run_id: str,
    payload: AIRunRetryRequest | None = Body(default=None),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id
    service = AIApplicationService(db)
    try:
        mode, prepared = service.prepare_retry_run(
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
        )
    except ClientContractUpgradeRequired as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if mode == "draft_replay":
        commit_session(db)
    else:
        # Release any FOR UPDATE row lock held during draft recovery inspection
        # before entering the streaming chat lifecycle.
        db.rollback()

    def encode(event: str, data: dict) -> str:
        encoded = jsonable_encoder(data)
        event_id = None
        if isinstance(encoded, dict):
            nested = encoded.get("timeline_event") if isinstance(encoded.get("timeline_event"), dict) else None
            event_id = encoded.get("event_id") or (nested or {}).get("event_id")
        prefix = f"id: {event_id}\n" if isinstance(event_id, str) and event_id else ""
        return f"{prefix}event: {event}\ndata: {json.dumps(encoded, ensure_ascii=False)}\n\n"

    db_bind = db.get_bind()
    client_run_id = payload.client_run_id if payload else None
    thinking_tier = payload.thinking_tier if payload else None

    def generate():
        try:
            if mode == "draft_replay":
                projected_event, projected_data = project_ai_sse_event(
                    "response",
                    prepared,
                    viewer_capabilities=capabilities,
                )
                yield encode(
                    projected_event,
                    rehydrate_media_access_ephemeral(db_bind, family_id=family_id, payload=projected_data),
                )
                return

            stream_service = AIApplicationService(db)
            for event, data in stream_service.stream_chat(
                family_id=family_id,
                user_id=user_id,
                message=prepared["message"],
                conversation_id=prepared["conversation_id"],
                client_message_id=prepared["client_message_id"],
                client_run_id=client_run_id,
                quick_task=prepared["quick_task"],
                subject=prepared["subject"],
                thinking_tier=thinking_tier,
                generation_contracts=capabilities.values,
                emit_timeline_prelude=True,
            ):
                if event == "response" and db.in_transaction():
                    commit_session(db)
                projected_event, projected_data = project_ai_sse_event(
                    event,
                    data,
                    viewer_capabilities=capabilities,
                )
                yield encode(
                    projected_event,
                    rehydrate_media_access_ephemeral(db_bind, family_id=family_id, payload=projected_data),
                )
        except ClientContractUpgradeRequired as exc:
            db.rollback()
            yield encode("error", {"detail": exc.to_detail(), "status": 409})
            return
        except AIConflictError as exc:
            db.rollback()
            logger.warning(
                "AI stream retry request rejected status=409 family_id=%s user_id=%s source_run_id=%s client_run_id=%s error=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
                exc,
            )
            yield encode("error", {"detail": str(exc), "status": 409})
            return
        except ValueError as exc:
            db.rollback()
            logger.warning(
                "AI stream retry request rejected status=409 family_id=%s user_id=%s source_run_id=%s client_run_id=%s error=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
                exc,
            )
            yield encode("error", {"detail": str(exc), "status": 409})
            return
        except LookupError as exc:
            db.rollback()
            logger.warning(
                "AI stream retry request rejected status=404 family_id=%s user_id=%s source_run_id=%s client_run_id=%s error=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
                exc,
            )
            yield encode("error", {"detail": str(exc), "status": 404})
            return
        except Exception:
            db.rollback()
            logger.exception(
                "AI stream retry request failed family_id=%s user_id=%s source_run_id=%s client_run_id=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
            )
            yield encode("error", {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500})
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Vary": AI_DRAFT_CONTRACTS_HEADER,
        },
    )


@router.post("/api/ai/messages/{message_id}/parts/{part_id}/regenerate", response_model=AIChatResponse)
def regenerate_ai_message_part(
    message_id: str,
    part_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).regenerate_part(
            family_id=membership.family_id,
            user_id=user.id,
            message_id=message_id,
            part_id=part_id,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    commit_session(db)
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=project_ai_chat_response(result, capabilities),
    )


@router.get("/api/ai/conversations/{conversation_id}/approvals/pending", response_model=list[AIApprovalRequestDTO])
def list_pending_ai_approvals(
    conversation_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> list[dict]:
    user, membership = auth
    try:
        approvals = AIApplicationService(db).pending_approvals(
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            viewer_capabilities=capabilities,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=approvals,
    )


@router.post(
    "/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision",
    response_model=AIApprovalDecisionResponse,
)
def decide_ai_approval(
    conversation_id: str,
    approval_id: str,
    payload: AIApprovalDecisionRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).decide_approval(
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=payload.decision,
            draft_version=payload.draft_version,
            changeset_version=getattr(payload, "changeset_version", None),
            values=payload.values,
            comment=payload.comment,
            generation_contracts=capabilities.values,
            viewer_capabilities=capabilities,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except ChangesetCommitConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    commit_session(db)
    set_ai_client_aware_headers(response)
    response_now = utcnow()
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=hydrate_operation_result_server_now(
            project_ai_decision_response(result, capabilities),
            response_now,
        ),
    )


@router.post("/api/ai/conversations/{conversation_id}/human-input/{request_id}/response", response_model=AIChatResponse)
def respond_ai_human_input(
    conversation_id: str,
    request_id: str,
    payload: AIHumanInputResponseRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = AIApplicationService(db).respond_human_input(
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=payload.selected_option_ids,
            text=payload.text,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    commit_session(db)
    set_ai_client_aware_headers(response)
    return rehydrate_media_access(
        db,
        family_id=membership.family_id,
        payload=project_ai_chat_response(result, capabilities),
    )


@router.post("/api/ai/conversations/{conversation_id}/human-input/{request_id}/response/stream")
def stream_ai_human_input_response(
    conversation_id: str,
    request_id: str,
    payload: AIHumanInputResponseRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id

    def encode(event: str, data: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"

    db_bind = db.get_bind()

    def generate():
        try:
            service = AIApplicationService(db)
            for event, data in service.stream_human_input_response(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                request_id=request_id,
                selected_option_ids=payload.selected_option_ids,
                text=payload.text,
                generation_contracts=capabilities.values,
            ):
                if event == "response" and db.in_transaction():
                    commit_session(db)
                projected_event, projected_data = project_ai_sse_event(
                    event,
                    data,
                    viewer_capabilities=capabilities,
                )
                yield encode(
                    projected_event,
                    rehydrate_media_access_ephemeral(db_bind, family_id=family_id, payload=projected_data),
                )
        except ClientContractUpgradeRequired as exc:
            yield encode("error", {"detail": exc.to_detail(), "status": 409})
            return
        except AIConflictError as exc:
            yield encode("error", {"detail": str(exc), "status": 409})
            return
        except ValueError as exc:
            yield encode("error", {"detail": str(exc), "status": 400})
            return
        except LookupError as exc:
            yield encode("error", {"detail": str(exc), "status": 404})
            return
        except Exception:
            logger.exception(
                "AI human input stream failed family_id=%s user_id=%s conversation_id=%s request_id=%s",
                family_id,
                user_id,
                conversation_id,
                request_id,
            )
            yield encode("error", {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500})
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Vary": AI_DRAFT_CONTRACTS_HEADER,
        },
    )


@router.post("/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision/stream")
def stream_ai_approval_decision(
    conversation_id: str,
    approval_id: str,
    payload: AIApprovalDecisionRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id

    def encode(event: str, data: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"

    db_bind = db.get_bind()

    def generate():
        try:
            service = AIApplicationService(db)
            for event, data in service.stream_approval_decision(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                approval_id=approval_id,
                decision=payload.decision,
                draft_version=payload.draft_version,
                changeset_version=getattr(payload, "changeset_version", None),
                values=payload.values,
                comment=payload.comment,
                generation_contracts=capabilities.values,
                viewer_capabilities=capabilities,
            ):
                if event == "response" and db.in_transaction():
                    commit_session(db)
                projected_event, projected_data = project_ai_sse_event(
                    event,
                    data,
                    viewer_capabilities=capabilities,
                )
                yield encode(
                    projected_event,
                    rehydrate_media_access_ephemeral(db_bind, family_id=family_id, payload=projected_data),
                )
        except ClientContractUpgradeRequired as exc:
            yield encode("error", {"detail": exc.to_detail(), "status": 409})
            return
        except ChangesetCommitConflictError as exc:
            if db.in_transaction():
                db.rollback()
            yield encode("error", {"detail": exc.to_detail(), "status": 409})
            return
        except PermissionError as exc:
            if db.in_transaction():
                db.rollback()
            yield encode("error", {"detail": str(exc), "status": 403})
            return
        except LookupError as exc:
            yield encode("error", {"detail": str(exc), "status": 404})
            return
        except AIConflictError as exc:
            yield encode("error", {"detail": str(exc), "status": 409})
            return
        except ValueError as exc:
            yield encode("error", {"detail": str(exc), "status": 409})
            return
        except Exception:
            logger.exception(
                "AI approval decision stream failed family_id=%s user_id=%s conversation_id=%s approval_id=%s",
                family_id,
                user_id,
                conversation_id,
                approval_id,
            )
            yield encode("error", {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500})
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Vary": AI_DRAFT_CONTRACTS_HEADER,
        },
    )


@router.post("/api/ai/changesets/{changeset_id}/revert", response_model=AIChangesetRevertResponse)
def revert_ai_changeset(
    changeset_id: str,
    payload: AIChangesetRevertRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        result = AIApplicationService(db).revert_changeset(
            family_id=membership.family_id,
            actor_user_id=user.id,
            actor_role=membership.role,
            changeset_id=changeset_id,
            client_request_id=payload.client_request_id,
        )
    except AIRevertError as exc:
        if exc.permanent_block:
            commit_session(db)
            if exc.response is not None:
                exc.response = AIRevertCoordinator.hydrate_response(
                    exc.response,
                    server_now=utcnow(),
                )
                raise permanent_revert_conflict_exception(exc) from exc
        else:
            db.rollback()
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise
    commit_session(db)
    response_now = utcnow()
    result["server_now"] = response_now
    if isinstance(result.get("result_card"), dict):
        result["result_card"] = hydrate_operation_result_server_now(
            result["result_card"],
            response_now,
        )
    return result


@router.post("/api/ai/recipes/draft", response_model=GenerateRecipeDraftResponse)
def generate_recipe_draft(
    payload: GenerateRecipeDraftRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    has_minimum_input = bool(
        payload.title.strip()
        or payload.prompt.strip()
        or payload.ingredient_ids
        or any(item.strip() for item in payload.extra_ingredients)
    )
    if not has_minimum_input:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先填写菜名、添加至少一个食材，或写一句补充说明。",
        )
    user, membership = auth
    result = AIApplicationService(db).generate_recipe_draft(
        family_id=membership.family_id,
        user_id=user.id,
        prompt=payload.prompt,
        subject={
            "title": payload.title,
            "ingredientIds": payload.ingredient_ids,
            "extraIngredients": payload.extra_ingredients,
            "servings": payload.servings,
            "prepMinutes": payload.prep_minutes,
            "difficulty": payload.difficulty.value if payload.difficulty else None,
            "sceneTags": payload.scene_tags,
        },
        generate_image=payload.generate_image,
    )
    commit_session(db)
    return result
