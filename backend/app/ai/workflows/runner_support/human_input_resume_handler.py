from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.ai.errors import AIConflictError
from app.ai.workflows.runner_support.human_input_resume import (
    completed_human_input_request_parts,
    human_input_answer_summary,
    human_input_conversation_context,
    human_input_message_metadata,
    human_input_response_payload,
    human_input_result_artifact,
    human_input_resume_payload_hash,
    human_input_resume_state_patch,
    validate_human_input_selection,
)
from app.ai.workflows.runner_support.human_input_resume_claim import (
    claim_matches_resume,
    clear_stream_resume_claim,
    current_stream_resume_claim,
    stream_resume_claim_token,
)
from app.ai.workflows.runner_support.run_status import WAITING_INPUT
from app.ai.harness.tape import append_tape_entry
from app.ai.harness.workspace_state import WorkspaceRunState as WorkspaceGraphState
from app.core.utils import utcnow
from app.models.domain import AIAgentRun, AIConversation, AIMessage
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)

if TYPE_CHECKING:
    from app.ai.harness.workspace_runner import WorkspaceHarnessRunner as WorkspaceGraphRunner


class HumanInputResumeHandler:
    def __init__(self, runner: WorkspaceGraphRunner) -> None:
        self.runner = runner

    def resume(
        self,
        *,
        state: WorkspaceGraphState,
        pending: dict[str, Any],
        resume: Any,
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self._validate(state=state, pending=pending, resume=resume)
        run = lock_run_for_transition(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
        )
        actor_id = str(resume.get("userId") or state.get("user_id") or "").strip()
        if run.status != WAITING_INPUT or cancellation_wins(
            self.runner.db,
            run=run,
            lock_request=False,
        ):
            raise AIConflictError("这次补充信息任务已取消或结束，请刷新后重试")
        selected_option_ids = [
            str(item).strip()
            for item in (resume.get("selectedOptionIds") if isinstance(resume.get("selectedOptionIds"), list) else [])
            if str(item).strip()
        ]
        selected_option_ids = list(dict.fromkeys(selected_option_ids))
        validate_human_input_selection(pending=pending, selected_option_ids=selected_option_ids)
        text = str(resume.get("text") or "").strip()
        claim_token = stream_resume_claim_token(resume)
        if claim_token is not None:
            if not claim_matches_resume(
                run,
                token=claim_token,
                request_id=str(pending.get("id") or ""),
                user_id=actor_id,
                payload_hash=human_input_resume_payload_hash(selected_option_ids, text),
            ):
                raise AIConflictError("这次补充信息任务的恢复资格已变化，请刷新后重试")
        elif current_stream_resume_claim(run) is not None:
            # A request-thread synchronous resume must not consume a claim that
            # was handed to a different stream worker.
            raise AIConflictError("这次补充信息任务正在处理中，请稍后刷新")
        answer_summary = human_input_answer_summary(pending, selected_option_ids, text)
        response_payload = human_input_response_payload(
            selected_option_ids=selected_option_ids,
            text=text,
            answer_summary=answer_summary,
        )
        if actor_id:
            response_payload = {**response_payload, "actor": actor_id}
        result_artifact = human_input_result_artifact(
            pending=pending,
            response_payload=response_payload,
        )
        if cancellation_wins(self.runner.db, run=run, lock_request=False):
            raise AIConflictError("这次补充信息任务已取消或结束，请刷新后重试")
        self._update_message(state, pending=pending, response_payload=response_payload, result_artifact=result_artifact)
        cancelled_after_answer = cancellation_wins(
            self.runner.db,
            run=run,
            lock_request=False,
        )
        self._update_run_and_conversation(
            state,
            run=run,
            result_artifact=result_artifact,
        )
        append_tape_entry(
            self.runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state["conversation_id"],
            step_index=int((run.execution_state or {}).get("currentStepIndex") or 0),
            entry_type="human_input_outcome",
            role="user",
            content_json={
                "requestId": str(pending.get("id") or ""),
                "selectedOptionIds": selected_option_ids,
                "text": answer_summary or text,
            },
        )
        if cancelled_after_answer:
            finalize_run_cancellation(self.runner.db, run=run)
        self.runner.db.flush()
        state_patch = human_input_resume_state_patch(
            state=state,
            run_artifacts=run_artifacts,
            result_artifact=result_artifact,
        )
        if cancelled_after_answer:
            state_patch["status"] = "cancelled"
        return state_patch

    @staticmethod
    def _validate(
        *,
        state: WorkspaceGraphState,
        pending: dict[str, Any],
        resume: Any,
    ) -> None:
        if not isinstance(pending, dict) or not pending.get("id"):
            raise ValueError("没有可恢复的用户补充信息请求")
        if not isinstance(resume, dict):
            raise ValueError("用户补充信息恢复参数格式不正确")
        if str(resume.get("requestId") or "") != str(pending.get("id") or ""):
            raise ValueError("用户补充信息请求与当前暂停任务不匹配")
        if str(resume.get("familyId") or "") != state["family_id"]:
            raise LookupError("用户补充信息请求不存在")

    def _update_message(
        self,
        state: WorkspaceGraphState,
        *,
        pending: dict[str, Any],
        response_payload: dict[str, Any],
        result_artifact: dict[str, Any],
    ) -> None:
        message_id = str(state.get("assistant_message_id") or "").strip()
        if not message_id:
            raise RuntimeError("人机输入恢复缺少 canonical assistant_message_id")
        message = self.runner.db.scalar(
            select(AIMessage)
            .where(
                AIMessage.id == message_id,
                AIMessage.family_id == state["family_id"],
                AIMessage.conversation_id == state["conversation_id"],
                AIMessage.run_id == state["run_id"],
                AIMessage.role == "assistant",
            )
        )
        if message is None:
            raise RuntimeError("预创建的 canonical 助手消息不存在")
        responded_at = utcnow().isoformat()
        next_parts = completed_human_input_request_parts(
            message.parts,
            pending_id=str(pending["id"]),
            response_payload=response_payload,
            responded_at=responded_at,
        )
        original_by_id = {
            str(part.get("id") or ""): part
            for part in (message.parts or [])
            if isinstance(part, dict) and str(part.get("id") or "")
        }
        replacement = next(
            (
                part
                for part in next_parts
                if isinstance(part, dict)
                and str(part.get("id") or "") in original_by_id
                and part != original_by_id[str(part.get("id") or "")]
            ),
            None,
        )
        if replacement is None:
            raise RuntimeError("canonical 人机输入请求 part 不存在")
        self.runner.timeline_service.replace_part(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            message_id=message.id,
            run_id=state["run_id"],
            part_id=str(replacement["id"]),
            part=replacement,
            created_by=state.get("user_id"),
        )
        self.runner.timeline_service.update_message_metadata(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            message_id=message.id,
            run_id=state["run_id"],
            metadata=human_input_message_metadata(
                message.message_metadata if isinstance(message.message_metadata, dict) else {},
                result_artifact=result_artifact,
            ),
            created_by=state.get("user_id"),
        )
        if message.status != "running":
            self.runner.timeline_service.update_message_status(
                family_id=state["family_id"],
                conversation_id=state["conversation_id"],
                message_id=message.id,
                run_id=state["run_id"],
                status="running",
                created_by=state.get("user_id"),
            )

    def _update_run_and_conversation(
        self,
        state: WorkspaceGraphState,
        *,
        run: AIAgentRun,
        result_artifact: dict[str, Any],
    ) -> None:
        conversation = self.runner.db.get(AIConversation, state["conversation_id"])
        run.status = "running"
        clear_stream_resume_claim(run)
        context_summary = dict(run.context_summary or {})
        context_summary.pop("pendingHumanInput", None)
        context_summary["lastHumanInputResult"] = result_artifact["payload"]
        run.context_summary = self.runner._json_record(context_summary)
        if conversation is not None:
            conversation.last_run_status = "running"
            conversation.context = self.runner._json_record(
                human_input_conversation_context(
                    conversation.context if isinstance(conversation.context, dict) else {},
                    result_payload=result_artifact["payload"],
                )
            )
