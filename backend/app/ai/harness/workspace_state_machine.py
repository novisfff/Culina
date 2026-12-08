"""Workflow state machine & node lifecycle mixin for `WorkspaceHarnessRunner`.

ORM allowlist: strictly limited to `AI_HARNESS_ALLOWED_ORM_MODELS`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextvars import ContextVar
import logging
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.harness.workspace_state import (
    WorkspaceRunState,
    clear_suspended_run_state,
    persist_suspended_run_state,
)
from app.ai.observability.tracer import AIRunTracer
from app.ai.workflows.conversation_summary import maybe_compact_conversation_history
from app.models.domain import AIApprovalRequest, AIRunTraceSpan
from app.services.ai_contracts.run_status import (
    CANCELLED,
    COMPLETED,
    PENDING,
    RUNNING,
    TERMINAL_RUN_STATUSES,
    WAITING_APPROVAL,
    WAITING_INPUT,
)
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)
from app.services.serializers import serialize_ai_approval_request

logger = logging.getLogger("app.ai.harness.workspace_runner")
MAX_AGENT_ROUNDS = 30
_ACTIVE_STREAM_WRITER: ContextVar[Any | None] = ContextVar("_ai_harness_active_stream_writer", default=None)


class _WorkspaceStateMachineMixin:
    """Explicit transactional state machine driving initialize -> orchestrator -> interrupts -> finalize."""

    db: Session
    service: Any
    _execution: Any
    _direct_stream_sink: Any
    run_initializer: Any
    orchestrator_node: Any
    run_finalizer: Any

    def _run_transactional_node(
        self,
        node_fn: Callable[[WorkspaceRunState], dict[str, Any]],
        state: WorkspaceRunState,
    ) -> dict[str, Any]:
        if self._execution is None:
            return node_fn(state)
        try:
            self._execution.fence.check()
            result = node_fn(state)
            self.db.commit()
            return result
        except BaseException:
            self.db.rollback()
            raise

    def _iter_state_machine(
        self,
        *,
        initial_state: WorkspaceRunState,
        start_node: str,
        resume_payload: dict[str, Any] | None = None,
    ) -> Iterator[tuple[str, Any]]:
        """Execute the explicit workspace workflow state machine yielding `("updates", ...)` chunks."""
        state: dict[str, Any] = dict(initial_state)
        current_node = start_node
        pending_resume = resume_payload
        direct_sink = self._direct_stream_sink

        def _sink_writer(payload: Any) -> None:
            if direct_sink is None:
                return
            event, data = self._custom_stream_event(payload)
            if event:
                direct_sink(event, data)

        token = _ACTIVE_STREAM_WRITER.set(_sink_writer if direct_sink is not None else None)
        try:
            while True:
                if current_node == "initialize":
                    patch = self._run_transactional_node(self._initialize, state)  # type: ignore[arg-type]
                    state = {**state, **patch}
                    yield ("updates", {"initialize": patch})
                    current_node = "orchestrator"
                    continue

                if current_node == "orchestrator":
                    def _run_orchestrator(cur_state: WorkspaceRunState) -> dict[str, Any]:
                        step_patch = self._orchestrator_step(cur_state)
                        merged = {**cur_state, **step_patch}
                        routed_next = self._route_after_orchestrator(merged)  # type: ignore[arg-type]
                        if routed_next in {"approval_interrupt", "human_input_interrupt"}:
                            locked_run = lock_run_for_transition(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                            )
                            if cancellation_wins(self.db, run=locked_run, lock_request=False):
                                finalize_run_cancellation(self.db, run=locked_run)
                                step_patch = {**step_patch, "status": CANCELLED}
                            elif locked_run.status not in TERMINAL_RUN_STATUSES:
                                persist_suspended_run_state(
                                    self.db,
                                    family_id=str(cur_state["family_id"]),
                                    run_id=str(cur_state["run_id"]),
                                    state=merged,
                                    next_node=routed_next,
                                )
                        return step_patch

                    patch = self._run_transactional_node(_run_orchestrator, state)  # type: ignore[arg-type]
                    state = {**state, **patch}
                    yield ("updates", {"orchestrator": patch})
                    current_node = self._route_after_orchestrator(state)  # type: ignore[arg-type]
                    continue

                if current_node == "approval_interrupt":
                    pending, has_recorded = self._peek_approval_interrupt_target(state)  # type: ignore[arg-type]
                    if pending is None:
                        if has_recorded:
                            recorded_resume_payload = pending_resume
                            pending_resume = None

                            def _run_recorded(cur_state: WorkspaceRunState) -> dict[str, Any]:
                                # Enforce global lock order: Lease (fence) -> Run -> Conversation.
                                lock_run_for_transition(
                                    self.db,
                                    family_id=str(cur_state["family_id"]),
                                    run_id=str(cur_state["run_id"]),
                                )
                                pending_approval_id = str(cur_state.get("pending_approval_id") or "")
                                recorded_decision = self._pop_fast_approval_decision(cur_state, pending_approval_id)
                                if recorded_decision is None:
                                    raise LookupError("确认请求不存在")
                                tracer = self._tracer_for_state(cur_state)
                                tracer.record_event(
                                    "approval_resume",
                                    "recorded_approval_decision",
                                    payload={
                                        "pendingApprovalId": pending_approval_id,
                                        "decision": recorded_decision.get("decision"),
                                    },
                                )
                                return self._resume_recorded_approval_decision(
                                    cur_state,
                                    recorded_decision,
                                    list(cur_state.get("run_artifacts") or []),
                                    resume=recorded_resume_payload,
                                )

                            patch = self._run_transactional_node(_run_recorded, state)  # type: ignore[arg-type]
                            state = {**state, **patch}
                            yield ("updates", {"approval_interrupt": patch})
                            current_node = self._route_after_orchestrator(state)  # type: ignore[arg-type]
                            continue
                        raise LookupError("确认请求不存在")

                    if pending_resume is None:
                        def _pause_approval(cur_state: WorkspaceRunState) -> dict[str, Any]:
                            locked_run = lock_run_for_transition(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                            )
                            if cancellation_wins(self.db, run=locked_run, lock_request=False):
                                finalize_run_cancellation(self.db, run=locked_run)
                                return {"status": CANCELLED}
                            if locked_run.status in TERMINAL_RUN_STATUSES:
                                return {"status": locked_run.status}
                            tracer = self._tracer_for_state(cur_state)
                            tracer.record_event(
                                "approval_wait",
                                pending.approval_type,
                                status="waiting",
                                payload={
                                    "approvalId": pending.id,
                                    "draftId": pending.draft_id,
                                    "approvalType": pending.approval_type,
                                },
                            )
                            persist_suspended_run_state(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                                state=dict(cur_state),
                                next_node="approval_interrupt",
                            )
                            return {"__interrupt__": (self._approval_interrupt_payload(pending),)}

                        interrupt_update = self._run_transactional_node(_pause_approval, state)  # type: ignore[arg-type]
                        yield ("updates", interrupt_update)
                        return

                    payload_to_apply = pending_resume
                    pending_resume = None

                    def _apply_approval(cur_state: WorkspaceRunState) -> dict[str, Any]:
                        tracer = self._tracer_for_state(cur_state)
                        tracer.record_event(
                            "approval_resume",
                            pending.approval_type,
                            payload={
                                "approvalId": pending.id,
                                "resumeKeys": sorted(payload_to_apply.keys())
                                if isinstance(payload_to_apply, dict)
                                else [],
                            },
                        )
                        return self._resume_pending_approval(
                            cur_state,
                            pending,
                            payload_to_apply,
                            list(cur_state.get("run_artifacts") or []),
                        )

                    patch = self._run_transactional_node(_apply_approval, state)  # type: ignore[arg-type]
                    state = {**state, **patch}
                    yield ("updates", {"approval_interrupt": patch})
                    current_node = self._route_after_orchestrator(state)  # type: ignore[arg-type]
                    continue

                if current_node == "human_input_interrupt":
                    pending_input = (
                        state.get("pending_human_input")
                        if isinstance(state.get("pending_human_input"), dict)
                        else {}
                    )
                    if not pending_input or not pending_input.get("id"):
                        raise LookupError("用户补充信息请求不存在或已结束")

                    if pending_resume is None:
                        def _pause_human_input(cur_state: WorkspaceRunState) -> dict[str, Any]:
                            locked_run = lock_run_for_transition(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                            )
                            if cancellation_wins(self.db, run=locked_run, lock_request=False):
                                finalize_run_cancellation(self.db, run=locked_run)
                                return {"status": CANCELLED}
                            if locked_run.status in TERMINAL_RUN_STATUSES:
                                return {"status": locked_run.status}
                            tracer = self._tracer_for_state(cur_state)
                            tracer.record_event(
                                "human_input_wait",
                                str(pending_input.get("id") or "human_input"),
                                status="waiting",
                                payload={
                                    "requestId": pending_input.get("id"),
                                    "question": pending_input.get("question"),
                                },
                            )
                            persist_suspended_run_state(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                                state=dict(cur_state),
                                next_node="human_input_interrupt",
                            )
                            return {"__interrupt__": (self._human_input_interrupt_payload(cur_state, pending_input),)}

                        interrupt_update = self._run_transactional_node(_pause_human_input, state)  # type: ignore[arg-type]
                        yield ("updates", interrupt_update)
                        return

                    payload_to_apply = pending_resume
                    pending_resume = None

                    def _apply_human_input(cur_state: WorkspaceRunState) -> dict[str, Any]:
                        tracer = self._tracer_for_state(cur_state)
                        tracer.record_event(
                            "human_input_resume",
                            str(pending_input.get("id") or "human_input"),
                            payload={
                                "requestId": pending_input.get("id"),
                                "resumeKeys": sorted(payload_to_apply.keys())
                                if isinstance(payload_to_apply, dict)
                                else [],
                            },
                        )
                        return self._resume_pending_human_input(
                            cur_state,
                            pending_input,
                            payload_to_apply,
                            list(cur_state.get("run_artifacts") or []),
                        )

                    patch = self._run_transactional_node(_apply_human_input, state)  # type: ignore[arg-type]
                    state = {**state, **patch}
                    yield ("updates", {"human_input_interrupt": patch})
                    current_node = self._route_after_orchestrator(state)  # type: ignore[arg-type]
                    continue

                if current_node == "finalize":
                    def _run_finalize(cur_state: WorkspaceRunState) -> dict[str, Any]:
                        final_patch = self._finalize(cur_state)
                        if final_patch.get("status") == CANCELLED:
                            clear_suspended_run_state(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                                clear_workflow_state=True,
                            )
                        else:
                            merged_final = {**cur_state, **final_patch}
                            persist_suspended_run_state(
                                self.db,
                                family_id=str(cur_state["family_id"]),
                                run_id=str(cur_state["run_id"]),
                                state=merged_final,
                                next_node=None,
                            )
                        return final_patch

                    patch = self._run_transactional_node(_run_finalize, state)  # type: ignore[arg-type]
                    state = {**state, **patch}
                    if patch.get("status") == COMPLETED and state.get("quick_task") != "cooking_assistant":
                        self._maybe_compact_conversation_after_finalize(state)  # type: ignore[arg-type]
                    yield ("updates", {"finalize": patch})
                    return

                raise RuntimeError(f"Unsupported workflow node: {current_node}")
        finally:
            _ACTIVE_STREAM_WRITER.reset(token)

    def _run_state_machine_sync(
        self,
        *,
        initial_state: WorkspaceRunState,
        start_node: str,
        resume_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        final_state: dict[str, Any] = dict(initial_state)
        for _mode, update in self._iter_state_machine(
            initial_state=initial_state,
            start_node=start_node,
            resume_payload=resume_payload,
        ):
            if isinstance(update, dict):
                for key, value in update.items():
                    if key != "__interrupt__" and isinstance(value, dict):
                        final_state = {**final_state, **value}
        return final_state

    def _peek_approval_interrupt_target(
        self,
        state: WorkspaceRunState,
    ) -> tuple[AIApprovalRequest | None, bool]:
        """Read-only probe for pending approval or recorded fast decision (no mutations outside tx)."""
        pending_approval_id = str(state.get("pending_approval_id") or "")
        pending = None
        if pending_approval_id:
            pending = self.db.scalar(
                select(AIApprovalRequest).where(
                    AIApprovalRequest.id == pending_approval_id,
                    AIApprovalRequest.family_id == state["family_id"],
                    AIApprovalRequest.conversation_id == state["conversation_id"],
                    AIApprovalRequest.run_id == state["run_id"],
                    AIApprovalRequest.status == PENDING,
                )
            )
        if pending is None:
            pending = self.db.scalar(
                select(AIApprovalRequest)
                .where(
                    AIApprovalRequest.family_id == state["family_id"],
                    AIApprovalRequest.conversation_id == state["conversation_id"],
                    AIApprovalRequest.run_id == state["run_id"],
                    AIApprovalRequest.status == PENDING,
                )
                .order_by(AIApprovalRequest.created_at.asc(), AIApprovalRequest.id.asc())
            )
        if pending is not None:
            return pending, False
        return None, self._has_fast_approval_decision(state, pending_approval_id)

    @staticmethod
    def _merge_resumed_state(
        snapshot_values: dict[str, Any],
        *,
        generation_contracts: frozenset[str] | set[str] | list[str] | None,
    ) -> WorkspaceRunState:
        return {
            **snapshot_values,  # type: ignore[misc]
            "generation_contracts": sorted(frozenset(generation_contracts or ())),
        }

    def _initialize(self, state: WorkspaceRunState) -> dict[str, Any]:
        return self.run_initializer.initialize(state)

    def _orchestrator_step(self, state: WorkspaceRunState) -> dict[str, Any]:
        return self.orchestrator_node.run(state)

    def _tracer_for_state(self, state: WorkspaceRunState) -> AIRunTracer:
        trace_id = self.db.scalar(
            select(AIRunTraceSpan.trace_id)
            .where(AIRunTraceSpan.run_id == state["run_id"], AIRunTraceSpan.family_id == state["family_id"])
            .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
            .limit(1)
        )
        return AIRunTracer(
            db=self.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state.get("conversation_id"),
            user_id=state.get("user_id"),
            trace_id=trace_id,
        )

    def _finalize(self, state: WorkspaceRunState) -> dict[str, Any]:
        return self.run_finalizer.finalize(state)

    def _maybe_compact_conversation_after_finalize(self, state: WorkspaceRunState) -> None:
        family_id = str(state.get("family_id") or "")
        conversation_id = str(state.get("conversation_id") or "")
        if not family_id or not conversation_id:
            return
        db_bind = self.db.get_bind()
        compact_db = Session(
            bind=db_bind,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )
        try:
            compacted = maybe_compact_conversation_history(
                compact_db,
                family_id=family_id,
                conversation_id=conversation_id,
                provider_factory=getattr(self.service, "provider_factory", None),
                allow_primary_fallback=False,
                release_db_before_llm=True,
            )
            if compacted is not None:
                compact_db.commit()
            elif compact_db.in_transaction():
                compact_db.rollback()
        except Exception:
            if compact_db.in_transaction():
                compact_db.rollback()
            logger.warning(
                "Cross-turn conversation summary compaction skipped after finalize conversation_id=%s family_id=%s",
                conversation_id,
                family_id,
                exc_info=True,
            )
        finally:
            compact_db.close()

    def _route_after_orchestrator(self, state: WorkspaceRunState) -> str:
        if state.get("status") == RUNNING:
            if int(state.get("agent_rounds") or 0) >= MAX_AGENT_ROUNDS:
                return "finalize"
            return "orchestrator"
        if state.get("status") == WAITING_APPROVAL:
            return "approval_interrupt"
        if state.get("status") == WAITING_INPUT:
            return "human_input_interrupt"
        return "finalize"

    def _approval_interrupt_payload(self, approval: AIApprovalRequest) -> dict[str, Any]:
        return {
            "type": "approval_required",
            "conversationId": approval.conversation_id,
            "runId": approval.run_id,
            "approvalId": approval.id,
            "draftId": approval.draft_id,
            "draftVersion": approval.draft_version,
            "approval": jsonable_encoder(serialize_ai_approval_request(approval)),
        }

    def _human_input_interrupt_payload(self, state: WorkspaceRunState, request: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "human_input_required",
            "conversationId": state["conversation_id"],
            "runId": state["run_id"],
            "requestId": request.get("id"),
            "request": jsonable_encoder(request),
        }
