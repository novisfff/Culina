from __future__ import annotations

import asyncio
import json
from time import monotonic

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.ai.workflows.conversations import find_active_conversation_run
from app.api.ai_common import (
    ai_facade_attr,
    ai_sse_response_headers,
    ai_utcnow,
    apply_client_aware_headers,
    build_ai_service,
    commit_ai_session,
    finalize_message_response,
    project_and_hydrate_timeline_events,
    rehydrate_ai_media,
)
from app.api.ai_contracts import get_ai_draft_contract_capabilities
from app.core.deps import bearer_scheme, get_current_auth
from app.core.security import AccessTokenInvalid, decode_access_token
from app.db.session import get_db
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIConversationEvent,
    AIMessage,
    AIRunExecutionLease,
    User,
)
from app.repos.auth import get_active_membership, get_user_by_id
from app.schemas.ai import (
    AIConversationOut,
    AIConversationReplayDTO,
    AIConversationSnapshotDTO,
    AIConversationThinkingTierRequest,
    AIConversationVisibilityRequest,
    AIInventoryQuickDraftRequest,
    AIMessageDTO,
    AIRecommendationSelectionRequest,
)
from app.services.ai_client_projection import (
    project_ai_conversation,
    project_ai_message,
)
from app.services.ai_contracts.access import (
    accessible_ai_conversation_clause,
    require_ai_conversation_access,
)
from app.services.ai_contracts.draft_contracts import DraftContractCapabilities
from app.services.ai_event_broker import get_conversation_event_broker
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_timeline import AITimelineService
from app.services.auth_sessions import get_active_auth_session
from app.services.serializers import serialize_ai_conversation, serialize_ai_message

router = APIRouter()

_ACTIVE_SSE_RUN_STATUSES = ("pending", "running", "cancelling")
_SSE_BROKER_FALLBACK_POLL_SECONDS = 1.5
_SSE_HEARTBEAT_INTERVAL_SECONDS = 15.0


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
            .order_by(
                func.coalesce(AIConversation.last_message_at, AIConversation.created_at).desc(),
                AIConversation.created_at.desc(),
            )
            .limit(20)
        )
    )
    apply_client_aware_headers(response)
    return [
        project_ai_conversation(
            serialize_ai_conversation(item, owner_display_name=display_name or "", current_user_id=user.id),
            capabilities,
        )
        for item, display_name in rows
    ]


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
    require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
    try:
        conversation = require_access(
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
    commit_ai_session(db)
    apply_client_aware_headers(response)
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
    require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
    try:
        conversation = require_access(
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
    commit_ai_session(db)
    apply_client_aware_headers(response)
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
    require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
    try:
        # 1. Verify ownership non-locking before acquiring row locks.
        require_access(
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
        conversation = require_access(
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
    commit_ai_session(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
    try:
        conversation = require_access(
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
    response_now = ai_utcnow()
    serialize_fn = ai_facade_attr("serialize_ai_message", serialize_ai_message)
    project_fn = ai_facade_attr("project_ai_message", project_ai_message)
    serialized_messages = [
        serialize_fn(item, response_now=response_now)
        for item in messages
    ]
    apply_client_aware_headers(response)
    projected_messages = [
        project_fn(item, capabilities)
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
    return rehydrate_ai_media(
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
    require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
    try:
        require_access(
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
    payload = project_and_hydrate_timeline_events(
        db,
        family_id=membership.family_id,
        events=events,
        capabilities=capabilities,
    )
    apply_client_aware_headers(response)
    return {
        "conversation_id": conversation_id,
        "from_sequence": payload[0]["sequence"] if payload else after_sequence + 1,
        "to_sequence": payload[-1]["sequence"] if payload else after_sequence,
        "events": payload,
    }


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
        if auth_token_exp is not None and ai_utcnow() >= auth_token_exp:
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
            require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
            require_access(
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
            require_access = ai_facade_attr("require_ai_conversation_access", require_ai_conversation_access)
            require_access(
                short_db,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                capability="view",
            )
            # Check active runs AND active execution leases BEFORE reading timeline
            # events so READ COMMITTED / two-commit finalization can never miss
            # a terminal event committed between the two queries.
            now = ai_utcnow()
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
            projected_batch = project_and_hydrate_timeline_events(
                short_db,
                family_id=family_id,
                events=events,
                capabilities=capabilities,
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
        headers=ai_sse_response_headers(),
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
        message = build_ai_service(db).record_recommendation_selection(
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
    return finalize_message_response(
        db,
        response,
        family_id=membership.family_id,
        message=message,
        capabilities=capabilities,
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
        message = build_ai_service(db).create_inventory_quick_draft(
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
    return finalize_message_response(
        db,
        response,
        family_id=membership.family_id,
        message=message,
        capabilities=capabilities,
    )
