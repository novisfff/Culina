"""Composite FastAPI router & compatibility facade for Culina AI endpoints.

Domain sub-routers:
- `app.api.ai_conversations`: conversations, messages, timeline replay/SSE, card actions
- `app.api.ai_runs_stream`: chat, run streaming, cancel/steer/retry/regenerate, recipe draft
- `app.api.ai_approvals`: pending approvals, approval decisions, human input, changeset revert
- `app.api.ai_observability`: status, registry, quality metrics, run events, traces, LLM exchanges
"""

from __future__ import annotations

import logging

from fastapi import APIRouter

from app.ai.workspace_service import AIApplicationService
from app.api.ai_approvals import (
    decide_ai_approval,
    list_pending_ai_approvals,
    respond_ai_human_input,
    revert_ai_changeset,
    router as ai_approvals_router,
    stream_ai_approval_decision,
    stream_ai_human_input_response,
)
from app.api.ai_common import discard_transient_chat_history as _discard_transient_chat_history
from app.api.ai_contracts import (
    get_ai_draft_contract_capabilities,
    set_ai_client_aware_headers,
)
from app.api.ai_conversations import (
    create_ai_inventory_operation_draft,
    delete_ai_conversation,
    list_ai_conversations,
    list_ai_messages,
    list_ai_timeline_events,
    record_ai_recommendation_selection,
    router as ai_conversations_router,
    stream_ai_timeline_events,
    update_ai_conversation_thinking_tier,
    update_ai_conversation_visibility,
)
from app.api.ai_observability import (
    _serialize_orchestrator_profile,
    get_ai_quality_metrics,
    get_ai_registry,
    get_ai_run_llm_exchange,
    get_ai_run_trace,
    get_ai_run_trace_otel,
    get_ai_run_trace_tree,
    get_ai_status,
    list_ai_run_events,
    list_ai_run_llm_exchanges,
    router as ai_observability_router,
)
from app.api.ai_runs_stream import (
    cancel_ai_run,
    chat_ai,
    generate_recipe_draft,
    get_ai_run_cancellation,
    regenerate_ai_message_part,
    retry_ai_run,
    router as ai_runs_stream_router,
    steer_ai_run,
    stream_chat_ai,
    stream_retry_ai_run,
)
from app.core.utils import utcnow
from app.db.transactions import commit_session
from app.services.ai_client_projection import (
    project_ai_chat_response,
    project_ai_conversation,
    project_ai_decision_response,
    project_ai_message,
    project_ai_run_event,
    project_ai_sse_event,
    project_ai_timeline_event,
)
from app.services.ai_contracts.access import (
    require_ai_conversation_access,
    require_ai_run_access,
)
from app.services.ai_contracts.draft_contracts import DraftContractCapabilities
from app.services.media_access_projection import rehydrate_media_access
from app.services.serializers import serialize_ai_message

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ai"])
router.include_router(ai_observability_router)
router.include_router(ai_conversations_router)
router.include_router(ai_runs_stream_router)
router.include_router(ai_approvals_router)

__all__ = [
    "AIApplicationService",
    "DraftContractCapabilities",
    "_discard_transient_chat_history",
    "_serialize_orchestrator_profile",
    "cancel_ai_run",
    "chat_ai",
    "commit_session",
    "create_ai_inventory_operation_draft",
    "decide_ai_approval",
    "delete_ai_conversation",
    "generate_recipe_draft",
    "get_ai_draft_contract_capabilities",
    "get_ai_quality_metrics",
    "get_ai_registry",
    "get_ai_run_cancellation",
    "get_ai_run_llm_exchange",
    "get_ai_run_trace",
    "get_ai_run_trace_otel",
    "get_ai_run_trace_tree",
    "get_ai_status",
    "list_ai_conversations",
    "list_ai_messages",
    "list_ai_run_events",
    "list_ai_run_llm_exchanges",
    "list_ai_timeline_events",
    "list_pending_ai_approvals",
    "project_ai_chat_response",
    "project_ai_conversation",
    "project_ai_decision_response",
    "project_ai_message",
    "project_ai_run_event",
    "project_ai_sse_event",
    "project_ai_timeline_event",
    "record_ai_recommendation_selection",
    "regenerate_ai_message_part",
    "rehydrate_media_access",
    "require_ai_conversation_access",
    "require_ai_run_access",
    "respond_ai_human_input",
    "retry_ai_run",
    "revert_ai_changeset",
    "router",
    "serialize_ai_message",
    "set_ai_client_aware_headers",
    "steer_ai_run",
    "stream_ai_approval_decision",
    "stream_ai_human_input_response",
    "stream_ai_timeline_events",
    "stream_chat_ai",
    "stream_retry_ai_run",
    "update_ai_conversation_thinking_tier",
    "update_ai_conversation_visibility",
    "utcnow",
]
