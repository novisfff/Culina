from __future__ import annotations

from datetime import datetime
import json
import logging
import sys
from typing import Any, TypeVar

from fastapi import Response
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.ai.workspace_service import AIApplicationService
from app.api.ai_contracts import set_ai_client_aware_headers
from app.core.utils import utcnow
from app.db.transactions import commit_session
from app.models.domain import AIMessage
from app.services.ai_client_projection import (
    project_ai_chat_response,
    project_ai_message,
    project_ai_sse_event,
    project_ai_timeline_event,
)
from app.services.ai_contracts.draft_contracts import (
    AI_DRAFT_CONTRACTS_HEADER,
    DraftContractCapabilities,
)
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_operations.result_projection import hydrate_operation_result_server_now
from app.services.media_access_projection import (
    rehydrate_media_access,
    rehydrate_media_access_ephemeral,
)
from app.services.serializers import serialize_ai_message

_T = TypeVar("_T")

logger = logging.getLogger("app.api.ai")


def ai_facade_attr(name: str, default: _T) -> _T:
    """Resolve symbol through `app.api.ai` first so test patches on the facade propagate."""
    facade = sys.modules.get("app.api.ai")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return default


def build_ai_service(db: Session) -> AIApplicationService:
    service_cls = ai_facade_attr("AIApplicationService", AIApplicationService)
    return service_cls(db)


def commit_ai_session(db: Session) -> None:
    ai_facade_attr("commit_session", commit_session)(db)


def ai_utcnow() -> datetime:
    return ai_facade_attr("utcnow", utcnow)()


def apply_client_aware_headers(response: Response) -> None:
    ai_facade_attr("set_ai_client_aware_headers", set_ai_client_aware_headers)(response)


def rehydrate_ai_media(db: Session, *, family_id: str, payload: Any) -> Any:
    return ai_facade_attr("rehydrate_media_access", rehydrate_media_access)(
        db,
        family_id=family_id,
        payload=payload,
    )


def discard_transient_chat_history(db: Session, *, family_id: str, response: dict[str, Any]) -> None:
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


def finalize_chat_response(
    db: Session,
    response: Response,
    *,
    family_id: str,
    result: dict[str, Any],
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    commit_ai_session(db)
    apply_client_aware_headers(response)
    project_fn = ai_facade_attr("project_ai_chat_response", project_ai_chat_response)
    return rehydrate_ai_media(
        db,
        family_id=family_id,
        payload=project_fn(result, capabilities),
    )


def finalize_message_response(
    db: Session,
    response: Response,
    *,
    family_id: str,
    message: AIMessage,
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    commit_ai_session(db)
    apply_client_aware_headers(response)
    serialize_fn = ai_facade_attr("serialize_ai_message", serialize_ai_message)
    project_fn = ai_facade_attr("project_ai_message", project_ai_message)
    return rehydrate_ai_media(
        db,
        family_id=family_id,
        payload=project_fn(serialize_fn(message), capabilities),
    )


def project_and_hydrate_timeline_events(
    db: Session,
    *,
    family_id: str,
    events: list[Any],
    capabilities: DraftContractCapabilities,
) -> list[dict[str, Any]]:
    response_now = ai_utcnow()
    projected_events = [
        hydrate_operation_result_server_now(
            project_ai_timeline_event(event.to_dict(), capabilities),
            response_now,
        )
        for event in events
    ]
    if not projected_events:
        return []
    return rehydrate_ai_media(
        db,
        family_id=family_id,
        payload=projected_events,
    )


def encode_ai_sse_event(event: str, data: dict[str, Any], *, include_event_id: bool = False) -> str:
    encoded = jsonable_encoder(data)
    prefix = ""
    if include_event_id and isinstance(encoded, dict):
        nested = encoded.get("timeline_event") if isinstance(encoded.get("timeline_event"), dict) else None
        event_id = encoded.get("event_id") or (nested or {}).get("event_id")
        if isinstance(event_id, str) and event_id:
            prefix = f"id: {event_id}\n"
    return f"{prefix}event: {event}\ndata: {json.dumps(encoded, ensure_ascii=False)}\n\n"


def project_and_encode_sse_event(
    db_bind: Any,
    *,
    family_id: str,
    event: str,
    data: dict[str, Any],
    capabilities: DraftContractCapabilities,
    include_event_id: bool = False,
) -> str:
    if event == "_keepalive":
        return ": keepalive\n\n"
    projected_event, projected_data = project_ai_sse_event(
        event,
        data,
        viewer_capabilities=capabilities,
    )
    return encode_ai_sse_event(
        projected_event,
        rehydrate_media_access_ephemeral(db_bind, family_id=family_id, payload=projected_data),
        include_event_id=include_event_id,
    )


def ai_sse_response_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
        "Vary": AI_DRAFT_CONTRACTS_HEADER,
    }
