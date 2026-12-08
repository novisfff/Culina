"""Bridge between `WorkspaceOrchestratorAgent` and `AgentLoopEngine`."""

from __future__ import annotations

from collections.abc import Callable
import logging
import threading
from typing import Any

from sqlalchemy import event as sa_event, select
from sqlalchemy.orm import Session

from app.ai.harness.dispatcher import ToolDispatchItem, ToolDispatchResult, is_sqlite_static_pool
from app.ai.harness.engine import AgentLoopEngine, AgentLoopResult
from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.runtime.execution_guard import _dispatch_guard, _stream_cancel_check
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.runtime.single_turn import SingleTurnModelProvider
from app.ai.skills.base import SkillContext, SkillResult
from app.ai.skills.shared import model_name
from app.ai.tools import ToolContext, ToolExecutor
from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
from app.ai.workflows.orchestrator.results import OrchestratorResultAssembler
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.streaming import emit_reasoning_delta, emit_reasoning_done
from app.ai.workflows.orchestrator.tools import OrchestratorToolGateway
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.models.domain import AIAgentRun
from app.services.ai_contracts.errors import AIExecutionCancelled, ApprovalRequired
from app.services.ai_operations.execution_lease import ExecutionFence, ExecutionLeaseLost
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    is_run_cancellation_requested,
    is_run_cancellation_signaled,
)
from app.services.family_model_settings.reasoning_profile import (
    normalize_thinking_tier,
    resolve_reasoning_wire_params,
)
from app.services.model_usage.types import UsageAttribution

logger = logging.getLogger("app.ai.workflows.orchestrator.agent")


def usage_logical_operation_id(context: SkillContext) -> str:
    """Return a stable usage identity for one graph-level orchestrator round.

    The first round keeps the historical run id.  Resumed/continued rounds use
    a phase suffix so their provider rounds cannot collide with reservations
    already settled by an earlier round of the same run.
    """

    round_index = int(context.trace_round_index or 0)
    if round_index <= 1:
        return context.run_id
    return f"{context.run_id}:orchestrator:{round_index}"


class _CancellableSingleTurnProxy:
    """Forwards a `SingleTurnModelProvider` while binding dispatch fence & stream-chunk cancellation checks."""

    def __init__(self, inner: SingleTurnModelProvider, *, cancel_check=None, dispatch_guard=None) -> None:
        self._inner = inner
        self._cancel_check = cancel_check
        self._dispatch_guard = dispatch_guard

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def stream_turn(self, request):
        guard_token = _dispatch_guard.set(self._dispatch_guard)
        cancel_token = _stream_cancel_check.set(self._cancel_check)
        try:
            if self._dispatch_guard is not None:
                self._dispatch_guard()
            yield from self._inner.stream_turn(request)
        finally:
            _stream_cancel_check.reset(cancel_token)
            _dispatch_guard.reset(guard_token)


