from __future__ import annotations

from enum import Enum
import logging
from typing import TYPE_CHECKING, Any

from fastapi.encoders import jsonable_encoder

from app.services.ai_contracts.errors import AIConflictError
from app.ai.workflows.runner_support.approval_resume import (
    ContinuationResumeError,
    approval_failed_state_patch,
    approval_resume_payload_hash,
    approval_resolved_state_patch,
    approval_waiting_state_patch,
    continuation_resume_state,
    continuation_skill_start_event,
)
from app.ai.workflows.runner_support.human_input_resume_claim import (
    STREAM_APPROVAL_RESUME_CLAIM_KIND,
    claim_matches_stream_resume,
    clear_stream_resume_claim,
    current_stream_resume_claim,
    stream_resume_claim_token,
)
from app.ai.workflows.runner_support.run_summary import (
    record_approval_outcome_summary,
    record_continuation_rejected,
)
from app.ai.harness.tape import append_tape_entry
from app.ai.harness.workspace_state import WorkspaceRunState
from app.models.domain import AIAgentRun, AIApprovalRequest, AIConversation, AIRunEvent
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)
from app.services.ai_contracts.status import is_operation_completed

if TYPE_CHECKING:
    from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

logger = logging.getLogger(__name__)


class ApprovalOutcome(str, Enum):
    WAITING_APPROVAL = "waiting_approval"
    REJECTED = "rejected"
    OPERATION_FAILED = "operation_failed"
    APPROVED_AND_DONE = "approved_and_done"
    APPROVED_AND_CONTINUE = "approved_and_continue"


def build_approval_outcome_tape_content(
    serialized: dict[str, Any],
    *,
    decision_override: str | None = None,
    draft_type_override: str | None = None,
    approval_id_override: str | None = None,
) -> dict[str, Any]:
    approval_payload = serialized.get("approval") if isinstance(serialized.get("approval"), dict) else {}
    draft_payload = serialized.get("draft") if isinstance(serialized.get("draft"), dict) else {}
    changeset_payload = serialized.get("changeset") if isinstance(serialized.get("changeset"), dict) else None
    operation_payload = serialized.get("operation") if isinstance(serialized.get("operation"), dict) else {}
    recorded_decision = str(
        decision_override or approval_payload.get("decision") or approval_payload.get("status") or "approved"
    )
    recorded_draft_type = str(
        draft_type_override or draft_payload.get("draft_type") or draft_payload.get("draftType") or ""
    )
    tape_content: dict[str, Any] = {
        "approvalId": str(approval_payload.get("id") or approval_id_override or ""),
        "decision": recorded_decision,
        "draftType": recorded_draft_type,
    }
    if recorded_decision == "failed":
        error_code = str(operation_payload.get("error_code") or "").strip()
        error_message = str(operation_payload.get("error_message") or "").strip() or "写入未能完成"
        if error_code:
            tape_content["errorCode"] = error_code
        tape_content["errorMessage"] = error_message
        tape_content["text"] = f"草稿 {recorded_draft_type or '操作'} 写入失败：{error_message}"
        return tape_content
    if changeset_payload is not None:
        cs_items = changeset_payload.get("items") if isinstance(changeset_payload.get("items"), list) else []
        child_types: list[str] = []
        for item in cs_items:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("draft_type") or item.get("draftType") or "")
            if not item_type:
                continue
            # On approval, only report actually executed / selected child draft types.
            if recorded_decision != "rejected":
                status_val = str(item.get("status") or "")
                selected_flag = item.get("selected_for_commit", item.get("selected", True))
                if status_val == "cancelled" or selected_flag is False:
                    continue
            child_types.append(item_type)
        tape_content["changesetId"] = str(
            changeset_payload.get("id") or approval_payload.get("changeset_id") or ""
        )
        tape_content["draftTypes"] = child_types
        types_label = "、".join(dict.fromkeys(child_types)) or recorded_draft_type or "组合方案"
        tape_content["text"] = (
            f"用户拒绝了组合方案单（{types_label}）确认请求。"
            if recorded_decision == "rejected"
            else f"用户已确认并执行组合方案单（{types_label}）。"
        )
    else:
        tape_content["text"] = (
            f"用户拒绝了 {recorded_draft_type or '草稿'} 确认请求。"
            if recorded_decision == "rejected"
            else f"用户已确认并执行 {recorded_draft_type or '草稿'}。"
        )
    return tape_content


