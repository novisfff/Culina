from __future__ import annotations

import logging
import inspect
from time import perf_counter

from app.ai.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
)
from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.runtime.types import provider_control_flow_metadata
from app.ai.skills.base import SkillContext, SkillResult
from app.ai.skills.registry import SkillRegistry
from app.ai.skills.shared import model_name
from app.ai.workflows.orchestrator.completion import OrchestratorCompletionGuard
from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
from app.ai.workflows.orchestrator.profiles import profile_state_value
from app.ai.workflows.orchestrator.results import OrchestratorResultAssembler
from app.ai.workflows.orchestrator.signatures import historical_tool_signatures
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.streaming import emit_visible_delta
from app.ai.workflows.orchestrator.tools import (
    DEFAULT_ORCHESTRATOR_BASE_TOOL_NAMES,
    OrchestratorToolGateway,
    SkillInjectionBundle,
    SkillInjectionManager,
)
from app.ai.workflows.runner_support.run_summary import record_route_selection
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.core.utils import create_id
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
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
            requires_terminal_output=requires_terminal_output,
            terminal_text_allowed=terminal_text_allowed,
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

        def finish_orchestrator_span(result: SkillResult) -> SkillResult:
            result.streamed_text_part_id = state.part_id if state.streamed_text else None
            if orchestrator_span is not None:
                span_status = "waiting" if result.status in {"waiting_approval", "waiting_input"} else result.status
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
                    error_code=result.error if result.status == "failed" else None,
                    error_message=result.error if result.status == "failed" else None,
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
                # These exceptions are control-flow signals raised by the
                # tool gateway and must continue to the dedicated handlers
                # below.  A Provider exception, on the other hand, is a
                # recoverable model failure and should follow the same typed
                # result path as a Provider returning ``status=failed``.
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
            log_turn_completed(result)
            return finish_orchestrator_span(result)
        finally:
            context.tool_executor = root_tool_executor
        return SkillResult(
            text="AI 工作台执行轮次过多，请调整请求后重试。",
            status="failed",
            model=model_name(context),
            error="orchestrator max rounds exceeded",
        )
