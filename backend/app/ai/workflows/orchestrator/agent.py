from __future__ import annotations

import logging
import inspect
import threading
from time import perf_counter

from sqlalchemy import event as sa_event, select
from sqlalchemy.orm import Session

from app.ai.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
)
from app.ai.harness.dispatcher import ToolDispatchItem, ToolDispatchResult, is_sqlite_static_pool
from app.ai.harness.engine import AgentLoopEngine, AgentLoopResult
from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.runtime.execution_guard import _dispatch_guard, _stream_cancel_check
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.runtime.single_turn import SingleTurnModelProvider
from app.ai.runtime.types import provider_control_flow_metadata
from app.ai.skills.base import SkillContext, SkillResult
from app.ai.skills.registry import SkillRegistry
from app.ai.skills.shared import model_name
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.workflows.compact_context import is_draft_context_artifact
from app.ai.workflows.orchestrator.completion import OrchestratorCompletionGuard
from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
from app.ai.workflows.orchestrator.profiles import profile_state_value
from app.ai.workflows.orchestrator.results import OrchestratorResultAssembler
from app.ai.workflows.orchestrator.signatures import historical_tool_call_count, historical_tool_signatures
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.streaming import (
    emit_reasoning_delta,
    emit_reasoning_done,
    emit_visible_delta,
)
from app.services.family_model_settings.reasoning_profile import (
    normalize_thinking_tier,
    resolve_reasoning_wire_params,
)
from app.ai.workflows.orchestrator.tools import (
    DEFAULT_ORCHESTRATOR_BASE_TOOL_NAMES,
    OrchestratorToolGateway,
    SkillInjectionBundle,
    SkillInjectionManager,
)
from app.ai.workflows.runner_support.run_summary import record_route_selection
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.core.utils import create_id
from app.models.domain import AIAgentRun
from app.services.ai_operations.execution_lease import ExecutionFence, ExecutionLeaseLost
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    is_run_cancellation_requested,
    is_run_cancellation_signaled,
)
from app.services.ai_operations.staging_changeset import StagingChangesetService
from app.services.model_usage.types import UsageAttribution

logger = logging.getLogger(__name__)

__all__ = [
    "ContextAssembler",
    "DEFAULT_ORCHESTRATOR_BASE_TOOL_NAMES",
    "OrchestratorCompletionGuard",
    "OrchestratorRunState",
    "OrchestratorResultAssembler",
    "OrchestratorToolGateway",
    "SkillInjectionBundle",
    "SkillInjectionManager",
    "WorkspaceOrchestratorAgent",
]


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


def _artifact_is_readable_draft_or_approval(artifact: Any) -> bool:
    if not isinstance(artifact, dict):
        return False
    if any(
        str(artifact.get(key) or "").strip()
        for key in ("sourceDraftId", "draftId", "sourceApprovalId", "approvalId")
    ):
        return True
    artifact_type = str(artifact.get("type") or "").strip()
    if artifact_type in {"draft", "approval_request", "approval_decision", "changeset_approval"}:
        return True
    payload = artifact.get("payload")
    if isinstance(payload, dict) and any(
        str(payload.get(key) or "").strip()
        for key in ("draftId", "sourceDraftId", "approvalId", "sourceApprovalId")
    ):
        return True
    # `build_planner_conversation` serializes persisted `AITaskDraft` rows as
    # `{"id": draft.id, "type": draft.draft_type, "version": ..., "status": ..., "payload": ...}`.
    artifact_id = str(artifact.get("id") or "").strip()
    if artifact_id and not artifact_id.startswith("in_run:") and is_draft_context_artifact(artifact):
        return True
    return False


