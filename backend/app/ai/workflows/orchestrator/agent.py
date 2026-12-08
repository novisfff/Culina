from __future__ import annotations

from collections.abc import Callable
import inspect
import logging
from time import perf_counter
from typing import Any

from sqlalchemy.orm import Session

from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.runtime.single_turn import SingleTurnModelProvider
from app.ai.runtime.types import provider_control_flow_metadata
from app.ai.skills.base import SkillContext, SkillResult
from app.ai.skills.registry import SkillRegistry
from app.ai.skills.shared import model_name
from app.ai.workflows.compact_context import is_draft_context_artifact
from app.ai.workflows.orchestrator.completion import OrchestratorCompletionGuard
from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
from app.ai.workflows.orchestrator.loop_bridge import (
    _CancellableSingleTurnProxy,
    run_orchestrator_agent_loop,
    usage_logical_operation_id,
)
from app.ai.workflows.orchestrator.profiles import profile_state_value
from app.ai.workflows.orchestrator.results import OrchestratorResultAssembler
from app.ai.workflows.orchestrator.signatures import historical_tool_call_count, historical_tool_signatures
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
from app.services.ai_contracts.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
)
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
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
    "_CancellableSingleTurnProxy",
    "usage_logical_operation_id",
]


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
    # `build_orchestrator_conversation` serializes persisted `AITaskDraft` rows as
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
    if isinstance(context.db, Session) and context.family_id and context.run_id:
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

    def _init_run_state(
        self,
        context: SkillContext,
        injected_skill_keys: list[str] | None,
    ) -> tuple[OrchestratorRunState, Any | None, OrchestratorToolGateway]:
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
        budget_config = self.injection_manager.budget_config_for(
            active_skill_keys,
            base_budget_config,
            capability_policy,
        )
        requires_terminal_output, terminal_text_allowed = self.injection_manager.completion_policy_for(
            active_skill_keys,
            capability_policy,
        )
        trace_round_index = context.trace_round_index or 0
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
        context.trace_parent_span_id = (
            orchestrator_span.span_id if orchestrator_span is not None else context.trace_parent_span_id
        )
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
        gateway = OrchestratorToolGateway(
            context=context,
            injection_manager=self.injection_manager,
            state=state,
        )
        if initial_bundles and not context.current_run_artifacts:
            for bundle in initial_bundles:
                context.emit_progress(
                    "skill",
                    f"{bundle.key}.start",
                    f"调用「{bundle.display_name}」技能",
                    status="completed",
                )
        return state, orchestrator_span, gateway

    def _finish_turn(
        self,
        *,
        context: SkillContext,
        state: OrchestratorRunState,
        orchestrator_span: Any | None,
        trace_started_at: float,
        prompt_stats: dict[str, int],
        result: SkillResult,
        span_error_code: str | None = None,
        exception_type: str | None = None,
    ) -> SkillResult:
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
            prompt_stats["prefix_messages"],
            prompt_stats["stable_prefix_chars"],
            prompt_stats["runtime_chars"],
        )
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

    def _run_legacy_test_provider(
        self,
        *,
        context: SkillContext,
        state: OrchestratorRunState,
        gateway: OrchestratorToolGateway,
        provider_user_input: Any,
        orchestrator_span: Any | None,
        handle_message_delta: Callable[[str], None],
    ) -> ChatProviderResult:
        """Controlled adapter for scripted/test `BaseChatProvider.generate_with_tools` implementations."""
        provider_kwargs: dict[str, Any] = {
            "system": self.context_assembler.system_prompt(context, state.active_skill_keys),
            "user": provider_user_input,
            "tools": gateway.refresh_tools,
            "tool_handler": gateway.call_tool,
            "message_handler": handle_message_delta,
            "max_rounds": max(4, self.max_rounds),
        }
        sig_params = inspect.signature(self.provider.generate_with_tools).parameters
        if "tool_preview_handler" in sig_params:
            provider_kwargs["tool_preview_handler"] = gateway.preview_tool_call
        if "trace_recorder" in sig_params and context.tracer is not None:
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
        if "usage_attribution" in sig_params:
            provider_kwargs["usage_attribution"] = UsageAttribution(
                family_id=context.family_id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=context.user_id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id=usage_logical_operation_id(context),
            )
        try:
            return self.provider.generate_with_tools(**provider_kwargs)
        except (
            ApprovalRequired,
            HumanInputRequired,
            ToolBudgetHardStop,
            AIExecutionCancelled,
            AutoExecutionBlockRequired,
            ExecutionLeaseLost,
        ):
            raise
        except Exception as exc:
            return ChatProviderResult(
                text=None,
                status="failed",
                model=model_name(context),
                error=str(exc),
            )

    def _maybe_auto_package_staging_changeset(
        self,
        *,
        context: SkillContext,
        state: OrchestratorRunState,
        provider_result: ChatProviderResult,
        orchestrator_span: Any | None,
    ) -> SkillResult | None:
        """Spec §4.1 AutoPackageCheck: auto-package non-empty staging changesets before final answer."""
        if not (
            context.db is not None
            and context.run_id
            and context.conversation_id
            and not state.changeset_submitted_this_call
        ):
            return None
        pending_cs = StagingChangesetService.find_active_staging_changeset(
            context.db,
            family_id=context.family_id,
            run_id=context.run_id,
        )
        if pending_cs is None:
            return None
        staged_drafts = StagingChangesetService.load_changeset_drafts(
            context.db,
            family_id=context.family_id,
            changeset_id=pending_cs.id,
        )
        if not staged_drafts:
            return None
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
            return result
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
        return result

    def run(
        self,
        context: SkillContext,
        *,
        injected_skill_keys: list[str] | None = None,
    ) -> SkillResult:
        context.ensure_active()
        root_tool_executor = context.tool_executor
        trace_started_at = perf_counter()
        state, orchestrator_span, gateway = self._init_run_state(context, injected_skill_keys)
        prompt_stats = {
            "prefix_messages": 0,
            "stable_prefix_chars": 0,
            "runtime_chars": 0,
        }

        def finish(
            result: SkillResult,
            *,
            span_error_code: str | None = None,
            exception_type: str | None = None,
        ) -> SkillResult:
            return self._finish_turn(
                context=context,
                state=state,
                orchestrator_span=orchestrator_span,
                trace_started_at=trace_started_at,
                prompt_stats=prompt_stats,
                result=result,
                span_error_code=span_error_code,
                exception_type=exception_type,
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
            prompt_stats["prefix_messages"] = len(prefix_messages)
            prompt_stats["stable_prefix_chars"] = sum(len(message) for message in prefix_messages)
            prompt_stats["runtime_chars"] = len(runtime_payload_text)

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
                provider_result, early_result = run_orchestrator_agent_loop(
                    context=context,
                    state=state,
                    gateway=gateway,
                    context_assembler=self.context_assembler,
                    result_assembler=self.result_assembler,
                    provider=self.provider,
                    raw_provider=raw_provider,
                    single_turn=single_turn,
                    active_lease=active_lease,
                    root_tool_executor=root_tool_executor,
                    orchestrator_span=orchestrator_span,
                    provider_user_input=provider_user_input,
                    handle_message_delta=handle_message_delta,
                )
                if early_result is not None:
                    return finish(early_result)
                assert provider_result is not None
            else:
                provider_result = self._run_legacy_test_provider(
                    context=context,
                    state=state,
                    gateway=gateway,
                    provider_user_input=provider_user_input,
                    orchestrator_span=orchestrator_span,
                    handle_message_delta=handle_message_delta,
                )

            if provider_result.status in {"failed", "fallback"}:
                result = self.result_assembler.failed_result(
                    provider_result,
                    context,
                    "orchestrator provider unavailable",
                    state=state,
                )
                return finish(result)

            auto_packaged = self._maybe_auto_package_staging_changeset(
                context=context,
                state=state,
                provider_result=provider_result,
                orchestrator_span=orchestrator_span,
            )
            if auto_packaged is not None:
                return finish(auto_packaged)

            result = self.result_assembler.completed_result(provider_result, context, state)
            return finish(result)
        except ApprovalRequired as exc:
            control_flow = provider_control_flow_metadata(exc)
            result = self.result_assembler.approval_result(
                context,
                state,
                model=control_flow.model,
                fallback_used=control_flow.fallback_used,
                fallback_reason_code=control_flow.fallback_reason_code,
            )
            return finish(result)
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
            return finish(result)
        except ToolBudgetHardStop as exc:
            control_flow = provider_control_flow_metadata(exc)
            result = self.result_assembler.tool_budget_hard_stop_result(
                context,
                state,
                model=control_flow.model,
                fallback_used=control_flow.fallback_used,
                fallback_reason_code=control_flow.fallback_reason_code,
            )
            return finish(result)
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
            return finish(
                result,
                span_error_code=safe_error_code,
                exception_type=type(exc).__name__,
            )
        finally:
            context.tool_executor = root_tool_executor
