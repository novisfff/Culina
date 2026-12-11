from __future__ import annotations

from collections.abc import Callable
import inspect
import json
import logging
from time import perf_counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import AIExecutionCancelled
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.observability.tracer import AIRunTracer
from app.ai.workflows.runner_support.approval_followup import (
    approval_followup_delta_event,
    approval_followup_fallback_text,
)
from app.ai.workflows.runner_support.message_parts import (
    aggregate_text_from_parts,
    result_cards_from_parts,
    text_message_part,
)
from app.ai.harness.workspace_state import WorkspaceRunState
from app.ai.workflows.conversation_summary import validated_conversation_summary
from app.ai.workflows.timeline import build_orchestrator_conversation
from app.core.utils import utcnow
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.models.domain import AIConversation, AIMessage
from app.services.model_usage.types import UsageAttribution
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)
from app.services.ai_timeline import AITimelineService

logger = logging.getLogger("app.ai.harness.workspace_runner")


def _elapsed_ms(started_at: float) -> int:
    return int((perf_counter() - started_at) * 1000)


class ApprovalFollowupStreamer:
    def __init__(
        self,
        *,
        db: Session,
        provider: Any,
        json_record: Callable[[Any], Any],
        cancel_requested: Callable[[str], bool],
        tracer_for_state: Callable[[WorkspaceRunState], AIRunTracer],
        optional_stream_writer: Callable[[], Any],
        persistent_progress_writer: Callable[[Any, WorkspaceRunState], Any],
        cancel_requested_throttled: Callable[[str], bool] | None = None,
    ) -> None:
        self.db = db
        self.provider = provider
        self.json_record = json_record
        self.cancel_requested = cancel_requested
        self.cancel_requested_throttled = cancel_requested_throttled or cancel_requested
        self.tracer_for_state = tracer_for_state
        self.optional_stream_writer = optional_stream_writer
        self.persistent_progress_writer = persistent_progress_writer
        self.timeline = AITimelineService(db)

    def stream_followup(
        self,
        state: WorkspaceRunState,
        decision_result: dict[str, Any],
        *,
        terminal_status: str,
    ) -> None:
        followup_started_at = perf_counter()
        if self.cancel_requested(state["run_id"]):
            raise AIExecutionCancelled("AI run was cancelled")
        approval = decision_result.get("approval") if isinstance(decision_result.get("approval"), dict) else {}
        message = self._find_assistant_message(state, approval)
        if message is None:
            logger.warning(
                "AI graph approval follow-up skipped because assistant message is missing run_id=%s conversation_id=%s family_id=%s",
                state["run_id"],
                state["conversation_id"],
                state["family_id"],
            )
            return

        approval_id = str(approval.get("id") or "").strip()
        part_id = self._approval_completion_part_id(state["run_id"], approval_id)
        # A disconnected client may retry the same legacy follow-up after the
        # completion was already persisted.  Reusing the stable part id makes
        # the retry an idempotent no-op and avoids another provider call.
        if self._has_message_part(message, part_id):
            part = next(
                item
                for item in (message.parts or [])
                if isinstance(item, dict) and str(item.get("id") or "") == part_id
            )
            self.append_text_to_assistant_message(
                state,
                message,
                part_id=part_id,
                text=str(part.get("text") or ""),
                status=terminal_status,
            )
            return
        chunks: list[str] = []
        writer = self.persistent_progress_writer(self.optional_stream_writer(), state)
        tracer = self.tracer_for_state(state)
        followup_span = tracer.start_span(
            "approval_followup",
            "approval.decision.followup",
            input_summary={
                "terminalStatus": terminal_status,
                "approvalId": approval.get("id"),
                "decision": approval.get("decision") or approval.get("status"),
            },
        )
        try:
            for chunk in self.provider.stream_generate(
                **self._provider_kwargs(state, decision_result, terminal_status, tracer, followup_span.span_id)
            ):
                if self.cancel_requested_throttled(state["run_id"]):
                    raise AIExecutionCancelled("AI run was cancelled")
                if not chunk:
                    continue
                chunks.append(chunk)
                self._emit_message_delta(
                    writer,
                    state,
                    message_id=message.id,
                    part_id=part_id,
                    chunk=chunk,
                )
            flush = getattr(writer, "flush", None)
            if callable(flush):
                flush()
        except AIExecutionCancelled:
            discard = getattr(writer, "discard", None)
            if callable(discard):
                discard()
            followup_span.finish(
                status="failed",
                error_code="cancelled",
                error_message="AI run was cancelled",
                exception_type="AIExecutionCancelled",
            )
            raise
        except ExecutionLeaseLost:
            discard = getattr(writer, "discard", None)
            if callable(discard):
                discard()
            raise
        except Exception as exc:
            discard = getattr(writer, "discard", None)
            if callable(discard):
                discard()
            logger.warning(
                "AI graph approval follow-up model failed run_id=%s conversation_id=%s family_id=%s duration_ms=%s error=%s",
                state["run_id"],
                state["conversation_id"],
                state["family_id"],
                _elapsed_ms(followup_started_at),
                exc,
            )
            followup_span.finish(
                status="failed",
                error_code="provider_stream_failed",
                error_message=str(exc),
                exception_type=type(exc).__name__,
                output_summary={"fallbackAppended": True},
            )
            self._append_fallback(
                state,
                message,
                part_id=part_id,
                decision_result=decision_result,
                status=terminal_status,
                writer=writer,
                reason="provider_stream_failed",
            )
            return
        finally:
            close_writer = getattr(writer, "close", None)
            if callable(close_writer):
                close_writer()

        text = "".join(chunks).strip()
        if not text:
            logger.warning(
                "AI graph approval follow-up returned empty response run_id=%s conversation_id=%s family_id=%s duration_ms=%s",
                state["run_id"],
                state["conversation_id"],
                state["family_id"],
                _elapsed_ms(followup_started_at),
            )
            followup_span.finish(
                status="failed",
                output_summary={"textLength": 0, "fallbackAppended": True},
                error_code="provider_empty_response",
                error_message="empty model response",
            )
            self._append_fallback(
                state,
                message,
                part_id=part_id,
                decision_result=decision_result,
                status=terminal_status,
                writer=writer,
                reason="provider_empty_response",
            )
            return
        followup_span.finish(status="completed", output_summary={"textLength": len(text)})
        logger.info(
            "AI graph approval follow-up perf summary run_id=%s conversation_id=%s family_id=%s status=completed provider_stream_ms=%s text_length=%s",
            state["run_id"],
            state["conversation_id"],
            state["family_id"],
            _elapsed_ms(followup_started_at),
            len(text),
        )
        self.append_text_to_assistant_message(
            state,
            message,
            part_id=part_id,
            text=text,
            status=terminal_status,
        )

    @staticmethod
    def _approval_completion_part_id(run_id: str, approval_id: str) -> str:
        return f"approval-summary:{approval_id or run_id}"

    @staticmethod
    def _has_message_part(message: AIMessage, part_id: str) -> bool:
        return any(
            isinstance(part, dict) and str(part.get("id") or "") == part_id
            for part in (message.parts or [])
        )

    def _find_assistant_message(self, state: WorkspaceRunState, approval: dict[str, Any]) -> AIMessage | None:
        message_id = str(state.get("assistant_message_id") or "").strip()
        approval_message_id = str(approval.get("message_id") or "").strip()
        if not message_id:
            raise RuntimeError("审批续写缺少 canonical assistant_message_id")
        if approval_message_id and approval_message_id != message_id:
            raise RuntimeError("审批请求与 canonical 助手消息不一致")
        return self.db.scalar(
            select(AIMessage).where(
                AIMessage.id == message_id,
                AIMessage.family_id == state["family_id"],
                AIMessage.conversation_id == state["conversation_id"],
                AIMessage.run_id == state["run_id"],
                AIMessage.role == "assistant",
            )
        )

    def _provider_kwargs(
        self,
        state: WorkspaceRunState,
        decision_result: dict[str, Any],
        terminal_status: str,
        tracer: AIRunTracer,
        span_id: str,
    ) -> dict[str, Any]:
        approval = (
            decision_result.get("approval")
            if isinstance(decision_result.get("approval"), dict)
            else {}
        )
        conversation = self.db.get(AIConversation, state["conversation_id"])
        summary = validated_conversation_summary(conversation)
        from app.ai.workflows.time_localization import localize_model_context_timestamps

        localized_decision_result = localize_model_context_timestamps(
            decision_result,
            family_id=state["family_id"],
        )
        payload = {
            "currentMessage": state.get("message") or "",
            "terminalStatus": terminal_status,
            "humanInLoopTool": {
                "name": "approval.decision",
                "result": localized_decision_result,
            },
            "conversation": build_orchestrator_conversation(
                self.db,
                family_id=state["family_id"],
                conversation_id=state["conversation_id"],
                quick_task=state.get("quick_task"),
                compacted_through_position=(
                    int(summary["lastCompactedTimelinePosition"]) if summary is not None else 0
                ),
            ),
            "subject": state.get("subject") or {},
        }
        if summary is not None and summary.get("summaryText"):
            payload["conversationSummary"] = summary["summaryText"]
        provider_kwargs: dict[str, Any] = {
            "system": self._system_prompt(),
            "user": json.dumps(payload, ensure_ascii=False, default=str),
        }
        if "trace_recorder" in inspect.signature(self.provider.stream_generate).parameters:
            provider_kwargs["trace_recorder"] = LLMExchangeRecorder(
                db=self.db,
                family_id=state["family_id"],
                run_id=state["run_id"],
                conversation_id=state["conversation_id"],
                trace_id=tracer.trace_id,
                user_id=state.get("user_id"),
                span_id=span_id,
                binding=getattr(self.provider, "binding", None),
            )
        user_id = state.get("user_id")
        if (
            "usage_attribution" in inspect.signature(self.provider.stream_generate).parameters
            and isinstance(user_id, str)
            and user_id
        ):
            approval_id = str(approval.get("id") or "").strip()
            provider_kwargs["usage_attribution"] = UsageAttribution(
                family_id=state["family_id"],
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user_id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                # A legacy approval follow-up is a separate provider phase
                # from the original orchestrator round.  Include the stable
                # approval id so sequential approvals in one run cannot share
                # the same usage-attempt key.
                logical_operation_id=(
                    f"{state['run_id']}:approval-followup:{approval_id}"
                    if approval_id
                    else f"{state['run_id']}:approval-followup"
                ),
            )
        return provider_kwargs

    @staticmethod
    def _system_prompt() -> str:
        return """
        你是 Culina 的厨房助手。你刚收到一个 HumanInLoop 工具的返回结果，这个工具表示用户对你前面生成的确认表单做出了批准或拒绝。

        请把这个工具结果当成普通工具调用结果继续对话：
        1. 用自然、简短、可执行的话接着前文回复。
        2. 如果用户批准并且操作成功，说明结果已按用户确认处理。
        3. 如果用户拒绝，尊重这个决定，说明不会按这个草稿写入，并提示可以继续调整或重新整理。
        4. 不要编造没有发生的写入、删除、修改；只依据输入里的 approval、draft、operation、business_entity。
        5. 不要输出 JSON，不要重复表单内容。
        """.strip()

    @staticmethod
    def _emit_message_delta(
        writer: Any,
        state: WorkspaceRunState,
        *,
        message_id: str,
        part_id: str,
        chunk: str,
    ) -> None:
        if writer is None:
            return
        writer(
            {
                "event": "message_delta",
                "data": {
                    "message_id": message_id,
                    "conversation_id": state["conversation_id"],
                    "run_id": state["run_id"],
                    "part_id": part_id,
                    "delta": chunk,
                },
            }
        )

    def _append_fallback(
        self,
        state: WorkspaceRunState,
        message: AIMessage,
        *,
        part_id: str,
        decision_result: dict[str, Any],
        status: str,
        writer: Any,
        reason: str,
    ) -> None:
        text = approval_followup_fallback_text(decision_result, terminal_status=status)
        logger.warning(
            "AI graph approval follow-up fallback appended run_id=%s conversation_id=%s family_id=%s reason=%s text_length=%s",
            state["run_id"],
            state["conversation_id"],
            state["family_id"],
            reason,
            len(text),
        )
        if writer is not None:
            writer(
                approval_followup_delta_event(
                    message_id=message.id,
                    conversation_id=state["conversation_id"],
                    run_id=state["run_id"],
                    part_id=part_id,
                    delta=text,
                )
            )
            flush = getattr(writer, "flush", None)
            if callable(flush):
                flush()
        self.append_text_to_assistant_message(
            state,
            message,
            part_id=part_id,
            text=text,
            status=status,
        )

    def append_text_to_assistant_message(
        self,
        state: WorkspaceRunState,
        message: AIMessage,
        *,
        part_id: str,
        text: str,
        status: str,
        locked_run: Any | None = None,
    ) -> None:
        run = locked_run or lock_run_for_transition(
            self.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
        )
        if cancellation_wins(self.db, run=run):
            finalize_run_cancellation(self.db, run=run)
            raise AIExecutionCancelled("AI run was cancelled")
        # The timeline service performs the existence check while holding the
        # message lock.  This keeps a retry from appending a second text part
        # when a stream callback races the resume finalizer.
        self.timeline.upsert_part(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            message_id=message.id,
            run_id=state["run_id"],
            part=text_message_part(part_id=part_id, text=text),
            created_by=state.get("user_id"),
        )
        if message.status != status:
            self.timeline.update_message_status(
                family_id=state["family_id"],
                conversation_id=state["conversation_id"],
                message_id=message.id,
                run_id=state["run_id"],
                status=status,
                created_by=state.get("user_id"),
            )
        aggregate_text = aggregate_text_from_parts([part for part in (message.parts or []) if isinstance(part, dict)])

        conversation = self.db.get(AIConversation, state["conversation_id"])
        all_cards = result_cards_from_parts([part for part in (message.parts or []) if isinstance(part, dict)])
        if run is not None:
            run.status = status
            run.model = getattr(self.provider, "model_name", "") or run.model
            run.output_summary = aggregate_text[:255]
            run.output = self.json_record(
                {"text": aggregate_text, "cards": all_cards, "routing": (run.context_summary or {}).get("routing", {})}
            )
            run.error = state.get("error")
        if conversation is not None:
            conversation.response = aggregate_text
            conversation.summary = aggregate_text[:255]
            conversation.last_message_at = utcnow()
            conversation.last_run_status = status
            context = dict(conversation.context or {})
            context.pop("activeRunId", None)
            conversation.context = self.json_record(context)
        self.db.flush()
