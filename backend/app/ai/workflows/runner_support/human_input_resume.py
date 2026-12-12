from __future__ import annotations

from typing import Any

from app.ai.harness.workspace_state import WorkspaceRunState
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


def effective_intent_message_for_run(
    base_message: Any,
    run_artifacts: Any,
) -> str:
    """Combine the turn's initial user message with same-run completed human_input answers.

    Strictly reads only `run_artifacts` belonging to the active run (never prior-run
    `task_state.lastHumanInputResult`). Returns `str(base_message or "")` verbatim
    when no completed same-run human input answer is present.
    """
    raw_base = str(base_message or "")
    if not isinstance(run_artifacts, list) or not run_artifacts:
        return raw_base
    answer_parts: list[str] = []
    for artifact in run_artifacts:
        if not isinstance(artifact, dict):
            continue
        if artifact.get("type") != "human.input_result" or artifact.get("status") != "completed":
            continue
        payload = artifact.get("payload")
        if not isinstance(payload, dict):
            continue
        selected = payload.get("selectedOptionIds")
        has_selected = isinstance(selected, list) and any(str(item).strip() for item in selected)
        raw_text = str(payload.get("text") or "").strip()
        if not has_selected and not raw_text:
            continue
        summary = str(payload.get("summary") or "").strip()
        if summary and summary not in answer_parts:
            answer_parts.append(summary)
        if raw_text and raw_text not in summary and raw_text not in answer_parts:
            answer_parts.append(raw_text)
    if not answer_parts:
        return raw_base
    if not raw_base.strip():
        return "\n".join(answer_parts)
    return "\n".join([raw_base, *answer_parts])


def human_input_resume_state_patch(
    *,
    state: WorkspaceRunState,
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
    "effective_intent_message_for_run",
    "human_input_answer_summary",
    "human_input_conversation_context",
    "human_input_message_metadata",
    "human_input_response_payload",
    "human_input_result_artifact",
    "human_input_resume_payload_hash",
    "human_input_resume_state_patch",
    "validate_human_input_selection",
]