class ApprovalResumeHandler:
    def __init__(self, runner: WorkspaceHarnessRunner) -> None:
        self.runner = runner

    def resume(
        self,
        *,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        resume: Any,
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self._prepare_resume_claim(state=state, pending=pending, resume=resume)
        recorded_decision = self.runner._pop_fast_approval_decision(state, pending.id)
        if recorded_decision is not None:
            return self.resume_recorded_decision(
                state=state,
                serialized=recorded_decision,
                run_artifacts=run_artifacts,
            )
        payload = self._validated_payload(state=state, pending=pending, resume=resume)
        result = self.runner.service._apply_approval_decision(
            family_id=state["family_id"],
            user_id=str(payload.get("userId") or state["user_id"]),
            conversation_id=state["conversation_id"],
            approval_id=pending.id,
            decision=str(payload.get("decision") or ""),
            draft_version=int(payload.get("draftVersion") or 0),
            changeset_version=(
                int(payload["changesetVersion"])
                if payload.get("changesetVersion") is not None
                else None
            ),
            values=payload.get("values") if isinstance(payload.get("values"), dict) else {},
            comment=str(payload.get("comment") or "") or None,
        )
        serialized = jsonable_encoder(result)
        approval_artifacts = self.runner.service._approval_decision_artifacts(serialized)
        cancelled_patch = self._cancelled_state_patch(
            state=state,
            serialized=serialized,
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
        )
        if cancelled_patch is not None:
            return cancelled_patch
        operation = result.get("operation")
        next_approval = result.get("approval")
        decision_draft = result.get("draft") if isinstance(result.get("draft"), dict) else {}
        decision_draft_type = str(decision_draft.get("draft_type") or "")
        run = self.runner.db.get(AIAgentRun, state["run_id"])
        conversation = self.runner.db.get(AIConversation, state["conversation_id"])
        outcome = self._outcome(payload=payload, next_approval=next_approval, operation=operation)
        if outcome == ApprovalOutcome.WAITING_APPROVAL:
            return self._handle_waiting_approval(
                state=state,
                pending=pending,
                next_approval=next_approval if isinstance(next_approval, dict) else {},
                serialized=serialized,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
                run=run,
                conversation=conversation,
            )
        if outcome == ApprovalOutcome.REJECTED:
            return self._handle_rejected(
                state=state,
                pending=pending,
                serialized=serialized,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
                run=run,
                conversation=conversation,
                decision_draft_type=decision_draft_type,
            )
        if outcome == ApprovalOutcome.OPERATION_FAILED:
            return self._handle_operation_failed(
                state=state,
                pending=pending,
                operation=operation,
                serialized=serialized,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
                run=run,
                conversation=conversation,
            )
        return self._handle_approved(
            state=state,
            serialized=serialized,
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
            run=run,
            conversation=conversation,
            decision_draft_type=decision_draft_type,
        )

    def _prepare_resume_claim(
        self,
        *,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        resume: Any,
    ) -> None:
        """Validate the committed stream claim before touching approval state."""

        run = lock_run_for_transition(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
        )
        if cancellation_wins(self.runner.db, run=run, lock_request=False):
            finalize_run_cancellation(self.runner.db, run=run)
            raise AIConflictError("运行任务已取消，不能继续提交确认")
        claim_token = stream_resume_claim_token(resume)
        if claim_token is not None:
            actor_id = str(resume.get("userId") or state.get("user_id") or "").strip()
            if run.status not in {"waiting_approval", "running"} or not claim_matches_stream_resume(
                run,
                token=claim_token,
                kind=STREAM_APPROVAL_RESUME_CLAIM_KIND,
                request_id=pending.id,
                user_id=actor_id,
                payload_hash=approval_resume_payload_hash(
                    decision=resume.get("decision"),
                    draft_version=resume.get("draftVersion"),
                    values=resume.get("values"),
                    comment=resume.get("comment"),
                ),
            ):
                raise AIConflictError("这次确认任务的恢复资格已变化，请刷新后重试")
            clear_stream_resume_claim(run)
        elif current_stream_resume_claim(run) is not None:
            raise AIConflictError("这次恢复任务正在处理中，请稍后刷新")

    def _append_approval_outcome_tape(
        self,
        *,
        state: WorkspaceRunState,
        run: AIAgentRun | None,
        serialized: dict[str, Any],
    ) -> None:
        append_tape_entry(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state["conversation_id"],
            step_index=int((run.execution_state or {}).get("currentStepIndex") or 0) if run is not None else 0,
            entry_type="approval_outcome",
            role="user",
            content_json=build_approval_outcome_tape_content(serialized),
        )

    def resume_recorded_decision(
        self,
        *,
        state: WorkspaceRunState,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        resume: Any = None,
    ) -> dict[str, Any]:
        approval_artifacts = self.runner.service._approval_decision_artifacts(serialized)
        cancelled_patch = self._cancelled_state_patch(
            state=state,
            serialized=serialized,
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
        )
        if cancelled_patch is not None:
            return cancelled_patch
        approval = serialized.get("approval") if isinstance(serialized.get("approval"), dict) else {}
        operation = serialized.get("operation") if isinstance(serialized.get("operation"), dict) else None
        run = lock_run_for_transition(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
        )
        approval_id = str(approval.get("id") or state.get("pending_approval_id") or "").strip()
        if resume is not None and approval_id:
            claim_token = stream_resume_claim_token(resume)
            if claim_token is not None:
                actor_id = str(resume.get("userId") or state.get("user_id") or "").strip()
                if run.status not in {"waiting_approval", "running"} or not claim_matches_stream_resume(
                    run,
                    token=claim_token,
                    kind=STREAM_APPROVAL_RESUME_CLAIM_KIND,
                    request_id=approval_id,
                    user_id=actor_id,
                    payload_hash=approval_resume_payload_hash(
                        decision=resume.get("decision"),
                        draft_version=resume.get("draftVersion"),
                        values=resume.get("values"),
                        comment=resume.get("comment"),
                    ),
                ):
                    raise AIConflictError("这次确认任务的恢复资格已变化，请刷新后重试")
                clear_stream_resume_claim(run)
            elif current_stream_resume_claim(run) is not None:
                raise AIConflictError("这次恢复任务正在处理中，请稍后刷新")
        else:
            clear_stream_resume_claim(run)
        conversation = self.runner.db.get(AIConversation, state["conversation_id"])
        if approval.get("status") == "pending":
            run.status = "waiting_approval"
            if conversation is not None:
                conversation.last_run_status = "waiting_approval"
            self.runner.db.flush()
            return approval_waiting_state_patch(
                approval_id=str(approval.get("id") or ""),
                serialized=serialized,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
            )
        if approval.get("decision") == "rejected":
            run.status = "running"
            if conversation is not None:
                conversation.last_run_status = "running"
            self._append_approval_outcome_tape(state=state, run=run, serialized=serialized)
            self.runner.db.flush()
            resume_artifact = self._consume_resume_artifact(state=state, serialized=serialized)
            if self._is_typed_continuation(resume_artifact):
                payload = resume_artifact.get("payload") if isinstance(resume_artifact.get("payload"), dict) else {}
                workflow_id = str(payload.get("workflowId") or "").strip()
                if workflow_id:
                    summary = dict(run.context_summary or {})
                    record_continuation_rejected(summary, workflow_id=workflow_id)
                    run.context_summary = summary
            return approval_resolved_state_patch(
                state=state,
                serialized=serialized,
                status="running",
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
                resume_artifact=resume_artifact,
            )
        if operation is not None and not is_operation_completed(operation.get("status")):
            run.status = "failed"
            if conversation is not None:
                conversation.last_run_status = "failed"
            append_tape_entry(
                self.runner.db,
                family_id=state["family_id"],
                run_id=state["run_id"],
                conversation_id=state["conversation_id"],
                step_index=int((run.execution_state or {}).get("currentStepIndex") or 0),
                entry_type="approval_outcome",
                role="user",
                content_json=build_approval_outcome_tape_content(
                    serialized,
                    decision_override="failed",
                ),
            )
            self.runner.db.flush()
            return approval_failed_state_patch(
                serialized=serialized,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
            )
        self._append_approval_outcome_tape(state=state, run=run, serialized=serialized)
        resume_artifact = self._consume_resume_artifact(state=state, serialized=serialized)
        if self._is_typed_continuation(resume_artifact):
            resolved_artifact, injected_skill_keys, injection_history, should_continue = (
                self._resolve_typed_continuation(state=state, artifact=resume_artifact)
            )
            if not should_continue:
                self._record_continuation_rejection(run, resolved_artifact)
            if should_continue:
                self._publish_resumed_skill_start(
                    state=state,
                    artifact=resolved_artifact,
                    injected_skill_keys=injected_skill_keys,
                )
            next_status = "running" if should_continue else "completed"
            run.status = next_status
            if conversation is not None:
                conversation.last_run_status = next_status
            self.runner.db.flush()
            return approval_resolved_state_patch(
                state=state,
                serialized=serialized,
                status=next_status,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
                resume_artifact=resolved_artifact,
                injected_skill_keys=injected_skill_keys,
                injection_history=injection_history,
            )
        if self.runner._approval_requires_orchestrator_resume(serialized, run=run):
            run.status = "running"
            if conversation is not None:
                conversation.last_run_status = "running"
            self.runner.db.flush()
            return approval_resolved_state_patch(
                state=state,
                serialized=serialized,
                status="running",
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
            )
        self.runner.approval_followup_streamer.stream_followup(state, serialized, terminal_status="completed")
        run.status = "completed"
        if conversation is not None:
            conversation.last_run_status = "completed"
        self.runner.db.flush()
        return approval_resolved_state_patch(
            state=state,
            serialized=serialized,
            status="completed",
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
        )

    def _cancelled_state_patch(
        self,
        *,
        state: WorkspaceRunState,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        approval_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        run = lock_run_for_transition(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
        )
        if not serialized.get("suppress_continuation") and not cancellation_wins(
            self.runner.db,
            run=run,
            lock_request=False,
        ):
            return None
        finalize_run_cancellation(self.runner.db, run=run)
        return approval_resolved_state_patch(
            state=state,
            serialized=serialized,
            status="cancelled",
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
        )

    @staticmethod
    def _outcome(
        *,
        payload: dict[str, Any],
        next_approval: Any,
        operation: Any,
    ) -> ApprovalOutcome:
        if isinstance(next_approval, dict) and next_approval.get("status") == "pending":
            return ApprovalOutcome.WAITING_APPROVAL
        if str(payload.get("decision")) == "rejected":
            return ApprovalOutcome.REJECTED
        if not isinstance(operation, dict) or not is_operation_completed(operation.get("status")):
            return ApprovalOutcome.OPERATION_FAILED
        return ApprovalOutcome.APPROVED_AND_CONTINUE

    @staticmethod
    def _validated_payload(
        *,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        resume: Any,
    ) -> dict[str, Any]:
        if not isinstance(resume, dict):
            logger.warning(
                "AI graph approval resume invalid payload run_id=%s conversation_id=%s family_id=%s approval_id=%s payload_type=%s",
                state["run_id"],
                state["conversation_id"],
                state["family_id"],
                pending.id,
                type(resume).__name__,
            )
            raise ValueError("确认恢复参数格式不正确")
        if str(resume.get("approvalId") or "") != pending.id:
            logger.warning(
                "AI graph approval resume mismatched approval run_id=%s conversation_id=%s family_id=%s pending_approval_id=%s resume_approval_id=%s",
                state["run_id"],
                state["conversation_id"],
                state["family_id"],
                pending.id,
                resume.get("approvalId"),
            )
            raise ValueError("确认请求与当前暂停任务不匹配")
        if str(resume.get("familyId") or "") != state["family_id"]:
            logger.warning(
                "AI graph approval resume mismatched family run_id=%s conversation_id=%s family_id=%s resume_family_id=%s approval_id=%s",
                state["run_id"],
                state["conversation_id"],
                state["family_id"],
                resume.get("familyId"),
                pending.id,
            )
            raise LookupError("确认请求不存在")
        return resume

    def _handle_waiting_approval(
        self,
        *,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        next_approval: dict[str, Any],
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        approval_artifacts: list[dict[str, Any]],
        run: AIAgentRun | None,
        conversation: AIConversation | None,
    ) -> dict[str, Any]:
        logger.warning(
            "AI graph approval operation requires retry run_id=%s conversation_id=%s family_id=%s approval_id=%s next_approval_id=%s",
            state["run_id"],
            state["conversation_id"],
            state["family_id"],
            pending.id,
            next_approval.get("id"),
        )
        if run is not None:
            run.status = "waiting_approval"
        if conversation is not None:
            conversation.last_run_status = "waiting_approval"
        self.runner.db.flush()
        return approval_waiting_state_patch(
            approval_id=str(next_approval.get("id") or ""),
            serialized=serialized,
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
        )

    def _handle_rejected(
        self,
        *,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        approval_artifacts: list[dict[str, Any]],
        run: AIAgentRun | None,
        conversation: AIConversation | None,
        decision_draft_type: str,
    ) -> dict[str, Any]:
        logger.info(
            "AI graph approval rejected run_id=%s conversation_id=%s family_id=%s approval_id=%s",
            state["run_id"],
            state["conversation_id"],
            state["family_id"],
            pending.id,
        )
        if run is not None:
            run.status = "running"
            run.context_summary = record_approval_outcome_summary(
                dict(run.context_summary or {}),
                approval_status="rejected",
                draft_type=decision_draft_type,
            )
        if conversation is not None:
            conversation.last_run_status = "running"
        append_tape_entry(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state["conversation_id"],
            step_index=int((run.execution_state or {}).get("currentStepIndex") or 0) if run is not None else 0,
            entry_type="approval_outcome",
            role="user",
            content_json=build_approval_outcome_tape_content(
                serialized,
                decision_override="rejected",
                draft_type_override=decision_draft_type,
            ),
        )
        self.runner.db.flush()
        resume_artifact = self._consume_resume_artifact(state=state, serialized=serialized)
        if run is not None and self._is_typed_continuation(resume_artifact):
            payload = resume_artifact.get("payload") if isinstance(resume_artifact.get("payload"), dict) else {}
            workflow_id = str(payload.get("workflowId") or "").strip()
            if workflow_id:
                summary = dict(run.context_summary or {})
                record_continuation_rejected(summary, workflow_id=workflow_id)
                run.context_summary = summary
        return approval_resolved_state_patch(
            state=state,
            serialized=serialized,
            status="running",
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
            resume_artifact=resume_artifact,
        )

    def _handle_operation_failed(
        self,
        *,
        state: WorkspaceRunState,
        pending: AIApprovalRequest,
        operation: Any,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        approval_artifacts: list[dict[str, Any]],
        run: AIAgentRun | None,
        conversation: AIConversation | None,
    ) -> dict[str, Any]:
        logger.warning(
            "AI graph approval operation failed run_id=%s conversation_id=%s family_id=%s approval_id=%s operation=%s",
            state["run_id"],
            state["conversation_id"],
            state["family_id"],
            pending.id,
            operation,
        )
        if run is not None:
            run.status = "failed"
        if conversation is not None:
            conversation.last_run_status = "failed"
        append_tape_entry(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state["conversation_id"],
            step_index=int((run.execution_state or {}).get("currentStepIndex") or 0) if run is not None else 0,
            entry_type="approval_outcome",
            role="user",
            content_json=build_approval_outcome_tape_content(
                serialized,
                decision_override="failed",
                approval_id_override=pending.id,
            ),
        )
        self.runner.db.flush()
        return approval_failed_state_patch(
            serialized=serialized,
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
        )

    def _handle_approved(
        self,
        *,
        state: WorkspaceRunState,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
        approval_artifacts: list[dict[str, Any]],
        run: AIAgentRun | None,
        conversation: AIConversation | None,
        decision_draft_type: str,
    ) -> dict[str, Any]:
        if run is not None:
            run.status = "running"
            run.context_summary = record_approval_outcome_summary(
                dict(run.context_summary or {}),
                approval_status="approved",
                draft_type=decision_draft_type,
            )
        if conversation is not None:
            conversation.last_run_status = "running"
        append_tape_entry(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state["conversation_id"],
            step_index=int((run.execution_state or {}).get("currentStepIndex") or 0) if run is not None else 0,
            entry_type="approval_outcome",
            role="user",
            content_json=build_approval_outcome_tape_content(
                serialized,
                decision_override="approved",
                draft_type_override=decision_draft_type,
            ),
        )
        self.runner.db.flush()
        if not self.runner._commit_stream_checkpoint(state, run_status="running"):
            raise RuntimeError("确认结果持久化失败，请稍后重试")
        resume_artifact = self._consume_resume_artifact(state=state, serialized=serialized)
        if self._is_typed_continuation(resume_artifact):
            resolved_artifact, injected_skill_keys, injection_history, should_continue = (
                self._resolve_typed_continuation(state=state, artifact=resume_artifact)
            )
            if not should_continue and run is not None:
                self._record_continuation_rejection(run, resolved_artifact)
            if should_continue:
                self._publish_resumed_skill_start(
                    state=state,
                    artifact=resolved_artifact,
                    injected_skill_keys=injected_skill_keys,
                )
            next_status = "running" if should_continue else "completed"
            if not should_continue:
                if run is not None:
                    run.status = next_status
                if conversation is not None:
                    conversation.last_run_status = next_status
                self.runner.db.flush()
            return approval_resolved_state_patch(
                state=state,
                serialized=serialized,
                status=next_status,
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
                resume_artifact=resolved_artifact,
                injected_skill_keys=injected_skill_keys,
                injection_history=injection_history,
            )
        if resume_artifact is None:
            if self.runner._approval_requires_orchestrator_resume(serialized, run=run):
                return approval_resolved_state_patch(
                    state=state,
                    serialized=serialized,
                    status="running",
                    run_artifacts=run_artifacts,
                    approval_artifacts=approval_artifacts,
                )
            self.runner.approval_followup_streamer.stream_followup(state, serialized, terminal_status="completed")
            if run is not None:
                run.status = "completed"
            if conversation is not None:
                conversation.last_run_status = "completed"
            self.runner.db.flush()
            return approval_resolved_state_patch(
                state=state,
                serialized=serialized,
                status="completed",
                run_artifacts=run_artifacts,
                approval_artifacts=approval_artifacts,
            )
        return approval_resolved_state_patch(
            state=state,
            serialized=serialized,
            status="running",
            run_artifacts=run_artifacts,
            approval_artifacts=approval_artifacts,
            resume_artifact=resume_artifact,
        )

    @staticmethod
    def _is_typed_continuation(artifact: dict[str, Any] | None) -> bool:
        return isinstance(artifact, dict) and artifact.get("type") == "workflow.continuation"

    @staticmethod
    def _record_continuation_rejection(run: AIAgentRun, artifact: dict[str, Any]) -> None:
        payload = artifact.get("payload") if isinstance(artifact.get("payload"), dict) else {}
        workflow_id = str(payload.get("workflowId") or "").strip()
        if not workflow_id:
            return
        summary = dict(run.context_summary or {})
        record_continuation_rejected(summary, workflow_id=workflow_id)
        run.context_summary = summary

    def _publish_resumed_skill_start(
        self,
        *,
        state: WorkspaceRunState,
        artifact: dict[str, Any],
        injected_skill_keys: list[str],
    ) -> None:
        payload = artifact.get("payload") if isinstance(artifact.get("payload"), dict) else {}
        skill_key = str(payload.get("resumeSkillKey") or "").strip()
        existing_keys = set(state.get("injected_skill_keys") or [])
        if not skill_key or skill_key in existing_keys or skill_key not in injected_skill_keys:
            return
        display_name = self.runner.skill_registry.get(skill_key).manifest.name
        update = continuation_skill_start_event(
            run_id=state["run_id"],
            artifact=artifact,
            skill_key=skill_key,
            display_name=display_name,
        )
        event_id = str(update["data"]["id"])
        if self.runner.db.get(AIRunEvent, event_id) is not None:
            return
        writer = self.runner._persistent_progress_writer(
            self.runner._optional_stream_writer(),
            state,
        )
        writer(update)

    def _consume_resume_artifact(
        self,
        *,
        state: WorkspaceRunState,
        serialized: dict[str, Any],
    ) -> dict[str, Any] | None:
        # Shopping completion no longer auto-builds shopping_to_stock continuations.
        # Purchase intake is owned by inventory_analysis via inventory_intake.
        return self.runner._consume_continuation_artifact(state, serialized)

    @staticmethod
    def _resolve_typed_continuation(
        *,
        state: WorkspaceRunState,
        artifact: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], bool]:
        try:
            injected_skill_keys, injection_history = continuation_resume_state(
                state=state,
                artifact=artifact,
            )
        except ContinuationResumeError as exc:
            failed_artifact = {
                **artifact,
                "status": "failed",
                "payload": {
                    **(
                        artifact.get("payload")
                        if isinstance(artifact.get("payload"), dict)
                        else {}
                    ),
                    "status": "failed",
                    "errorCode": exc.code,
                },
            }
            return (
                failed_artifact,
                list(state.get("injected_skill_keys") or []),
                list(state.get("injection_history") or []),
                False,
            )
        return artifact, injected_skill_keys, injection_history, True
