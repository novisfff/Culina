from __future__ import annotations

from app.ai.skills.base import SkillContext
from app.ai.workflows.orchestrator.state import OrchestratorRunState


def emit_visible_delta(context: SkillContext, state: OrchestratorRunState, delta: str) -> None:
    context.ensure_active()
    if context.stream_writer is None or not delta or (
        state.draft_created_this_call and not state.draft_routed_this_call
    ):
        return
    context.stream_writer(
        {
            "event": "message_delta",
            "data": {
                "message_id": state.message_id,
                "conversation_id": context.conversation_id,
                "run_id": context.run_id,
                "part_id": state.part_id,
                "delta": delta,
            },
        }
    )


def emit_reasoning_delta(
    context: SkillContext,
    state: OrchestratorRunState,
    *,
    part_id: str,
    delta: str,
) -> None:
    context.ensure_active()
    if context.stream_writer is None or not delta or not part_id:
        return
    context.stream_writer(
        {
            "event": "reasoning_delta",
            "data": {
                "message_id": state.message_id,
                "conversation_id": context.conversation_id,
                "run_id": context.run_id,
                "part_id": part_id,
                "delta": delta,
            },
        }
    )


def emit_reasoning_done(
    context: SkillContext,
    state: OrchestratorRunState,
    *,
    part_id: str,
    text: str,
    duration_ms: int | None,
) -> None:
    context.ensure_active()
    if context.stream_writer is None or not part_id or not text:
        return
    part: dict[str, object] = {
        "id": part_id,
        "type": "reasoning",
        "text": text,
        "status": "done",
    }
    if duration_ms is not None and duration_ms >= 0:
        part["duration_ms"] = int(duration_ms)
    context.stream_writer(
        {
            "event": "message_part",
            "data": {
                "message_id": state.message_id,
                "conversation_id": context.conversation_id,
                "run_id": context.run_id,
                "part": part,
            },
        }
    )