def _context_has_readable_artifacts(context: SkillContext) -> bool:
    if any(_artifact_is_readable_draft_or_approval(item) for item in (context.current_run_artifacts or [])):
        return True
    for result in context.previous_results or []:
        if getattr(result, "drafts", None):
            return True
        if any(_artifact_is_readable_draft_or_approval(item) for item in (getattr(result, "artifacts", None) or [])):
            return True
    for message in context.conversation or []:
        if not isinstance(message, dict):
            continue
        if any(_artifact_is_readable_draft_or_approval(item) for item in (message.get("artifacts") or [])):
            return True
        metadata = message.get("metadata")
        if isinstance(metadata, dict):
            for meta_key in ("draftIds", "approvalIds"):
                values = metadata.get(meta_key)
                if isinstance(values, list) and any(str(v or "").strip() for v in values):
                    return True
        for part in message.get("parts") or []:
            if isinstance(part, dict) and str(part.get("type") or "") in {"draft", "approval_request"}:
                return True
    return False


def _context_ever_had_changeset(context: SkillContext) -> bool:
    if isinstance(context.active_changeset, dict) and str(context.active_changeset.get("changesetId") or "").strip():
        return True
    for artifact in context.current_run_artifacts or []:
        if not isinstance(artifact, dict):
            continue
        if str(artifact.get("changesetId") or "").strip():
            return True
        artifact_type = str(artifact.get("type") or "").strip()
        if artifact_type == "changeset_approval":
            return True
        if artifact_type == "tool_call":
            sig = str(artifact.get("signature") or "").strip()
            if sig.startswith("changeset."):
                return True
        payload = artifact.get("payload")
        if isinstance(payload, dict) and str(payload.get("changesetId") or "").strip():
            return True
    if context.db is not None and context.family_id and context.run_id and hasattr(context.db, "scalar"):
        from app.services.ai_operations.staging_changeset import StagingChangesetService

        if StagingChangesetService.has_any_changeset_for_run(
            context.db,
            family_id=context.family_id,
            run_id=context.run_id,
        ):
            return True
    return False


