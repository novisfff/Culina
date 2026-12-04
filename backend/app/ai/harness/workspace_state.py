"""Durable workflow run state persisted on `AIAgentRun.execution_state` (PR-H1-06).

Stores run-scoped JSON state atomically in `AIAgentRun.execution_state`
alongside `ai_run_tape_entries` with strict allowlist-only AI ORM access.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import AIAgentRun


class WorkspaceRunState(TypedDict, total=False):
    family_id: str
    user_id: str
    conversation_id: str
    message: str
    current_message_attachments: list[dict[str, Any]]
    generation_contracts: list[str]
    client_message_id: str | None
    client_run_id: str | None
    quick_task: str | None
    thinking_tier: str
    subject: dict[str, Any]
    orchestrator_profile: dict[str, Any]
    run_id: str
    user_message_id: str
    assistant_message_id: str
    run_artifacts: list[dict[str, Any]]
    injected_skill_keys: list[str]
    injection_history: list[dict[str, Any]]
    agent_rounds: int
    pending_human_input: dict[str, Any]
    pending_approval_id: str
    last_human_input_result: dict[str, Any]
    status: str
    error: str | None
    last_decision: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SuspendedRunSnapshot:
    """Run-scoped suspended workflow state snapshot loaded from `AIAgentRun.execution_state`."""

    values: dict[str, Any]
    next: tuple[str, ...]
    run_id: str = ""


_WORKFLOW_STATE_KEY = "workflowState"
_NEXT_NODE_KEY = "nextNode"


def snapshot_from_run(run: AIAgentRun | None) -> SuspendedRunSnapshot:
    if run is None:
        return SuspendedRunSnapshot(values={}, next=(), run_id="")
    exec_state = run.execution_state if isinstance(run.execution_state, dict) else {}
    workflow_state = exec_state.get(_WORKFLOW_STATE_KEY)
    next_node = exec_state.get(_NEXT_NODE_KEY)
    values = dict(workflow_state) if isinstance(workflow_state, dict) else {}
    next_tuple = (str(next_node),) if isinstance(next_node, str) and next_node.strip() else ()
    return SuspendedRunSnapshot(values=values, next=next_tuple, run_id=str(run.id))


def load_suspended_run_state(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    run_id: str | None = None,
) -> SuspendedRunSnapshot:
    """Load persisted workflow state for a run (or latest suspended run in conversation)."""
    if run_id:
        run = db.scalar(
            select(AIAgentRun)
            .where(
                AIAgentRun.id == run_id,
                AIAgentRun.family_id == family_id,
                AIAgentRun.conversation_id == conversation_id,
            )
            .execution_options(populate_existing=True)
        )
        return snapshot_from_run(run)

    # Prefer the most recent waiting/running run in this conversation.
    candidates = list(
        db.scalars(
            select(AIAgentRun)
            .where(
                AIAgentRun.family_id == family_id,
                AIAgentRun.conversation_id == conversation_id,
            )
            .order_by(AIAgentRun.created_at.desc(), AIAgentRun.id.desc())
            .limit(10)
            .execution_options(populate_existing=True)
        )
    )
    for run in candidates:
        snap = snapshot_from_run(run)
        if snap.values and snap.next:
            return snap
    for run in candidates:
        snap = snapshot_from_run(run)
        if snap.values:
            return snap
    return SuspendedRunSnapshot(values={}, next=(), run_id="")


def find_suspended_run_id_for_conversation(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
) -> str | None:
    """Locate the latest suspended run id without hydrating `AIAgentRun` into the Session identity map."""
    rows = db.execute(
        select(AIAgentRun.id, AIAgentRun.execution_state)
        .where(
            AIAgentRun.family_id == family_id,
            AIAgentRun.conversation_id == conversation_id,
        )
        .order_by(AIAgentRun.created_at.desc(), AIAgentRun.id.desc())
        .limit(10)
    ).all()
    for run_id, raw_state in rows:
        exec_state = raw_state if isinstance(raw_state, dict) else {}
        workflow_state = exec_state.get(_WORKFLOW_STATE_KEY)
        next_node = exec_state.get(_NEXT_NODE_KEY)
        if isinstance(workflow_state, dict) and workflow_state and isinstance(next_node, str) and next_node.strip():
            return str(run_id)
    return None


def _flush_dirty_run(db: Session, run_id: str) -> None:
    if any(isinstance(obj, AIAgentRun) and obj.id == run_id for obj in db.dirty):
        db.flush()


def persist_suspended_run_state(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    state: dict[str, Any],
    next_node: str | None,
) -> None:
    """Merge workflow state & nextNode into locked `AIAgentRun.execution_state`."""
    _flush_dirty_run(db, run_id)
    run = db.scalar(
        select(AIAgentRun)
        .where(
            AIAgentRun.id == run_id,
            AIAgentRun.family_id == family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        return
    exec_state = dict(run.execution_state or {})
    exec_state[_WORKFLOW_STATE_KEY] = jsonable_encoder(dict(state))
    if next_node:
        exec_state[_NEXT_NODE_KEY] = str(next_node)
    else:
        exec_state.pop(_NEXT_NODE_KEY, None)
    run.execution_state = exec_state
    db.flush()


def clear_suspended_run_state(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    clear_workflow_state: bool = False,
) -> None:
    """Clear `nextNode` (and optionally `workflowState`) on locked `AIAgentRun.execution_state`."""
    _flush_dirty_run(db, run_id)
    run = db.scalar(
        select(AIAgentRun)
        .where(
            AIAgentRun.id == run_id,
            AIAgentRun.family_id == family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        return
    exec_state = dict(run.execution_state or {})
    exec_state.pop(_NEXT_NODE_KEY, None)
    if clear_workflow_state:
        exec_state.pop(_WORKFLOW_STATE_KEY, None)
    run.execution_state = exec_state
    db.flush()