def run_orchestrator_agent_loop(
    *,
    context: SkillContext,
    state: OrchestratorRunState,
    gateway: OrchestratorToolGateway,
    context_assembler: ContextAssembler,
    result_assembler: OrchestratorResultAssembler,
    provider: BaseChatProvider,
    raw_provider: Any,
    single_turn: SingleTurnModelProvider,
    active_lease: Any,
    root_tool_executor: ToolExecutor,
    orchestrator_span: Any | None,
    provider_user_input: Any,
    handle_message_delta: Callable[[str], None],
) -> tuple[ChatProviderResult | None, SkillResult | None]:
    """Execute one orchestrator round via `AgentLoopEngine` with short fenced transactions."""
    db_bind = context.db.get_bind()
    static_sqlite = is_sqlite_static_pool(db_bind)

    # Release any outer transaction on `context.db` BEFORE AgentLoopEngine
    # opens short fenced Tx A / Tx B / Tx C sessions so there is zero
    # cross-connection InnoDB row-lock contention.
    if context.db.in_transaction():
        if context.db.new or context.db.dirty or context.db.deleted:
            context.db.commit()
        else:
            context.db.rollback()

    parallel_meta: dict[str, dict[str, Any]] = {}
    gateway_lock = threading.Lock()
    reserved_parallel_reads = 0

    def _serial_tool_handler(
        name: str,
        payload: dict[str, Any],
        progress_event_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> dict[str, Any]:
        flushed_changes = False

        def _mark_flushed(session: Any, _flush_context: Any) -> None:
            nonlocal flushed_changes
            if session is context.db:
                flushed_changes = True

        sa_event.listen(context.db, "after_flush", _mark_flushed)
        try:
            output = gateway.call_tool(
                name,
                payload,
                progress_event_id=progress_event_id,
                tool_call_id=tool_call_id,
            )
            if context.db.in_transaction():
                if flushed_changes or context.db.new or context.db.dirty or context.db.deleted:
                    context.db.commit()
                elif not static_sqlite:
                    context.db.rollback()
            return output
        except ApprovalRequired:
            if context.db.in_transaction():
                if flushed_changes or context.db.new or context.db.dirty or context.db.deleted:
                    context.db.commit()
                elif not static_sqlite:
                    context.db.rollback()
            raise
        except BaseException:
            if context.db.in_transaction():
                context.db.rollback()
            raise
        finally:
            if sa_event.contains(context.db, "after_flush", _mark_flushed):
                sa_event.remove(context.db, "after_flush", _mark_flushed)

    def _parallel_read_handler(item: ToolDispatchItem) -> dict[str, Any]:
        nonlocal reserved_parallel_reads
        with gateway_lock:
            short_circuit, prepared_args, _runtime_def, signature = gateway.prepare_parallel_read(
                item.name,
                item.args,
                tool_call_id=item.call_id,
                reserved_count=reserved_parallel_reads,
            )
            if short_circuit is not None:
                parallel_meta[item.call_id] = {
                    "short_circuited": True,
                    "progress_event_id": item.progress_event_id,
                    "signature": "",
                }
                return short_circuit
            reserved_parallel_reads += 1
        assert prepared_args is not None
        read_db = Session(
            bind=db_bind,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )
        try:
            def _thread_safe_cancel_check() -> bool:
                if is_run_cancellation_signaled(context.run_id):
                    return True
                return is_run_cancellation_requested(
                    read_db,
                    family_id=context.family_id,
                    run_id=context.run_id,
                )

            read_executor = ToolExecutor(
                root_tool_executor.registry,
                ToolContext(
                    db=read_db,
                    family_id=context.family_id,
                    user_id=context.user_id,
                    conversation_id=context.conversation_id,
                    run_id=context.run_id,
                    current_message_attachments=list(
                        root_tool_executor.context.current_message_attachments
                    ),
                    generation_contracts=root_tool_executor.context.generation_contracts,
                    cancel_check=_thread_safe_cancel_check,
                ),
                allowed_tools={item.name},
                allowed_side_effects={"read"},
            )
            raw_output = read_executor.call(
                item.name,
                prepared_args,
                progress_event_id=item.progress_event_id,
            )
            enriched_output = gateway._attach_intent_evidence_source(
                item.name,
                "read",
                raw_output,
                tool_call_id=item.call_id,
            )
            last_result = read_executor.results[-1] if read_executor.results else None
            with gateway_lock:
                parallel_meta[item.call_id] = {
                    "short_circuited": False,
                    "progress_event_id": item.progress_event_id,
                    "signature": signature,
                    "duration_ms": last_result.duration_ms if last_result is not None else 0,
                    "permission": last_result.permission if last_result is not None else None,
                    "error": last_result.error if last_result is not None else None,
                    "error_code": last_result.error_code if last_result is not None else None,
                }
            return enriched_output
        except BaseException as exc:
            with gateway_lock:
                parallel_meta[item.call_id] = {
                    "short_circuited": False,
                    "progress_event_id": item.progress_event_id,
                    "signature": signature,
                    "duration_ms": 0,
                    "permission": None,
                    "error": str(exc),
                    "error_code": str(getattr(exc, "code", "") or "") or None,
                }
            raise
        finally:
            read_db.close()

    def _record_parallel_results(ordered_results: list[ToolDispatchResult]) -> None:
        nonlocal reserved_parallel_reads
        recorded_any = False
        for res in ordered_results:
            with gateway_lock:
                meta = parallel_meta.pop(res.call_id, None)
                if meta is not None and not meta.get("short_circuited"):
                    reserved_parallel_reads = max(0, reserved_parallel_reads - 1)
            if meta is not None:
                recorded_any = True
                gateway.record_parallel_read_output(
                    name=res.name,
                    args=res.args,
                    output=res.output,
                    status=res.status,
                    tool_call_id=res.call_id,
                    duration_ms=int(meta.get("duration_ms") or res.duration_ms or 0),
                    permission=meta.get("permission"),
                    error=meta.get("error"),
                    error_code=meta.get("error_code"),
                    progress_event_id=meta.get("progress_event_id"),
                    signature=str(meta.get("signature") or ""),
                    short_circuited=bool(meta.get("short_circuited")),
                )
        if recorded_any and context.db.in_transaction():
            try:
                if context.db.new or context.db.dirty or context.db.deleted:
                    context.db.commit()
                elif not static_sqlite:
                    context.db.rollback()
            except BaseException:
                if context.db.in_transaction():
                    context.db.rollback()
                raise

    def _on_after_tx_c(_step_idx: int, ordered_results: list[ToolDispatchResult]) -> None:
        _record_parallel_results(ordered_results)
        with gateway_lock:
            reserved_parallel_reads = 0

    def _on_steer_consumed(_step_idx: int, consumed_steers: list[dict[str, Any]]) -> None:
        if not consumed_steers:
            return
        gateway._advance_text_segment()
        count = len(consumed_steers)
        msg = (
            "已接收运行中补充指令，正在调整当前方案"
            if count == 1
            else f"已接收 {count} 条运行中补充指令，正在调整当前方案"
        )
        steer_previews: list[dict[str, str]] = []
        for item in consumed_steers[:5]:
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            if len(content) > 120:
                content = f"{content[:119]}…"
            steer_previews.append({"content": content})
        steer_payload: dict[str, Any] = {
            "count": count,
            "steers": steer_previews,
        }
        try:
            context.emit_progress(
                "steer",
                "run.steer_consumed",
                msg,
                status="completed",
                payload=steer_payload,
            )
            if context.db.in_transaction():
                if context.db.new or context.db.dirty or context.db.deleted:
                    context.db.commit()
                elif not static_sqlite:
                    context.db.rollback()
        except (AIExecutionCancelled, ExecutionLeaseLost):
            if context.db.in_transaction():
                context.db.rollback()
            raise
        except Exception:
            if context.db.in_transaction():
                context.db.rollback()
            logger.warning(
                "Failed to emit steer_consumed progress run_id=%s",
                context.run_id,
                exc_info=True,
            )

    def _short_tx_dispatch_guard() -> None:
        if is_run_cancellation_signaled(context.run_id):
            raise AIExecutionCancelled("AI run was cancelled")
        check_db = Session(
            bind=db_bind,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )
        fence = ExecutionFence(check_db, active_lease)
        fence.install()
        try:
            fence.check(force=True)
            run_row = check_db.scalar(
                select(AIAgentRun).where(
                    AIAgentRun.id == context.run_id,
                    AIAgentRun.family_id == context.family_id,
                )
            )
            if run_row is not None and cancellation_wins(check_db, run=run_row, lock_request=False):
                raise AIExecutionCancelled("AI run was cancelled")
        finally:
            check_db.rollback()
            fence.remove()
            check_db.close()

    exchange_recorder = (
        LLMExchangeRecorder(
            db=context.db,
            family_id=context.family_id,
            run_id=context.run_id,
            conversation_id=context.conversation_id,
            trace_id=context.tracer.trace_id,
            user_id=context.user_id,
            span_id=orchestrator_span.span_id if orchestrator_span is not None else context.trace_parent_span_id,
            binding=getattr(raw_provider, "binding", None),
        )
        if context.tracer is not None
        else None
    )
    usage_attr = UsageAttribution(
        family_id=context.family_id,
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id=context.user_id,
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id=usage_logical_operation_id(context),
    )
    stream_cancel_cb = getattr(provider, "_cancel_check", None) or context.ensure_active
    loop_provider = _CancellableSingleTurnProxy(
        single_turn,
        cancel_check=stream_cancel_cb,
        dispatch_guard=_short_tx_dispatch_guard,
    )
    effective_thinking_tier = normalize_thinking_tier(context.thinking_tier)
    single_turn_binding = getattr(single_turn, "binding", None)
    wire_reasoning = (
        resolve_reasoning_wire_params(
            provider_profile_id=single_turn_binding.provider_profile_id,
            requested_model=single_turn_binding.requested_model,
            options=single_turn_binding.options,
            tier=effective_thinking_tier,
        )
        if single_turn_binding is not None
        else resolve_reasoning_wire_params(
            provider_profile_id=None,
            requested_model=getattr(single_turn, "model_name", None),
            options=None,
            tier=effective_thinking_tier,
        )
    )

    def _reasoning_part_id(step_index: int) -> str:
        return f"reasoning-part-{context.run_id}-s{step_index}"

    def _handle_reasoning_delta(step_index: int, delta: str) -> None:
        if not delta:
            return
        emit_reasoning_delta(
            context,
            state,
            part_id=_reasoning_part_id(step_index),
            delta=delta,
        )

    def _handle_reasoning_done(step_index: int, text: str, duration_ms: int) -> None:
        if not text:
            return
        emit_reasoning_done(
            context,
            state,
            part_id=_reasoning_part_id(step_index),
            text=text,
            duration_ms=duration_ms,
        )

    effective_temperature = (
        None
        if wire_reasoning.active
        else (0.0 if single_turn.capabilities.supports_temperature else None)
    )
    loop_engine = AgentLoopEngine(
        session_factory=lambda: Session(
            bind=db_bind,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        ),
        provider=loop_provider,  # type: ignore[arg-type]
        lease=active_lease,
        family_id=context.family_id,
        run_id=context.run_id,
        conversation_id=context.conversation_id,
        system_prompt_builder=lambda _s: context_assembler.system_prompt(context, state.active_skill_keys),
        user_input_builder=lambda _s: provider_user_input,
        tools_provider=lambda exec_state: gateway.refresh_tools(execution_state=exec_state),
        tool_handler=_serial_tool_handler,
        parallel_read_handler=None if static_sqlite else _parallel_read_handler,
        message_handler=handle_message_delta,
        reasoning_delta_handler=_handle_reasoning_delta,
        reasoning_done_handler=_handle_reasoning_done,
        tool_preview_handler=gateway.preview_tool_call,
        soft_step_limit=state.budget_config.soft_step_limit,
        hard_step_limit=state.budget_config.hard_step_limit,
        temperature=effective_temperature,
        strict_tools=single_turn.capabilities.supports_strict_tools,
        enable_thinking=wire_reasoning.enable_thinking,
        reasoning_effort=wire_reasoning.reasoning_effort,
        reasoning_summary=wire_reasoning.reasoning_summary,
        send_explicit_none_effort=wire_reasoning.reasoning_effort in {"none", "no_think"},
        trace_recorder=exchange_recorder,
        usage_attribution=usage_attr,
        on_after_tx_c=_on_after_tx_c,
        on_parallel_chunk_done=_record_parallel_results,
        on_steer_consumed=_on_steer_consumed,
        offloading_enabled="workspace.read_tape_entry" in state.capability_policy.base_tools,
    )
    loop_result: AgentLoopResult = loop_engine.run()
    if loop_result.status == "cancelled":
        raise AIExecutionCancelled("AI run was cancelled")
    if loop_result.status == "waiting_approval":
        return None, result_assembler.approval_result(
            context,
            state,
            model=loop_result.model or model_name(context),
        )
    if loop_result.status == "waiting_input":
        return None, result_assembler.human_input_result(
            context,
            state,
            loop_result.pending_human_input or {},
            model=loop_result.model or model_name(context),
        )
    if loop_result.status == "failed" and loop_result.error_code == "tool_budget_hard_stop":
        return None, result_assembler.tool_budget_hard_stop_result(
            context,
            state,
            model=loop_result.model or model_name(context),
        )
    return (
        ChatProviderResult(
            text=loop_result.text,
            status="completed" if loop_result.status == "completed" else "failed",
            model=loop_result.model or model_name(context),
            error=loop_result.error,
            tool_calls=loop_result.tool_calls,
        ),
        None,
    )
