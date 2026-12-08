"""Approval & human-input resume mixin for `WorkspaceHarnessRunner`.

ORM allowlist: strictly limited to `AI_HARNESS_ALLOWED_ORM_MODELS`.
"""

from __future__ import annotations

from collections.abc import Iterator
import logging
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.harness.tape import (
    append_tape_entry,
    find_unmatched_assistant_tool_calls,
    load_run_tape_snapshots,
)
from app.ai.harness.workspace_state import (
    WorkspaceRunState,
    load_suspended_run_state,
)
from app.ai.workflows.conversations import require_conversation
from app.ai.workflows.runner_support.approval_resume import (
    approval_resume_draft_id,
    continuation_artifact,
    continuation_from_metadata,
)
from app.ai.workflows.runner_support.human_input_resume_claim import current_stream_resume_claim
from app.ai.workflows.runner_support.run_summary import record_approval_outcome_summary
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AITaskDraft,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.run_status import (
    CANCELLED,
    COMPLETED,
    FAILED,
    PENDING,
    RUNNING,
    WAITING_APPROVAL,
)
from app.services.ai_contracts.status import is_operation_completed
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)
from app.services.ai_operations.run_steer import drop_unconsumed_steers_for_run
from app.services.ai_timeline import AITimelineService

logger = logging.getLogger("app.ai.harness.workspace_runner")