class WorkspaceOrchestratorAgent:
    def __init__(
        self,
        *,
        provider: BaseChatProvider,
        skill_registry: SkillRegistry,
        max_rounds: int = 12,
    ) -> None:
        self.provider = provider
        self.injection_manager = SkillInjectionManager(skill_registry)
        self.context_assembler = ContextAssembler(self.injection_manager)
        self.result_assembler = OrchestratorResultAssembler(self.injection_manager)
        self.max_rounds = max_rounds

    def run(
        self,
        context: SkillContext,
        *,
        injected_skill_keys: list[str] | None = None,
    ) -> SkillResult:
        context.ensure_active()
        root_tool_executor = context.tool_executor
        profile_state = self.context_assembler.profile_state(context)
        capability_policy = self.context_assembler.capability_policy(profile_state)
        base_budget_config = self.context_assembler.budget_config(profile_state, capability_policy)
        requested_initial_skill_keys = [
            key
            for key in injected_skill_keys or []
            if capability_policy.allows_skill(key)
        ]
        active_skill_keys, initial_bundles = self.injection_manager.inject([], requested_initial_skill_keys)
        budget_config = self.injection_manager.budget_config_for(active_skill_keys, base_budget_config, capability_policy)
        requires_terminal_output, terminal_text_allowed = self.injection_manager.completion_policy_for(
            active_skill_keys,
            capability_policy,
        )
        trace_round_index = context.trace_round_index or 0
        trace_started_at = perf_counter()
        orchestrator_span = (
            context.tracer.start_span(
                "orchestrator_round",
                "orchestrator",
                parent_span_id=context.trace_parent_span_id,
                round_index=trace_round_index,
                input_summary={
                    "initialInjectedSkills": list(injected_skill_keys or []),
                    "historicalArtifactCount": len(context.current_run_artifacts),
                    "conversationMessageCount": len(context.conversation),
                },
            )
            if context.tracer is not None
            else None
        )
        context.trace_parent_span_id = orchestrator_span.span_id if orchestrator_span is not None else context.trace_parent_span_id
        context.trace_round_index = trace_round_index
        root_tool_executor.context.tracer = context.tracer
        root_tool_executor.context.trace_parent_span_id = context.trace_parent_span_id
        root_tool_executor.context.trace_round_index = trace_round_index
        stream_session_id = create_id("ai_stream")
        message_id = context.assistant_message_id or f"{context.run_id}:orchestrator:{stream_session_id}"
        part_id = f"{context.run_id}:orchestrator:{stream_session_id}:text"
        state = OrchestratorRunState(
            active_skill_keys=active_skill_keys,
            profile_key=str(profile_state_value(profile_state, "key") or ""),
            response_style=str(profile_state_value(profile_state, "responseStyle", "response_style") or ""),
            capability_policy=capability_policy,
            base_budget_config=base_budget_config,
            budget_config=budget_config,
            injection_history=[
                {
                    "skillKey": bundle.key,
                    "displayName": bundle.display_name,
                    "source": "existing" if context.current_run_artifacts else "initial",
                }
                for bundle in initial_bundles
            ],
            trace_round_index=trace_round_index,
            message_id=message_id,
            part_id=part_id,
            historical_tool_signatures=historical_tool_signatures(context.current_run_artifacts),
            historical_tool_call_count=historical_tool_call_count(context.current_run_artifacts),
            requires_terminal_output=requires_terminal_output,
            terminal_text_allowed=terminal_text_allowed,
            plan_state=dict(context.plan_state) if isinstance(context.plan_state, dict) else None,
            active_changeset_id=(
                str(context.active_changeset.get("changesetId") or "") or None
                if isinstance(context.active_changeset, dict)
                else None
            ),
            ever_had_active_changeset=_context_ever_had_changeset(context),
            active_changeset_summary=(
                dict(context.active_changeset)
                if isinstance(context.active_changeset, dict)
                else None
            ),
            has_readable_artifacts=_context_has_readable_artifacts(context),
        )
        if active_skill_keys:
            record_route_selection(
                state.quality_summary,
                selection_key="initial:" + ",".join(sorted(active_skill_keys)),
            )
        provider_prefix_message_count = 0
        provider_stable_prefix_chars = 0
        provider_runtime_payload_chars = 0
        gateway = OrchestratorToolGateway(
            context=context,
            injection_manager=self.injection_manager,
            state=state,
        )
        if initial_bundles and not context.current_run_artifacts:
            for bundle in initial_bundles:
                context.emit_progress("skill", f"{bundle.key}.start", f"调用「{bundle.display_name}」技能", status="completed")

        def finish_orchestrator_span(
            result: SkillResult,
            *,
            span_error_code: str | None = None,
            exception_type: str | None = None,
        ) -> SkillResult:
            result.streamed_text_part_id = state.part_id if state.streamed_text else None
            if orchestrator_span is not None:
                span_status = "waiting" if result.status in {"waiting_approval", "waiting_input"} else result.status
                resolved_error_code = (
                    (span_error_code or "orchestrator_failed")
                    if result.status == "failed"
                    else None
                )
                orchestrator_span.finish(
                    status=span_status,
                    output_summary={
                        "status": result.status,
                        "model": result.model,
                        "draftCount": len(result.drafts),
                        "cardCount": len(result.cards),
                        "toolCallCount": len(result.tool_calls),
                        "injectedSkills": state.active_skill_keys,
                        "readTools": sorted(state.read_outputs.keys()),
                        "budget": state.budget_config.to_state(),
                        "budgetUsage": self.result_assembler.budget_usage(state),
                    },
                    error_code=resolved_error_code,
                    error_message=result.error if result.status == "failed" else None,
                    exception_type=exception_type if result.status == "failed" else None,
                )
            return result

        def log_turn_completed(result: SkillResult) -> None:
            logger.info(
                "AI orchestrator turn completed run_id=%s conversation_id=%s family_id=%s profile=%s model=%s status=%s elapsed_ms=%s text_chars=%s tool_calls=%s prefix_messages=%s stable_prefix_chars=%s runtime_chars=%s",
                context.run_id,
                context.conversation_id,
                context.family_id,
                state.profile_key,
                result.model,
                result.status,
                int((perf_counter() - trace_started_at) * 1000),
                len(result.text or ""),
                len(result.tool_calls),
                provider_prefix_message_count,
                provider_stable_prefix_chars,
                provider_runtime_payload_chars,
            )

        try:
            gateway.refresh_tools()

            def handle_message_delta(delta: str) -> None:
                if not delta:
                    return
                state.streamed_text.append(delta)
                emit_visible_delta(context, state, delta)

            provider_user_input = self.context_assembler.provider_user_input(
                context,
                state.active_skill_keys,
                state.injection_history,
                state.capability_policy,
            )
            prefix_messages = list(getattr(provider_user_input, "prefix_messages", []) or [])
            runtime_payload_text = (
                getattr(provider_user_input, "text", "")
                if not isinstance(provider_user_input, str)
                else provider_user_input
            )
            provider_prefix_message_count = len(prefix_messages)
            provider_stable_prefix_chars = sum(len(message) for message in prefix_messages)
            provider_runtime_payload_chars = len(runtime_payload_text)
            raw_provider = getattr(self.provider, "_provider", self.provider)
            single_turn = (
                raw_provider
                if isinstance(raw_provider, SingleTurnModelProvider)
                else getattr(raw_provider, "single_turn", None)
            )
            active_lease = context.db.info.get("ai_execution_lease") if context.db is not None else None
            use_agent_loop_engine = (
                isinstance(single_turn, SingleTurnModelProvider)
                and active_lease is not None
                and getattr(active_lease, "family_id", None) == context.family_id
                and getattr(active_lease, "run_id", None) == context.run_id
            )

            if use_agent_loop_engine:
                assert isinstance(single_turn, SingleTurnModelProvider)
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

                parallel_meta: dict[str, dict] = {}
                gateway_lock = threading.Lock()
                reserved_parallel_reads = 0

                def _serial_tool_handler(
                    name: str,
                    payload: dict,
                    progress_event_id: str | None = None,
                    tool_call_id: str | None = None,
                ) -> dict:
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

                def _parallel_read_handler(item: ToolDispatchItem) -> dict:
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

                def _on_steer_consumed(_step_idx: int, consumed_steers: list[dict]) -> None:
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
                stream_cancel_cb = getattr(self.provider, "_cancel_check", None) or context.ensure_active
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
                    system_prompt_builder=lambda _s: self.context_assembler.system_prompt(context, state.active_skill_keys),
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
                    result = self.result_assembler.approval_result(
                        context,
                        state,
                        model=loop_result.model or model_name(context),
                    )
                    log_turn_completed(result)
                    return finish_orchestrator_span(result)
                if loop_result.status == "waiting_input":
                    result = self.result_assembler.human_input_result(
                        context,
                        state,
                        loop_result.pending_human_input or {},
                        model=loop_result.model or model_name(context),
                    )
                    log_turn_completed(result)
                    return finish_orchestrator_span(result)
                if loop_result.status == "failed" and loop_result.error_code == "tool_budget_hard_stop":
                    result = self.result_assembler.tool_budget_hard_stop_result(
                        context,
                        state,
                        model=loop_result.model or model_name(context),
                    )
                    log_turn_completed(result)
                    return finish_orchestrator_span(result)
                provider_result = ChatProviderResult(
                    text=loop_result.text,
                    status="completed" if loop_result.status == "completed" else "failed",
                    model=loop_result.model or model_name(context),
                    error=loop_result.error,
                    tool_calls=loop_result.tool_calls,
                )
            else:
                provider_kwargs = {
                    "system": self.context_assembler.system_prompt(context, state.active_skill_keys),
                    "user": provider_user_input,
                    "tools": gateway.refresh_tools,
                    "tool_handler": gateway.call_tool,
                    "message_handler": handle_message_delta,
                    "max_rounds": max(4, self.max_rounds),
                }
                if "tool_preview_handler" in inspect.signature(self.provider.generate_with_tools).parameters:
                    provider_kwargs["tool_preview_handler"] = gateway.preview_tool_call
                if "trace_recorder" in inspect.signature(self.provider.generate_with_tools).parameters and context.tracer is not None:
                    provider_kwargs["trace_recorder"] = LLMExchangeRecorder(
                        db=context.db,
                        family_id=context.family_id,
                        run_id=context.run_id,
                        conversation_id=context.conversation_id,
                        trace_id=context.tracer.trace_id,
                        user_id=context.user_id,
                        span_id=orchestrator_span.span_id if orchestrator_span is not None else context.trace_parent_span_id,
                        binding=getattr(self.provider, "binding", None),
                    )
                if "usage_attribution" in inspect.signature(self.provider.generate_with_tools).parameters:
                    provider_kwargs["usage_attribution"] = UsageAttribution(
                        family_id=context.family_id,
                        attribution_kind=ModelUsageAttributionKind.USER,
                        actor_user_id=context.user_id,
                        operation_source=ModelUsageOperationSource.INTERACTIVE,
                        logical_operation_id=usage_logical_operation_id(context),
                    )
                try:
                    provider_result = self.provider.generate_with_tools(**provider_kwargs)
                except (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop, AIExecutionCancelled, AutoExecutionBlockRequired, ExecutionLeaseLost):
                    raise
                except Exception as exc:
                    provider_result = ChatProviderResult(
                        text=None,
                        status="failed",
                        model=model_name(context),
                        error=str(exc),
                    )
            if provider_result.status in {"failed", "fallback"}:
                result = self.result_assembler.failed_result(
                    provider_result,
                    context,
                    "orchestrator provider unavailable",
                    state=state,
                )
                log_turn_completed(result)
                return finish_orchestrator_span(result)
            # Spec §4.1 AutoPackageCheck: if the model finished talking without
            # calling `changeset.submit` while a non-empty staging changeset exists,
            # automatically package it into a unified approval request and transition
            # to `waiting_approval`.
            if (
                context.db is not None
                and context.run_id
                and context.conversation_id
                and not state.changeset_submitted_this_call
            ):
                pending_cs = StagingChangesetService.find_active_staging_changeset(
                    context.db,
                    family_id=context.family_id,
                    run_id=context.run_id,
                )
                if pending_cs is not None:
                    staged_drafts = StagingChangesetService.load_changeset_drafts(
                        context.db,
                        family_id=context.family_id,
                        changeset_id=pending_cs.id,
                    )
                    if staged_drafts:
                        try:
                            cs, approval, _ = StagingChangesetService.submit_changeset_for_approval(
                                context.db,
                                family_id=context.family_id,
                                user_id=context.user_id,
                                conversation_id=context.conversation_id,
                                run_id=context.run_id,
                                message_id=context.assistant_message_id or None,
                            )
                        except ValueError as exc:
                            logger.warning(
                                "AutoPackageCheck skipped incomplete changeset run_id=%s changeset_id=%s error=%s",
                                context.run_id,
                                pending_cs.id,
                                exc,
                            )
                            if context.tracer is not None:
                                context.tracer.record_event(
                                    "changeset_auto_package",
                                    "auto_package_incomplete",
                                    status="warning",
                                    parent_span_id=orchestrator_span.span_id if orchestrator_span is not None else None,
                                    error_code="changeset_auto_package_incomplete",
                                    error_message=str(exc),
                                )
                            result = self.result_assembler.completed_result(provider_result, context, state)
                            notice = f"暂存的组合方案单尚未提交确认（{exc}），未写入任何数据；请继续补充缺失项或重新说明需求。"
                            if not (result.text or "").strip():
                                result.text = notice
                            elif notice not in result.text:
                                result.text = f"{result.text.rstrip()}\n\n{notice}"
                            log_turn_completed(result)
                            return finish_orchestrator_span(result)
                        state.changeset_submitted_this_call = True
                        state.active_changeset_id = cs.id
                        state.submitted_changeset_approval_id = approval.id
                        result = self.result_assembler.approval_result(
                            context,
                            state,
                            model=provider_result.model or model_name(context),
                            fallback_used=provider_result.fallback_used,
                            fallback_reason_code=provider_result.fallback_reason_code,
                        )
                        if provider_result.text and not result.text:
                            result.text = provider_result.text.strip()
                        log_turn_completed(result)
                        return finish_orchestrator_span(result)
            result = self.result_assembler.completed_result(provider_result, context, state)
            log_turn_completed(result)
            return finish_orchestrator_span(result)
        except ApprovalRequired as exc:
            control_flow = provider_control_flow_metadata(exc)
            result = self.result_assembler.approval_result(
                context,
                state,
                model=control_flow.model,
                fallback_used=control_flow.fallback_used,
                fallback_reason_code=control_flow.fallback_reason_code,
            )
            log_turn_completed(result)
            return finish_orchestrator_span(result)
        except HumanInputRequired as exc:
            control_flow = provider_control_flow_metadata(exc)
            result = self.result_assembler.human_input_result(
                context,
                state,
                exc.request,
                model=control_flow.model,
                fallback_used=control_flow.fallback_used,
                fallback_reason_code=control_flow.fallback_reason_code,
            )
            log_turn_completed(result)
            return finish_orchestrator_span(result)
        except ToolBudgetHardStop as exc:
            control_flow = provider_control_flow_metadata(exc)
            result = self.result_assembler.tool_budget_hard_stop_result(
                context,
                state,
                model=control_flow.model,
                fallback_used=control_flow.fallback_used,
                fallback_reason_code=control_flow.fallback_reason_code,
            )
            log_turn_completed(result)
            return finish_orchestrator_span(result)
        except AIExecutionCancelled as exc:
            if orchestrator_span is not None:
                orchestrator_span.finish(
                    status="cancelled",
                    error_code="cancelled",
                    error_message=str(exc) or "cancelled",
                    exception_type=type(exc).__name__,
                )
            raise
        except AutoExecutionBlockRequired as exc:
            if orchestrator_span is not None:
                orchestrator_span.finish(
                    status="waiting",
                    error_code="auto_execution_block_required",
                    error_message=str(exc) or "auto execution blocked",
                    exception_type=type(exc).__name__,
                )
            raise
        except ExecutionLeaseLost:
            raise
        except Exception as exc:
            logger.warning(
                "Workspace orchestrator failed run_id=%s conversation_id=%s family_id=%s error=%s",
                context.run_id,
                context.conversation_id,
                context.family_id,
                exc,
                exc_info=True,
            )
            result = SkillResult(
                text="AI 工作台执行失败，请重试。",
                status="failed",
                model=model_name(context),
                error=str(exc),
                diagnostic=str(exc),
                context_summary=self.result_assembler.orchestrator_context_summary(state),
                tool_calls=context.tool_executor.records(),
            )
            raw_code = getattr(exc, "code", None)
            safe_error_code = (
                str(raw_code).strip()
                if isinstance(raw_code, str) and raw_code.strip() and " " not in raw_code.strip()
                else "orchestrator_failed"
            )
            log_turn_completed(result)
            return finish_orchestrator_span(
                result,
                span_error_code=safe_error_code,
                exception_type=type(exc).__name__,
            )
        finally:
            context.tool_executor = root_tool_executor
        return SkillResult(
            text="AI 工作台执行轮次过多，请调整请求后重试。",
            status="failed",
            model=model_name(context),
            error="orchestrator max rounds exceeded",
        )
