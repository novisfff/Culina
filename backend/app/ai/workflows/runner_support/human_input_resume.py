from __future__ import annotations

from typing import Any

from app.ai.harness.workspace_state import WorkspaceRunState as WorkspaceGraphState
from app.services.ai_contracts.human_input import (
    cancelled_human_input_request_parts,
    completed_human_input_request_parts,
    human_input_answer_summary,
    human_input_conversation_context,
    human_input_message_metadata,
    human_input_response_payload,
    human_input_result_artifact,
    human_input_resume_payload_hash,
    validate_human_input_selection,
)


def human_input_resume_state_patch(
    *,
    state: WorkspaceGraphState,
    run_artifacts: list[dict[str, Any]],
    result_artifact: dict[str, Any],
) -> dict[str, Any]:
    return {
        "status": "running",
        "run_artifacts": [*run_artifacts, result_artifact],
        "pending_human_input": {},
        "pending_approval_id": "",
        "last_human_input_result": result_artifact,
        "injected_skill_keys": list(state.get("injected_skill_keys") or []),
        "injection_history": list(state.get("injection_history") or []),
    }


__all__ = [
    "cancelled_human_input_request_parts",
    "completed_human_input_request_parts",
    "human_input_answer_summary",
    "human_input_conversation_context",
    "human_input_message_metadata",
    "human_input_response_payload",
    "human_input_result_artifact",
    "human_input_resume_payload_hash",
    "human_input_resume_state_patch",
    "validate_human_input_selection",
]