class _WorkspaceResumeMixin:
    """Fast-path approval decisions, approval resume streaming, and human-input resume flows."""

    db: Session
    service: Any
    timeline_service: AITimelineService
    approval_resume_preparer: Any
    human_input_resume_preparer: Any
    approval_resume_handler: Any
    human_input_resume_handler: Any

    def apply_approval_decision_fast(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        decision: str,
        draft_version: int,
        values: dict[str, Any],
        comment: str | None = None,
        changeset_version: int | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        require_conversation(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        _ = frozenset(generation_contracts or ())
        pending_approval = self.db.scalar(
            select(AIApprovalRequest).where(
                AIApprovalRequest.id == approval_id,
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
            )
        )
        locked_run: AIAgentRun | None = None
        if pending_approval is not None and pending_approval.run_id:
            locked_run = lock_run_for_transition(
                self.db,
                family_id=family_id,
                run_id=str(pending_approval.run_id),
            )
            if current_stream_resume_claim(locked_run) is not None:
                raise AIConflictError("这次确认任务正在处理中，请稍后刷新")
        result = self.service._apply_approval_decision(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            changeset_version=changeset_version,
            values=values,
            comment=comment,
        )
        serialized = jsonable_encoder(result)
        approval = serialized.get("approval") if isinstance(serialized.get("approval"), dict) else {}
        draft = serialized.get("draft") if isinstance(serialized.get("draft"), dict) else {}
        operation = serialized.get("operation") if isinstance(serialized.get("operation"), dict) else None
        next_status = COMPLETED
        if approval.get("status") == PENDING:
            next_status = WAITING_APPROVAL
        elif operation is not None and not is_operation_completed(operation.get("status")):
            next_status = FAILED
        elif decision == "rejected" or self._approval_requires_orchestrator_resume(serialized):
            next_status = RUNNING
        run_id = str(approval.get("run_id") or "")
        if run_id:
            run = (
                locked_run
                if locked_run is not None and locked_run.id == run_id
                else lock_run_for_transition(
                    self.db,
                    family_id=family_id,
                    run_id=run_id,
                )
            )
            if serialized.get("suppress_continuation") or cancellation_wins(
                self.db,
                run=run,
                lock_request=False,
            ):
                finalize_run_cancellation(self.db, run=run)
                next_status = CANCELLED
            else:
                run.status = next_status
                if approval.get("status") != PENDING:
                    _, unmatched_calls = find_unmatched_assistant_tool_calls(
                        load_run_tape_snapshots(
                            self.db,
                            family_id=family_id,
                            run_id=run_id,
                        )
                    )
                    if not unmatched_calls:
                        from app.ai.workflows.runner_support.approval_resume_handler import (
                            build_approval_outcome_tape_content,
                        )

                        append_tape_entry(
                            self.db,
                            family_id=family_id,
                            run_id=run_id,
                            conversation_id=conversation_id,
                            step_index=int((run.execution_state or {}).get("currentStepIndex") or 0),
                            entry_type="approval_outcome",
                            role="user",
                            content_json=build_approval_outcome_tape_content(
                                serialized,
                                decision_override=str(approval.get("decision") or approval.get("status") or decision),
                                approval_id_override=approval_id,
                            ),
                        )
                if next_status in {COMPLETED, FAILED}:
                    exec_state = dict(run.execution_state or {})
                    exec_state.pop("nextNode", None)
                    run.execution_state = exec_state
                    drop_unconsumed_steers_for_run(
                        self.db,
                        family_id=family_id,
                        run_id=run_id,
                    )
            run.context_summary = record_approval_outcome_summary(
                dict(run.context_summary or {}),
                approval_status=str(approval.get("status") or decision),
                draft_type=str(draft.get("draft_type") or ""),
            )
        conversation = self.db.scalar(
            select(AIConversation)
            .where(
                AIConversation.id == conversation_id,
                AIConversation.family_id == family_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if conversation is not None:
            conversation.last_run_status = next_status
            context = dict(conversation.context or {})
            fast_decisions = context.get("fastApprovalDecisions") if isinstance(context.get("fastApprovalDecisions"), dict) else {}
            context["fastApprovalDecisions"] = {**fast_decisions, approval_id: serialized}
            conversation.context = self._json_record(context)
        message_id = str(approval.get("message_id") or "")
        message = self.db.get(AIMessage, message_id) if message_id else None
        if message is not None and next_status not in {CANCELLED}:
            if next_status in {COMPLETED, FAILED}:
                self.timeline_service.terminal(
                    family_id=message.family_id,
                    conversation_id=message.conversation_id,
                    message_id=message.id,
                    run_id=message.run_id,
                    status=next_status,
                    created_by=user_id,
                )
            else:
                self.timeline_service.update_message_status(
                    family_id=message.family_id,
                    conversation_id=message.conversation_id,
                    message_id=message.id,
                    run_id=message.run_id,
                    status=next_status,
                    created_by=user_id,
                )
        self.db.flush()
        return serialized

    def resume_human_input(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        request_id: str,
        selected_option_ids: list[str],
        text: str | None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        prepared = self.human_input_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=selected_option_ids,
            text=text,
            stream=False,
        )
        contracts = sorted(frozenset(generation_contracts or ()))
        with self._execution_scope(
            family_id=family_id,
            run_id=prepared.run_id,
            resume_token=prepared.resume_payload.get("_resumeClaimToken"),
        ):
            self._bind_provider_for_run(family_id=family_id, run_id=prepared.run_id)
            snapshot = load_suspended_run_state(
                self.db,
                family_id=family_id,
                conversation_id=conversation_id,
                run_id=prepared.run_id,
            )
            if not snapshot.values or not snapshot.next:
                raise AIConflictError("确认请求缺少可恢复的运行状态，请重新生成草稿")
            resumed_state = self._merge_resumed_state(
                snapshot.values,
                generation_contracts=contracts,
            )
            output = self._run_state_machine_sync(
                initial_state=resumed_state,
                start_node=snapshot.next[0],
                resume_payload=prepared.resume_payload,
            )
            run_id = str(output.get("run_id") or prepared.run_id)
            return self._chat_response(conversation_id, run_id)

    def stream_resume_human_input(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        request_id: str,
        selected_option_ids: list[str],
        text: str | None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        prepared = self.human_input_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=selected_option_ids,
            text=text,
            stream=True,
        )
        run_id = prepared.run_id
        contracts = frozenset(generation_contracts or ())
        seen_event_ids: set[str] = set()
        emitted_human_input_part_ids: set[str] = set()

        def emit_human_input_response_part(runner: Any) -> Iterator[tuple[str, dict[str, Any]]]:
            for data in runner._human_input_response_message_parts(
                family_id=family_id,
                conversation_id=conversation_id,
                run_id=run_id,
                request_id=request_id,
            ):
                part = data.get("part") if isinstance(data.get("part"), dict) else {}
                part_id = str(part.get("id") or "")
                if not part_id or part_id in emitted_human_input_part_ids:
                    continue
                emitted_human_input_part_ids.add(part_id)
                yield ("message_part", data)

        def handle_update_extra(runner: Any) -> Iterator[tuple[str, dict[str, Any]]]:
            yield from emit_human_input_response_part(runner)

        yield from self._resume_graph_stream(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            resume_payload=prepared.resume_payload,
            run_id=run_id,
            flow="human_input_resume",
            seen_event_ids=seen_event_ids,
            generation_contracts=contracts,
            handle_update_extra=handle_update_extra,
            require_run_id=True,
        )

    def stream_resume_approval(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        decision: str,
        draft_version: int,
        values: dict[str, Any],
        comment: str | None = None,
        changeset_version: int | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        prepared = self.approval_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            changeset_version=changeset_version,
            values=values,
            comment=comment,
            stream=True,
        )
        run_id = prepared.run_id
        contracts = frozenset(generation_contracts or ())
        seen_event_ids: set[str] = set()
        emitted_result_part_ids: set[str] = set()

        def emit_approval_result_parts(runner: Any) -> Iterator[tuple[str, dict[str, Any]]]:
            for data in runner._approval_decision_message_parts(
                family_id=family_id,
                conversation_id=conversation_id,
                approval_id=approval_id,
            ):
                part = data.get("part") if isinstance(data.get("part"), dict) else {}
                part_id = str(part.get("id") or "")
                if not part_id or part_id in emitted_result_part_ids:
                    continue
                emitted_result_part_ids.add(part_id)
                yield ("message_part", data)

        yield from self._resume_graph_stream(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            resume_payload=prepared.resume_payload,
            run_id=run_id,
            flow="approval_resume",
            seen_event_ids=seen_event_ids,
            generation_contracts=contracts,
            before_graph=emit_approval_result_parts,
            handle_update_extra=emit_approval_result_parts,
        )

    def _approval_decision_message_parts(
        self,
        *,
        family_id: str,
        conversation_id: str,
        approval_id: str,
    ) -> list[dict[str, Any]]:
        approval = self.db.scalar(
            select(AIApprovalRequest).where(
                AIApprovalRequest.id == approval_id,
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
            )
        )
        if approval is None or not approval.message_id:
            return []
        message = self.db.get(AIMessage, approval.message_id)
        if message is None:
            return []
        expected_card_id = f"operation-result:{approval.id}"
        events: list[dict[str, Any]] = []
        for part in message.parts or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "approval_request":
                part_approval = part.get("approval") if isinstance(part.get("approval"), dict) else {}
                if str(part_approval.get("id") or "") == approval.id and part_approval.get("status") != "pending":
                    events.append(
                        {
                            "message_id": message.id,
                            "conversation_id": conversation_id,
                            "run_id": approval.run_id or message.run_id,
                            "part": jsonable_encoder(part),
                        }
                    )
                continue
            if part.get("type") != "result_card":
                continue
            card = part.get("card") if isinstance(part.get("card"), dict) else {}
            data = card.get("data") if isinstance(card.get("data"), dict) else {}
            card_approval_id = data.get("approvalId") or data.get("approval_id")
            if str(card.get("id") or "") != expected_card_id and str(card_approval_id or "") != approval.id:
                continue
            events.append(
                {
                    "message_id": message.id,
                    "conversation_id": conversation_id,
                    "run_id": approval.run_id or message.run_id,
                    "part": jsonable_encoder(part),
                }
            )
        return events

    def _human_input_response_message_parts(
        self,
        *,
        family_id: str,
        conversation_id: str,
        run_id: str,
        request_id: str,
    ) -> list[dict[str, Any]]:
        message = self.db.scalar(
            select(AIMessage)
            .where(
                AIMessage.family_id == family_id,
                AIMessage.conversation_id == conversation_id,
                AIMessage.run_id == run_id,
                AIMessage.role == "assistant",
            )
            .order_by(AIMessage.timeline_position.asc(), AIMessage.id.asc())
            .execution_options(populate_existing=True)
        )
        if message is None:
            return []
        events: list[dict[str, Any]] = []
        for part in message.parts or []:
            if not isinstance(part, dict) or part.get("type") != "human_input_request":
                continue
            request_data = part.get("request") if isinstance(part.get("request"), dict) else {}
            if str(request_data.get("id") or "") != request_id:
                continue
            if str(part.get("status") or "pending").lower() == "pending":
                continue
            events.append(
                {
                    "message_id": message.id,
                    "conversation_id": conversation_id,
                    "run_id": run_id,
                    "part": jsonable_encoder(part),
                }
            )
        return events

    def _resume_pending_human_input(
        self,
        state: WorkspaceRunState,
        pending: dict[str, Any],
        resume: Any,
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.human_input_resume_handler.resume(
            state=state,
            pending=pending,
            resume=resume,
            run_artifacts=run_artifacts,
        )

    def _resume_pending_approval(
        self,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        resume: Any,
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.approval_resume_handler.resume(
            state=state,
            pending=pending,
            resume=resume,
            run_artifacts=run_artifacts,
        )

    def _resume_recorded_approval_decision(
        self,
        state: WorkspaceRunState,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        *,
        resume: Any = None,
    ) -> dict[str, Any]:
        return self.approval_resume_handler.resume_recorded_decision(
            state=state,
            serialized=serialized,
            run_artifacts=run_artifacts,
            resume=resume,
        )

    def _approval_has_continuation(self, decision_result: dict[str, Any]) -> bool:
        draft_id = approval_resume_draft_id(decision_result)
        draft = self.db.get(AITaskDraft, draft_id) if draft_id else None
        metadata = draft.ai_metadata if draft is not None and isinstance(draft.ai_metadata, dict) else {}
        return continuation_from_metadata(metadata) is not None

    def _approval_requires_orchestrator_resume(
        self,
        decision_result: dict[str, Any],
        *,
        run: AIAgentRun | None = None,
    ) -> bool:
        if self._approval_has_continuation(decision_result):
            return True
        approval_obj = decision_result.get("approval") if isinstance(decision_result.get("approval"), dict) else {}
        if approval_obj.get("changeset_id") or approval_obj.get("changesetId") or isinstance(decision_result.get("changeset"), dict):
            return False
        if run is None:
            approval = decision_result.get("approval") if isinstance(decision_result.get("approval"), dict) else {}
            run_id = str(approval.get("run_id") or "")
            if run_id:
                run = self.db.get(AIAgentRun, run_id)
        if run is not None:
            if str(run.intent or "") == "multi_skill":
                return True
            summary = run.context_summary if isinstance(run.context_summary, dict) else {}
            routing = summary.get("routing") if isinstance(summary.get("routing"), dict) else {}
            routed_skills = routing.get("skills") if isinstance(routing.get("skills"), list) else []
            orchestrator_summary = summary.get("orchestrator") if isinstance(summary.get("orchestrator"), dict) else {}
            injected_skills = (
                orchestrator_summary.get("injectedSkills")
                if isinstance(orchestrator_summary.get("injectedSkills"), list)
                else []
            )
            if len({str(key) for key in [*routed_skills, *injected_skills] if str(key)}) > 1:
                return True
        draft = decision_result.get("draft") if isinstance(decision_result.get("draft"), dict) else {}
        return str(draft.get("draft_type") or draft.get("draftType") or "") in {"meal_plan", "shopping_list"}

    def _pop_fast_approval_decision(self, state: WorkspaceRunState, approval_id: str) -> dict[str, Any] | None:
        if not approval_id:
            return None
        conversation = self.db.scalar(
            select(AIConversation)
            .where(
                AIConversation.id == state["conversation_id"],
                AIConversation.family_id == state["family_id"],
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if conversation is None:
            return None
        context = dict(conversation.context or {})
        fast_decisions = context.get("fastApprovalDecisions") if isinstance(context.get("fastApprovalDecisions"), dict) else {}
        recorded = fast_decisions.get(approval_id)
        if not isinstance(recorded, dict):
            return None
        next_fast_decisions = dict(fast_decisions)
        next_fast_decisions.pop(approval_id, None)
        if next_fast_decisions:
            context["fastApprovalDecisions"] = next_fast_decisions
        else:
            context.pop("fastApprovalDecisions", None)
        conversation.context = self._json_record(context)
        self.db.flush()
        return recorded

    def _has_fast_approval_decision(self, state: WorkspaceRunState, approval_id: str) -> bool:
        if not approval_id:
            return False
        conversation = self.db.get(AIConversation, state["conversation_id"])
        if conversation is None:
            return False
        context = dict(conversation.context or {})
        fast_decisions = context.get("fastApprovalDecisions") if isinstance(context.get("fastApprovalDecisions"), dict) else {}
        return isinstance(fast_decisions.get(approval_id), dict)

    def _consume_continuation_artifact(
        self,
        state: WorkspaceRunState,
        decision_result: dict[str, Any],
    ) -> dict[str, Any] | None:
        draft_id = approval_resume_draft_id(decision_result)
        draft = self.db.get(AITaskDraft, draft_id) if draft_id else None
        metadata = draft.ai_metadata if draft is not None and isinstance(draft.ai_metadata, dict) else {}
        continuation = continuation_from_metadata(metadata)
        if continuation is None:
            return None
        approval = decision_result.get("approval") if isinstance(decision_result.get("approval"), dict) else {}
        operation = decision_result.get("operation") if isinstance(decision_result.get("operation"), dict) else {}
        entity_ids = operation.get("business_entity_ids")
        return continuation_artifact(
            run_id=state["run_id"],
            approval_id=str(approval.get("id") or ""),
            continuation=continuation,
            decision_status=str(approval.get("decision") or approval.get("status") or ""),
            business_entity_ids=(
                [str(item) for item in entity_ids if str(item).strip()]
                if isinstance(entity_ids, list)
                else []
            ),
        )
