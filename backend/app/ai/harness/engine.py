"""Two-phase step-persisted `AgentLoopEngine` (Spec §4.1 & §6.2).

Executes each agent step across 3 short fenced transactions so NO DB connection
or row lock is ever held during upstream LLM streaming:
  - Tx A (`StepPrepare`): fence check, cancellation check, `provider_started=True`, commit.
  - Model Turn: stateless `SingleTurnModelProvider.stream_turn(...)` over network.
  - Tx B (`PersistAssistant`): persist `assistant_turn` + complete `tool_calls` with
    stable `tool_call_id`s, reset `provider_started=False`, commit BEFORE tool dispatch.
  - Tool Dispatch: `BoundedToolDispatcher` (parallel-safe reads via bounded global pool,
    serial stateful tools in exact order, idempotent `(run_id, tool_call_id)` recovery).
  - Tx C (`PersistToolResults`): persist tool outputs in original `tool_call_id` order,
    update `AIAgentRun.execution_state` and no-progress streak, commit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
from time import perf_counter
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
)
from app.ai.harness.dispatcher import (
    BoundedToolDispatcher,
    ToolBatchOutcome,
    ToolDispatchItem,
    ToolDispatchResult,
)
from app.ai.harness.tape import (
    OFFLOAD_FORCE_TOKEN_WATERMARK,
    TapeEntrySnapshot,
    append_tape_entries,
    append_tape_entry,
    compute_offload_watermark,
    find_existing_side_effect_receipt,
    find_unmatched_assistant_tool_calls,
    load_run_tape_snapshots,
    project_tape_to_messages,
    summarize_tool_result,
)
from app.ai.runtime.family_transport import closing_provider_stream
from app.ai.runtime.messages import offload_historical_image_blocks
from app.ai.runtime.prompt_cache import prompt_cache_request_options
from app.ai.runtime.single_turn import (
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    canonical_messages_from_prompt,
)
from app.ai.runtime.tool_argument_guard import (
    EXECUTION_STATE_KEY as TOOL_ARGUMENT_GUARD_STATE_KEY,
    ToolArgumentCircuitBreaker,
    invalid_arguments_output,
    is_argument_failure,
)
from app.ai.runtime.tooling import model_tools_for_cache_options as _model_tools_for_cache_options
from app.ai.runtime.types import (
    AssistantMessageHandler,
    ProviderUserContent,
    ToolCallHandler,
    ToolPreviewHandler,
)
from app.ai.tools.base import ToolDefinition
from app.models.domain import AIAgentRun, AIRunExecutionLease
from app.services.ai_contracts.status import is_draft_pending
from app.services.ai_operations.execution_lease import ExecutionFence, ExecutionLease, ExecutionLeaseLost
from app.services.ai_operations.run_cancellation import cancellation_wins
from app.services.ai_operations.run_steer import has_queued_steers, list_queued_steers_for_update
from app.services.model_usage.errors import ModelUsageError
from app.services.model_usage.types import UsageAttribution

logger = logging.getLogger(__name__)

MAX_ROUNDS_FINALIZATION_PROMPT = (
    "工具调用轮次已经达到上限。请不要继续调用工具；请基于已有工具结果给用户自然总结，"
    "说明已经完成的部分、尚未继续处理的部分，并提示用户可以发送“继续”来开启下一轮。"
)

# Pure skill-routing and context pre-read tools do not consume/extract visual
# content. Keep current-turn images across rounds that emit no text and only
# invoke these tools so multimodal tasks (e.g. skill.inject -> vision extraction)
# still see the uploaded photo once the domain skill is loaded.
_IMAGE_PRESERVING_PREREAD_TOOLS = frozenset(
    {
        "skill.inject",
        "kitchen.read_planning_snapshot",
        "family.read_context",
        "shopping.read",
        "inventory.read",
        "meal_plan.read_existing",
        "meal_log.read_recent",
        "recipe.read_by_id",
        "recipe.search",
        "recipe.preview_cook",
        "recipe.batch_preview_cook",
        "food.read_by_id",
        "food.search",
        "ingredient.read_by_id",
        "ingredient.search",
    }
)

NO_PROGRESS_CORRECTION_NOTE = (
    "已连续多步工具调用失败或未产生新进展。请不要重复相同调用；请更换查询或处理策略、"
    "基于已有事实总结当前情况，或调用 human.request_input 向用户确认关键信息。"
)

SOFT_STEP_FINALIZATION_NOTE = (
    "已接近本轮步骤上限。如已掌握足够信息，请尽快收敛并给出完整结果或草稿；"
    "若仍需补充关键条件，请直接向用户说明。"
)

DEFAULT_PLAN_STALE_REMINDER_WINDOW = 2


def _unfinished_plan_counts(plan_state: Any) -> tuple[int, int] | None:
    if not isinstance(plan_state, dict):
        return None
    raw_steps = plan_state.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return None
    steps = [step for step in raw_steps if isinstance(step, dict)]
    if not steps:
        return None
    total = len(steps)
    completed = sum(1 for step in steps if step.get("status") == "completed")
    terminal = sum(1 for step in steps if step.get("status") in {"completed", "skipped"})
    if terminal >= total:
        return None
    return completed, total


@dataclass(slots=True)
class AgentLoopResult:
    status: str  # completed | waiting_approval | waiting_input | cancelled | failed
    text: str | None = None
    model: str = ""
    error: str | None = None
    error_code: str | None = None
    step_count: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    execution_state: dict[str, Any] = field(default_factory=dict)
    pending_approval: dict[str, Any] | None = None
    pending_human_input: dict[str, Any] | None = None
    no_progress_interventions: int = 0


def _step_signature(tool_name: str, args: dict[str, Any], output: dict[str, Any]) -> str:
    raw = json.dumps(
        {"tool": tool_name, "args": args, "output": output},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class AgentLoopEngine:
    """Two-phase step-persisted agent execution engine backed by `ai_run_tape_entries`."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session],
        provider: SingleTurnModelProvider,
        lease: ExecutionLease,
        family_id: str,
        run_id: str,
        conversation_id: str | None,
        system_prompt_builder: Callable[[dict[str, Any]], str],
        user_input_builder: Callable[[dict[str, Any]], ProviderUserContent],
        tools_provider: Callable[[dict[str, Any]], list[ToolDefinition]],
        tool_handler: ToolCallHandler,
        parallel_read_handler: Callable[[ToolDispatchItem], dict[str, Any]] | None = None,
        message_handler: AssistantMessageHandler | None = None,
        reasoning_delta_handler: Callable[[int, str], None] | None = None,
        reasoning_done_handler: Callable[[int, str, int], None] | None = None,
        tool_preview_handler: ToolPreviewHandler | None = None,
        soft_step_limit: int = 24,
        hard_step_limit: int = 40,
        no_progress_window: int = 6,
        plan_stale_reminder_window: int = DEFAULT_PLAN_STALE_REMINDER_WINDOW,
        temperature: float | None = 0.0,
        strict_tools: bool = False,
        enable_thinking: bool | None = None,
        reasoning_effort: str | None = None,
        reasoning_summary: str | None = None,
        send_explicit_none_effort: bool = False,
        trace_recorder: Any | None = None,
        trace_request_options: dict[str, Any] | None = None,
        usage_attribution: UsageAttribution | None = None,
        global_read_concurrency: int | None = None,
        per_run_read_concurrency: int | None = None,
        on_after_tx_a: Callable[[int], None] | None = None,
        on_after_tx_b: Callable[[int, list[dict[str, Any]]], None] | None = None,
        on_after_tx_c: Callable[[int, list[ToolDispatchResult]], None] | None = None,
        on_parallel_chunk_done: Callable[[list[ToolDispatchResult]], None] | None = None,
        on_steer_consumed: Callable[[int, list[dict[str, Any]]], None] | None = None,
        offloading_enabled: bool = True,
    ) -> None:
        if lease.family_id != family_id or lease.run_id != run_id:
            raise ValueError(
                f"ExecutionLease mismatch: lease=({lease.family_id}, {lease.run_id}) "
                f"!= target=({family_id}, {run_id})"
            )
        self.session_factory = session_factory
        self.provider = provider
        self.lease = lease
        self.family_id = family_id
        self.run_id = run_id
        self.conversation_id = conversation_id
        self.system_prompt_builder = system_prompt_builder
        self.user_input_builder = user_input_builder
        self.tools_provider = tools_provider
        self.tool_handler = tool_handler
        self.parallel_read_handler = parallel_read_handler
        self.message_handler = message_handler
        self.reasoning_delta_handler = reasoning_delta_handler
        self.reasoning_done_handler = reasoning_done_handler
        self.tool_preview_handler = tool_preview_handler
        self.soft_step_limit = max(1, int(soft_step_limit))
        self.hard_step_limit = max(self.soft_step_limit, int(hard_step_limit))
        self.no_progress_window = max(2, int(no_progress_window))
        self.plan_stale_reminder_window = max(1, int(plan_stale_reminder_window))
        self.temperature = temperature
        self.strict_tools = strict_tools
        self.enable_thinking = enable_thinking
        self.reasoning_effort = reasoning_effort
        self.reasoning_summary = reasoning_summary
        self.send_explicit_none_effort = send_explicit_none_effort
        self.trace_recorder = trace_recorder
        self.trace_request_options = dict(trace_request_options or {})
        self.usage_attribution = usage_attribution
        self.global_read_concurrency = global_read_concurrency
        self.per_run_read_concurrency = per_run_read_concurrency
        self.on_after_tx_a = on_after_tx_a
        self.on_after_tx_b = on_after_tx_b
        self.on_after_tx_c = on_after_tx_c
        self.on_parallel_chunk_done = on_parallel_chunk_done
        self.on_steer_consumed = on_steer_consumed
        self.offloading_enabled = bool(offloading_enabled)

    def run(self) -> AgentLoopResult:
        is_responses = self.provider.capabilities.protocol == "openai_responses"
        trace_mode = "responses_stream" if is_responses else "stream"
        id_prefix = "call" if is_responses else "tool_call"

        requested_calls: list[dict[str, Any]] = []
        seen_signatures: set[str] = set()
        text_parts: list[str] = []

        # 0. Crash-recovery pre-check (Cancellation -> Breakpoint 1 -> Completed Tx B -> Breakpoint 2/3):
        #    Inspect lease & tape inside one short fenced transaction BEFORE issuing any LLM turn.
        recovery_interruption = self._initial_recovery_check(
            requested_calls=requested_calls,
            seen_signatures=seen_signatures,
        )
        if recovery_interruption is not None:
            return recovery_interruption

        while True:
            # --- Transaction A: StepPrepare ---
            tx_a = self._tx_a_step_prepare()
            if tx_a["cancelled"]:
                return AgentLoopResult(
                    status="cancelled",
                    model=self.provider.model_name,
                    step_count=tx_a["step_index"],
                    tool_calls=requested_calls,
                    execution_state=tx_a["execution_state"],
                )
            if tx_a["exceeded_hard_limit"]:
                execution_state = tx_a["execution_state"]
                return AgentLoopResult(
                    status="failed",
                    model=self.provider.model_name,
                    error=f"agent loop exceeded hard_step_limit={self.hard_step_limit}",
                    error_code="max_steps_exceeded",
                    step_count=tx_a["step_index"],
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                    no_progress_interventions=int(execution_state.get("noProgressInterventions") or 0),
                )
            step_index: int = tx_a["step_index"]
            execution_state: dict[str, Any] = tx_a["execution_state"]
            tape_messages: list[dict[str, Any]] = tx_a["tape_messages"]
            has_tape_entries: bool = tx_a["has_tape_entries"]
            used_call_ids: set[str] = tx_a["used_call_ids"]
            next_synthetic_seq: int = tx_a["next_synthetic_seq"]
            consumed_steers: list[dict[str, Any]] = tx_a.get("consumed_steers") or []

            if consumed_steers and self.on_steer_consumed is not None:
                self.on_steer_consumed(step_index, consumed_steers)

            if self.on_after_tx_a is not None:
                self.on_after_tx_a(step_index)

            # --- Model Turn (ZERO DB connection / row lock held!) ---
            finalization_round = step_index == self.hard_step_limit and bool(requested_calls or has_tape_entries)
            current_tools = [] if finalization_round else list(self.tools_provider(execution_state))
            system_prompt = self.system_prompt_builder(execution_state)
            user_input = self.user_input_builder(execution_state)
            canonical_base = canonical_messages_from_prompt(
                system_prompt,
                user_input,
                supports_vision=self.provider.capabilities.supports_vision,
            )
            round_messages = [*canonical_base, *tape_messages]
            if execution_state.get("imagesOffloaded"):
                round_messages = offload_historical_image_blocks(round_messages)
            if finalization_round:
                round_messages.append({"role": "user", "content": MAX_ROUNDS_FINALIZATION_PROMPT})
            elif step_index == self.soft_step_limit and self.soft_step_limit < self.hard_step_limit:
                round_messages.append({"role": "user", "content": SOFT_STEP_FINALIZATION_NOTE})

            model_tools = _model_tools_for_cache_options(
                self.provider,
                current_tools,
                strict_tools=self.strict_tools,
            )
            cache_options = prompt_cache_request_options(
                model_name=self.provider.model_name,
                prompt_cache_enabled=self.provider.capabilities.supports_prompt_cache,
                provider_protocol=self.provider.trace_protocol_name,
                system=system_prompt,
                user=user_input,
                model_tools=model_tools,
            )
            round_trace_options: dict[str, Any] = {
                "roundIndex": step_index,
                "attemptIndex": 1,
                "softStepLimit": self.soft_step_limit,
                "hardStepLimit": self.hard_step_limit,
                "finalizationRound": finalization_round,
                **self.trace_request_options,
            }

            turn_result: SingleTurnResult | None = None
            reasoning_parts: list[str] = []
            reasoning_started_at: float | None = None
            reasoning_closed = False
            lease_lost = False
            active_stream: Any = None

            def _close_reasoning_if_open(stream_obj: Any, *, suppress_non_lease_errors: bool = False) -> None:
                nonlocal reasoning_closed, lease_lost
                if reasoning_closed or not reasoning_parts:
                    return
                reasoning_closed = True
                if self.reasoning_done_handler is None:
                    return
                duration_ms = (
                    max(0, int((perf_counter() - reasoning_started_at) * 1000))
                    if reasoning_started_at is not None
                    else 0
                )
                try:
                    self.reasoning_done_handler(
                        step_index,
                        "".join(reasoning_parts),
                        duration_ms,
                    )
                except ExecutionLeaseLost as lease_exc:
                    lease_lost = True
                    throw_fn = getattr(stream_obj, "throw", None)
                    if callable(throw_fn):
                        try:
                            throw_fn(lease_exc)
                        except ExecutionLeaseLost:
                            pass
                    raise
                except Exception:
                    if not suppress_non_lease_errors:
                        raise

            try:
                stream = self.provider.stream_turn(
                    SingleTurnRequest(
                        messages=round_messages,
                        tools=current_tools,
                        temperature=self.temperature,
                        strict_tools=self.strict_tools,
                        stream=True,
                        prompt_cache_options=cache_options,
                        trace_recorder=self.trace_recorder,
                        trace_mode=trace_mode,
                        trace_round=step_index,
                        trace_attempt=1,
                        trace_request_options=round_trace_options,
                        usage_attribution=self.usage_attribution,
                        enable_thinking=self.enable_thinking,
                        reasoning_effort=self.reasoning_effort,
                        reasoning_summary=self.reasoning_summary,
                        send_explicit_none_effort=self.send_explicit_none_effort,
                    )
                )
                active_stream = stream
                with closing_provider_stream(stream):
                    for event in stream:
                        if event.kind == "reasoning_delta" and event.text:
                            if reasoning_started_at is None:
                                reasoning_started_at = perf_counter()
                            # Re-open close guard if a follow-up reasoning segment arrives
                            # in the same step so it is guaranteed to be closed cleanly.
                            reasoning_closed = False
                            reasoning_parts.append(event.text)
                            try:
                                if self.reasoning_delta_handler is not None:
                                    self.reasoning_delta_handler(step_index, event.text)
                            except ExecutionLeaseLost as lease_exc:
                                lease_lost = True
                                throw_fn = getattr(stream, "throw", None)
                                if callable(throw_fn):
                                    try:
                                        throw_fn(lease_exc)
                                    except ExecutionLeaseLost:
                                        pass
                                raise
                        elif event.kind == "text_delta" and event.text:
                            _close_reasoning_if_open(stream)
                            text_parts.append(event.text)
                            try:
                                if self.message_handler is not None:
                                    self.message_handler(event.text)
                            except ExecutionLeaseLost as lease_exc:
                                lease_lost = True
                                throw_fn = getattr(stream, "throw", None)
                                if callable(throw_fn):
                                    try:
                                        throw_fn(lease_exc)
                                    except ExecutionLeaseLost:
                                        pass
                                raise
                        elif event.kind == "tool_call_preview":
                            _close_reasoning_if_open(stream)
                        elif event.kind == "turn_completed" and event.result is not None:
                            _close_reasoning_if_open(stream)
                            turn_result = event.result
            except ExecutionLeaseLost:
                lease_lost = True
                raise
            except AIExecutionCancelled:
                raise
            except ModelUsageError as exc:
                self._clear_provider_started()
                return AgentLoopResult(
                    status="failed",
                    model=self.provider.model_name,
                    error=exc.code,
                    error_code=exc.code,
                    step_count=step_index,
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                )
            except Exception as exc:
                # Keep provider_started=True on unknown transport/provider error so
                # conservative recovery knows a billable request was dispatched.
                logger.warning(
                    "AgentLoopEngine model turn failed run_id=%s step=%s model=%s error=%s",
                    self.run_id,
                    step_index,
                    self.provider.model_name,
                    exc,
                    exc_info=True,
                )
                return AgentLoopResult(
                    status="failed",
                    model=self.provider.model_name,
                    error=str(exc),
                    error_code="provider_turn_failed",
                    step_count=step_index,
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                )
            finally:
                if not lease_lost:
                    _close_reasoning_if_open(active_stream, suppress_non_lease_errors=True)

            if turn_result is None or (not turn_result.text.strip() and not turn_result.tool_calls):
                self._clear_provider_started()
                return AgentLoopResult(
                    status="failed",
                    model=self.provider.model_name,
                    error="empty model response",
                    error_code="empty_model_response",
                    step_count=step_index,
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                )

            resolved_calls: list[dict[str, Any]] = []
            for call in turn_result.tool_calls:
                # Provider tool_call_id must fit VARCHAR(128) cleanly and have no
                # trailing whitespace (MySQL utf8mb4_bin PAD SPACE compares 'a' == 'a ').
                raw_id = call.id or ""
                invalid_storage_id = (
                    not raw_id
                    or len(raw_id) > 128
                    or raw_id != raw_id.rstrip()
                )
                if invalid_storage_id or call.synthetic_id or raw_id in used_call_ids:
                    while f"{id_prefix}_{next_synthetic_seq}" in used_call_ids:
                        next_synthetic_seq += 1
                    call_id = f"{id_prefix}_{next_synthetic_seq}"
                    next_synthetic_seq += 1
                else:
                    call_id = raw_id
                used_call_ids.add(call_id)
                resolved_calls.append(
                    {
                        "id": call_id,
                        "name": call.name,
                        "modelName": call.model_name,
                        "args": dict(call.args),
                        **({"raw": call.raw} if call.raw is not None else {}),
                        **({"argsError": call.args_error} if call.args_error else {}),
                        **({"argsRepairs": list(call.args_repairs)} if call.args_repairs else {}),
                    }
                )

            finalization_rejected = bool(finalization_round and resolved_calls)
            persisted_calls = [] if finalization_rejected else resolved_calls

            # --- Transaction B: PersistAssistant (MUST commit BEFORE tool dispatch!) ---
            tx_b_cancelled, execution_state, pending_steer_after_turn = self._tx_b_persist_assistant(
                step_index=step_index,
                turn_result=turn_result,
                resolved_calls=persisted_calls,
                next_synthetic_seq=next_synthetic_seq,
                execution_state=execution_state,
                terminal_error_code="max_steps_exceeded" if finalization_rejected else None,
            )
            if tx_b_cancelled:
                return AgentLoopResult(
                    status="cancelled",
                    model=self.provider.model_name,
                    step_count=step_index,
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                )
            if self.on_after_tx_b is not None:
                self.on_after_tx_b(step_index, persisted_calls)

            if finalization_rejected:
                return AgentLoopResult(
                    status="failed",
                    model=self.provider.model_name,
                    error=f"agent loop exceeded hard_step_limit={self.hard_step_limit}",
                    error_code="max_steps_exceeded",
                    step_count=step_index,
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                    no_progress_interventions=int(execution_state.get("noProgressInterventions") or 0),
                )
            if not resolved_calls:
                if pending_steer_after_turn and step_index < self.hard_step_limit:
                    continue
                final_text = "".join(text_parts).strip() or turn_result.text.strip() or None
                return AgentLoopResult(
                    status="completed",
                    text=final_text,
                    model=self.provider.model_name,
                    step_count=step_index,
                    tool_calls=requested_calls,
                    execution_state=execution_state,
                    no_progress_interventions=int(execution_state.get("noProgressInterventions") or 0),
                )

            # --- Tool Dispatch + Transaction C: PersistToolResults ---
            interruption = self._dispatch_and_persist_step(
                step_index=step_index,
                resolved_calls=resolved_calls,
                current_tools=current_tools,
                execution_state=execution_state,
                requested_calls=requested_calls,
                seen_signatures=seen_signatures,
            )
            if interruption is not None:
                return interruption

    @staticmethod
    def _rebuild_seen_signatures(entries: list[TapeEntrySnapshot]) -> set[str]:
        args_by_call_id: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if entry.entry_type == "assistant_turn":
                raw_calls = entry.content_json.get("toolCalls")
                if isinstance(raw_calls, list):
                    for call in raw_calls:
                        if isinstance(call, dict) and call.get("id"):
                            args_by_call_id[str(call["id"])] = (
                                dict(call["args"]) if isinstance(call.get("args"), dict) else {}
                            )
        signatures: set[str] = set()
        for entry in entries:
            if entry.entry_type not in {"tool_result", "skill_injection"}:
                continue
            status = str(entry.content_json.get("status") or "")
            if status in {"waiting_approval", "waiting_input", "budget_stopped", "skipped_due_to_interrupt"}:
                continue
            output = entry.content_json.get("output")
            output_dict = output if isinstance(output, dict) else {"value": output}
            call_args = args_by_call_id.get(str(entry.tool_call_id or ""), {})
            signatures.add(_step_signature(str(entry.tool_name or ""), call_args, output_dict))
        return signatures

    @staticmethod
    def _reconstruct_tool_calls(entries: list[TapeEntrySnapshot]) -> list[dict[str, Any]]:
        reconstructed: list[dict[str, Any]] = []
        for entry in entries:
            if entry.entry_type != "assistant_turn":
                continue
            raw_calls = entry.content_json.get("toolCalls")
            if not isinstance(raw_calls, list):
                continue
            for call in raw_calls:
                if isinstance(call, dict) and call.get("id"):
                    reconstructed.append(
                        {
                            "id": str(call["id"]),
                            "name": str(call.get("name") or ""),
                            "args": dict(call["args"]) if isinstance(call.get("args"), dict) else {},
                        }
                    )
        return reconstructed

    @staticmethod
    def _pending_interrupt_from_tape(
        entries: list[TapeEntrySnapshot],
        execution_state: dict[str, Any],
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Return `(waiting_status, payload)` if run is still paused without a matching user outcome."""
        last_waiting_approval_seq = -1
        last_waiting_approval_payload: dict[str, Any] = {}
        last_waiting_approval_id = ""
        last_approval_outcome_seq = -1
        resolved_approval_ids: set[str] = set()
        last_waiting_input_seq = -1
        last_waiting_input_payload: dict[str, Any] = {}
        last_waiting_input_id = ""
        last_input_outcome_seq = -1
        resolved_input_ids: set[str] = set()

        for entry in entries:
            if entry.entry_type == "tool_result":
                st = str(entry.content_json.get("status") or "")
                out = entry.content_json.get("output") if isinstance(entry.content_json.get("output"), dict) else {}
                if st == "waiting_approval":
                    last_waiting_approval_seq = entry.seq
                    last_waiting_approval_payload = dict(out.get("draft") or out)
                    approval_obj = out.get("approval") if isinstance(out.get("approval"), dict) else {}
                    last_waiting_approval_id = str(
                        approval_obj.get("id")
                        or out.get("approvalId")
                        or out.get("approval_id")
                        or last_waiting_approval_payload.get("approvalId")
                        or last_waiting_approval_payload.get("approval_id")
                        or ""
                    ).strip()
                elif st == "waiting_input":
                    last_waiting_input_seq = entry.seq
                    last_waiting_input_payload = dict(out.get("request") or out)
                    last_waiting_input_id = str(
                        last_waiting_input_payload.get("id")
                        or out.get("requestId")
                        or ""
                    ).strip()
            elif entry.entry_type == "approval_outcome":
                last_approval_outcome_seq = entry.seq
                resolved_id = str(entry.content_json.get("approvalId") or "").strip()
                if resolved_id:
                    resolved_approval_ids.add(resolved_id)
            elif entry.entry_type == "human_input_outcome":
                last_input_outcome_seq = entry.seq
                resolved_req_id = str(entry.content_json.get("requestId") or "").strip()
                if resolved_req_id:
                    resolved_input_ids.add(resolved_req_id)

        approval_pending = last_waiting_approval_seq > last_approval_outcome_seq and (
            not last_waiting_approval_id or last_waiting_approval_id not in resolved_approval_ids
        )
        if approval_pending:
            return "waiting_approval", last_waiting_approval_payload
        input_pending = last_waiting_input_seq > last_input_outcome_seq and (
            not last_waiting_input_id or last_waiting_input_id not in resolved_input_ids
        )
        if input_pending:
            return "waiting_input", last_waiting_input_payload
        if execution_state.get("pendingApproval") and last_approval_outcome_seq < 0 and not resolved_approval_ids:
            return "waiting_approval", {}
        if execution_state.get("pendingHumanInput") and last_input_outcome_seq < 0 and not resolved_input_ids:
            return "waiting_input", {}
        return None, None

    def _initial_recovery_check(
        self,
        *,
        requested_calls: list[dict[str, Any]],
        seen_signatures: set[str],
    ) -> AgentLoopResult | None:
        with self.session_factory() as db:
            fence = ExecutionFence(db, self.lease)
            fence.install()
            try:
                fence.check(force=True)
                run = db.scalar(
                    select(AIAgentRun)
                    .where(
                        AIAgentRun.id == self.run_id,
                        AIAgentRun.family_id == self.family_id,
                    )
                    .with_for_update()
                )
                if run is None:
                    raise LookupError(f"AI agent run not found: {self.run_id}")
                if run.conversation_id is not None:
                    if self.conversation_id is not None and self.conversation_id != run.conversation_id:
                        raise ValueError(
                            f"conversation_id mismatch: engine={self.conversation_id} != run={run.conversation_id}"
                        )
                    self.conversation_id = run.conversation_id
                execution_state = dict(run.execution_state or {})
                current_step = int(execution_state.get("currentStepIndex") or 0)
                if cancellation_wins(db, run=run):
                    db.rollback()
                    return AgentLoopResult(
                        status="cancelled",
                        model=self.provider.model_name,
                        step_count=current_step,
                        tool_calls=requested_calls,
                        execution_state=execution_state,
                    )

                lease_row = db.scalar(
                    select(AIRunExecutionLease).where(
                        AIRunExecutionLease.run_id == self.lease.run_id,
                        AIRunExecutionLease.family_id == self.lease.family_id,
                        AIRunExecutionLease.worker_id == self.lease.worker_id,
                        AIRunExecutionLease.fencing_token == self.lease.fencing_token,
                    )
                )
                if lease_row is not None and bool(lease_row.provider_started):
                    # Breakpoint 1: a prior billable provider turn was started and never
                    # reached Tx B. Fail closed conservatively instead of re-billing.
                    db.rollback()
                    return AgentLoopResult(
                        status="failed",
                        model=self.provider.model_name,
                        error="prior billable provider turn outcome is unknown; manual retry required",
                        error_code="execution_outcome_unknown",
                        step_count=current_step,
                        tool_calls=requested_calls,
                        execution_state=execution_state,
                        no_progress_interventions=int(execution_state.get("noProgressInterventions") or 0),
                    )

                tape_snapshots = load_run_tape_snapshots(db, family_id=self.family_id, run_id=self.run_id)
                seen_signatures.update(self._rebuild_seen_signatures(tape_snapshots))
                prior_tool_calls = self._reconstruct_tool_calls(tape_snapshots)
                requested_calls.extend(prior_tool_calls)

                terminal_err = str(execution_state.get("terminalErrorCode") or "")
                if terminal_err == "max_steps_exceeded":
                    db.rollback()
                    return AgentLoopResult(
                        status="failed",
                        model=self.provider.model_name,
                        error=f"agent loop exceeded hard_step_limit={self.hard_step_limit}",
                        error_code="max_steps_exceeded",
                        step_count=current_step,
                        tool_calls=requested_calls,
                        execution_state=execution_state,
                        no_progress_interventions=int(execution_state.get("noProgressInterventions") or 0),
                    )

                paused_status, paused_payload = self._pending_interrupt_from_tape(tape_snapshots, execution_state)
                if paused_status == "waiting_approval":
                    db.rollback()
                    return AgentLoopResult(
                        status="waiting_approval",
                        model=self.provider.model_name,
                        step_count=current_step,
                        tool_calls=requested_calls,
                        execution_state=execution_state,
                        pending_approval=paused_payload or {},
                    )
                if paused_status == "waiting_input":
                    db.rollback()
                    return AgentLoopResult(
                        status="waiting_input",
                        model=self.provider.model_name,
                        step_count=current_step,
                        tool_calls=requested_calls,
                        execution_state=execution_state,
                        pending_human_input=paused_payload or {},
                    )

                if tape_snapshots:
                    last_entry = tape_snapshots[-1]
                    if last_entry.entry_type == "assistant_turn":
                        raw_calls = last_entry.content_json.get("toolCalls")
                        last_text = str(last_entry.content_json.get("text") or "").strip()
                        step_reached = max(current_step, int(last_entry.step_index))
                        can_continue_for_steer = (
                            not bool(execution_state.get("steerClosed"))
                            and step_reached < self.hard_step_limit
                            and has_queued_steers(db, family_id=self.family_id, run_id=self.run_id)
                        )
                        if (
                            (not isinstance(raw_calls, list) or not raw_calls)
                            and last_text
                            and not can_continue_for_steer
                        ):
                            # Combine all persisted assistant_turn text segments for full parity.
                            all_text = "".join(
                                str(e.content_json.get("text") or "")
                                for e in tape_snapshots
                                if e.entry_type == "assistant_turn"
                            ).strip() or last_text
                            db.rollback()
                            return AgentLoopResult(
                                status="completed",
                                text=all_text,
                                model=self.provider.model_name,
                                step_count=max(current_step, int(last_entry.step_index)),
                                tool_calls=requested_calls,
                                execution_state=execution_state,
                                no_progress_interventions=int(execution_state.get("noProgressInterventions") or 0),
                            )

                pending_step, pending_calls = find_unmatched_assistant_tool_calls(tape_snapshots)
                db.rollback()
            finally:
                fence.remove()

        if pending_step is None or not pending_calls:
            return None

        current_tools = list(self.tools_provider(execution_state))
        return self._dispatch_and_persist_step(
            step_index=pending_step,
            resolved_calls=pending_calls,
            current_tools=current_tools,
            execution_state=execution_state,
            requested_calls=requested_calls,
            seen_signatures=seen_signatures,
        )

    def _tx_a_step_prepare(self) -> dict[str, Any]:
        with self.session_factory() as db:
            fence = ExecutionFence(db, self.lease)
            fence.install()
            try:
                fence.check(force=True)
                run = db.scalar(
                    select(AIAgentRun)
                    .where(
                        AIAgentRun.id == self.run_id,
                        AIAgentRun.family_id == self.family_id,
                    )
                    .with_for_update()
                )
                if run is None:
                    raise LookupError(f"AI agent run not found: {self.run_id}")
                execution_state = dict(run.execution_state or {})
                current_step = int(execution_state.get("currentStepIndex") or 0)
                if cancellation_wins(db, run=run):
                    db.rollback()
                    return {
                        "cancelled": True,
                        "exceeded_hard_limit": False,
                        "step_index": current_step,
                        "execution_state": execution_state,
                        "tape_messages": [],
                        "has_tape_entries": False,
                        "used_call_ids": set(),
                        "next_synthetic_seq": 1,
                    }
                next_step = current_step + 1
                if next_step > self.hard_step_limit:
                    db.rollback()
                    return {
                        "cancelled": False,
                        "exceeded_hard_limit": True,
                        "step_index": current_step,
                        "execution_state": execution_state,
                        "tape_messages": [],
                        "has_tape_entries": False,
                        "used_call_ids": set(),
                        "next_synthetic_seq": int(execution_state.get("nextSyntheticCallSeq") or 1),
                    }
                execution_state["currentStepIndex"] = next_step
                execution_state.pop("pendingApproval", None)
                execution_state.pop("pendingHumanInput", None)
                execution_state.pop("steerClosed", None)
                run.execution_state = execution_state

                # Atomically claim any queued mid-run steer instructions into Tape (Spec §4.1 & §6.4).
                consumed_steers: list[dict[str, Any]] = []
                queued_steers = list_queued_steers_for_update(
                    db,
                    family_id=self.family_id,
                    run_id=self.run_id,
                )
                for steer in queued_steers:
                    steer_entry = append_tape_entry(
                        db,
                        family_id=self.family_id,
                        run_id=self.run_id,
                        conversation_id=self.conversation_id,
                        step_index=next_step,
                        entry_type="steer_input",
                        role="user",
                        content_json={
                            "steerId": steer.id,
                            "clientMessageId": steer.client_message_id,
                            "userId": steer.user_id,
                            "text": f"[运行中补充指令] {steer.content}",
                        },
                    )
                    steer.status = "consumed"
                    steer.consumed_at_step = next_step
                    steer.consumed_tape_seq = int(steer_entry.seq)
                    consumed_steers.append(
                        {
                            "id": steer.id,
                            "content": steer.content,
                            "tapeSeq": int(steer_entry.seq),
                        }
                    )
                if consumed_steers and isinstance(execution_state.get(TOOL_ARGUMENT_GUARD_STATE_KEY), dict):
                    # A user steer may supply the missing information: give every
                    # tool a fresh consecutive-failure budget (open circuits stay open).
                    # Rebind a fresh dict so SQLAlchemy always marks the JSON column dirty.
                    guard = ToolArgumentCircuitBreaker.from_execution_state(execution_state)
                    guard.reset_streaks()
                    execution_state = {
                        **execution_state,
                        TOOL_ARGUMENT_GUARD_STATE_KEY: guard.to_state(),
                    }
                    run.execution_state = execution_state

                db.execute(
                    update(AIRunExecutionLease)
                    .where(
                        AIRunExecutionLease.run_id == self.lease.run_id,
                        AIRunExecutionLease.family_id == self.lease.family_id,
                        AIRunExecutionLease.worker_id == self.lease.worker_id,
                        AIRunExecutionLease.fencing_token == self.lease.fencing_token,
                    )
                    .values(provider_started=True)
                )
                tape_snapshots = load_run_tape_snapshots(db, family_id=self.family_id, run_id=self.run_id)
                prev_offload_step = int(execution_state.get("offloadedThroughStep") or 0)
                if self.offloading_enabled:
                    input_budget = getattr(
                        getattr(self.provider, "capabilities", None),
                        "effective_input_budget_tokens",
                        None,
                    )
                    force_watermark = OFFLOAD_FORCE_TOKEN_WATERMARK
                    if isinstance(input_budget, int) and input_budget > 0:
                        force_watermark = min(
                            OFFLOAD_FORCE_TOKEN_WATERMARK,
                            max(1000, int(input_budget * 0.25)),
                        )
                    next_offload_step = compute_offload_watermark(
                        tape_snapshots,
                        current_step_index=next_step,
                        previous_offload_through_step=prev_offload_step,
                        force_token_watermark=force_watermark,
                    )
                    if next_offload_step != prev_offload_step:
                        execution_state["offloadedThroughStep"] = next_offload_step
                        run.execution_state = execution_state
                else:
                    next_offload_step = 0
                tape_messages = project_tape_to_messages(
                    tape_snapshots,
                    offload_through_step=next_offload_step,
                )
                has_tape_entries = bool(tape_snapshots)
                used_call_ids = {
                    str(entry.tool_call_id)
                    for entry in tape_snapshots
                    if entry.tool_call_id
                }
                for entry in tape_snapshots:
                    if entry.entry_type == "assistant_turn":
                        for call in entry.content_json.get("toolCalls") or []:
                            if isinstance(call, dict) and call.get("id"):
                                used_call_ids.add(str(call["id"]))
                next_synthetic_seq = int(execution_state.get("nextSyntheticCallSeq") or 1)
                db.commit()
                return {
                    "cancelled": False,
                    "exceeded_hard_limit": False,
                    "step_index": next_step,
                    "execution_state": execution_state,
                    "tape_messages": tape_messages,
                    "has_tape_entries": has_tape_entries,
                    "used_call_ids": used_call_ids,
                    "next_synthetic_seq": next_synthetic_seq,
                    "consumed_steers": consumed_steers,
                }
            finally:
                fence.remove()

    def _clear_provider_started(self) -> None:
        with self.session_factory() as db:
            fence = ExecutionFence(db, self.lease)
            fence.install()
            try:
                fence.check(force=True)
                db.execute(
                    update(AIRunExecutionLease)
                    .where(
                        AIRunExecutionLease.run_id == self.lease.run_id,
                        AIRunExecutionLease.family_id == self.lease.family_id,
                        AIRunExecutionLease.worker_id == self.lease.worker_id,
                        AIRunExecutionLease.fencing_token == self.lease.fencing_token,
                    )
                    .values(provider_started=False)
                )
                db.commit()
            finally:
                fence.remove()

    def _tx_b_persist_assistant(
        self,
        *,
        step_index: int,
        turn_result: SingleTurnResult,
        resolved_calls: list[dict[str, Any]],
        next_synthetic_seq: int,
        execution_state: dict[str, Any],
        terminal_error_code: str | None = None,
    ) -> tuple[bool, dict[str, Any], bool]:
        with self.session_factory() as db:
            fence = ExecutionFence(db, self.lease)
            fence.install()
            try:
                fence.check(force=True)
                run = db.scalar(
                    select(AIAgentRun)
                    .where(
                        AIAgentRun.id == self.run_id,
                        AIAgentRun.family_id == self.family_id,
                    )
                    .with_for_update()
                )
                if run is None:
                    raise LookupError(f"AI agent run not found: {self.run_id}")
                fresh_state = dict(run.execution_state or {})
                if cancellation_wins(db, run=run):
                    db.execute(
                        update(AIRunExecutionLease)
                        .where(
                            AIRunExecutionLease.run_id == self.lease.run_id,
                            AIRunExecutionLease.family_id == self.lease.family_id,
                            AIRunExecutionLease.worker_id == self.lease.worker_id,
                            AIRunExecutionLease.fencing_token == self.lease.fencing_token,
                        )
                        .values(provider_started=False)
                    )
                    db.commit()
                    return True, fresh_state, False
                append_tape_entry(
                    db,
                    family_id=self.family_id,
                    run_id=self.run_id,
                    conversation_id=self.conversation_id,
                    step_index=step_index,
                    entry_type="assistant_turn",
                    role="assistant",
                    content_json={
                        "text": turn_result.text or "",
                        "reasoningItems": list(turn_result.reasoning_items or []),
                        "toolCalls": resolved_calls,
                        "reportedModel": turn_result.reported_model,
                        "providerRequestId": turn_result.provider_request_id,
                    },
                )
                db.execute(
                    update(AIRunExecutionLease)
                    .where(
                        AIRunExecutionLease.run_id == self.lease.run_id,
                        AIRunExecutionLease.family_id == self.lease.family_id,
                        AIRunExecutionLease.worker_id == self.lease.worker_id,
                        AIRunExecutionLease.fencing_token == self.lease.fencing_token,
                    )
                    .values(provider_started=False)
                )
                fresh_state["currentStepIndex"] = step_index
                fresh_state["nextSyntheticCallSeq"] = next_synthetic_seq
                if terminal_error_code:
                    fresh_state["terminalErrorCode"] = terminal_error_code
                pending_steer = (
                    not resolved_calls
                    and not terminal_error_code
                    and step_index < self.hard_step_limit
                    and has_queued_steers(db, family_id=self.family_id, run_id=self.run_id)
                )
                if not resolved_calls and not pending_steer:
                    fresh_state["steerClosed"] = True
                run.execution_state = fresh_state
                db.commit()
                return False, fresh_state, pending_steer
            finally:
                fence.remove()

    def _dispatch_and_persist_step(
        self,
        *,
        step_index: int,
        resolved_calls: list[dict[str, Any]],
        current_tools: list[ToolDefinition],
        execution_state: dict[str, Any],
        requested_calls: list[dict[str, Any]],
        seen_signatures: set[str],
    ) -> AgentLoopResult | None:
        tools_by_name = {definition.name: definition for definition in current_tools}
        guard = ToolArgumentCircuitBreaker.from_execution_state(execution_state)
        synthetic_results: dict[str, ToolDispatchResult] = {}
        synthetic_previews_by_id: dict[str, tuple[str, str, str]] = {}
        # Inspect durable side-effect receipts in a short read-only session first
        # and close it BEFORE emitting previews or dispatching tools so no DB
        # connection is held across tool_preview_handler or tool execution.
        recovered_results: dict[str, ToolDispatchResult] = {}
        pending_specs: list[tuple[int, str, str, str, dict[str, Any], dict[str, Any] | None]] = []
        recovered_approval_item: ToolDispatchItem | None = None
        recovered_approval_exc: ApprovalRequired | None = None

        with self.session_factory() as check_db:
            db_bind = check_db.get_bind()
            for index, call in enumerate(resolved_calls):
                call_id = str(call["id"])
                name = str(call["name"])
                model_name = str(call.get("modelName") or name)
                args = dict(call.get("args") or {})
                requested_calls.append({"id": call_id, "name": name, "args": args})
                if recovered_approval_item is not None:
                    # A prior call in this batch already persisted a pending approval
                    # draft before crash; NEVER execute trailing calls after it.
                    continue
                receipt = find_existing_side_effect_receipt(
                    check_db,
                    family_id=self.family_id,
                    run_id=self.run_id,
                    tool_call_id=call_id,
                )
                if receipt is not None:
                    if (
                        receipt.get("recoveredFrom") == "ai_task_draft"
                        and is_draft_pending(receipt.get("status"))
                        and not receipt.get("staged")
                    ):
                        recovered_approval_item = ToolDispatchItem(
                            call_id=call_id,
                            name=name,
                            model_name=model_name,
                            args=args,
                            definition=tools_by_name.get(name),
                            raw=call.get("raw") if isinstance(call.get("raw"), dict) else None,
                        )
                        recovered_approval_exc = ApprovalRequired(
                            "approval required",
                            draft=receipt,
                        )
                        continue
                    recovered_results[call_id] = ToolDispatchResult(
                        call_id=call_id,
                        name=name,
                        model_name=model_name,
                        args=args,
                        output=receipt,
                        status="completed",
                        is_offloadable=False,
                    )
                    continue
                args_error = str(call.get("argsError") or "").strip()
                if args_error or guard.is_open(name):
                    # Never execute a call whose top-level arguments could not be
                    # parsed, or a tool whose argument circuit is already open.
                    synthetic_output = (
                        invalid_arguments_output(name, args_error)
                        if args_error
                        else guard.circuit_open_output(name)
                    )
                    synthetic_results[call_id] = ToolDispatchResult(
                        call_id=call_id,
                        name=name,
                        model_name=model_name,
                        args=args,
                        output=synthetic_output,
                        status="failed",
                        error_code=str(synthetic_output["code"]),
                        is_offloadable=False,
                    )
                    synthetic_previews_by_id[call_id] = (name, str(index), "failed" if args_error else "circuit_open")
                    continue
                pending_specs.append(
                    (
                        index,
                        call_id,
                        name,
                        model_name,
                        args,
                        call.get("raw") if isinstance(call.get("raw"), dict) else None,
                    )
                )

        dispatch_items: list[ToolDispatchItem] = []
        for index, call_id, name, model_name, args, raw_call in pending_specs:
            preview_id = (
                self.tool_preview_handler(name, str(index), "running")
                if self.tool_preview_handler is not None
                else None
            )
            dispatch_items.append(
                ToolDispatchItem(
                    call_id=call_id,
                    name=name,
                    model_name=model_name,
                    args=args,
                    definition=tools_by_name.get(name),
                    progress_event_id=preview_id,
                    raw=raw_call,
                )
            )

        dispatcher = BoundedToolDispatcher(
            serial_handler=self.tool_handler,
            parallel_read_handler=self.parallel_read_handler,
            on_parallel_chunk_done=self.on_parallel_chunk_done,
            db_bind=db_bind,
            global_max_concurrency=self.global_read_concurrency,
            per_run_max_concurrency=self.per_run_read_concurrency,
        )

        outcome: ToolBatchOutcome = dispatcher.dispatch_batch_with_outcome(dispatch_items)
        dispatched_by_id: dict[str, ToolDispatchResult] = {
            result.call_id: result for result in outcome.results
        }
        interrupt_exc = outcome.interrupt if outcome.interrupt is not None else recovered_approval_exc
        interrupt_item = outcome.interrupt_item if outcome.interrupt is not None else recovered_approval_item

        # Reassemble strictly in original model `tool_call_id` order, preserving
        # completed prefix results AND emitting protocol-paired tool_result entries
        # for the interrupting call and any unexecuted trailing calls so resume
        # never loops or breaks OpenAI/Responses tool_call pairing.
        ordered_results: list[ToolDispatchResult] = []
        saw_interrupt = False
        for call in resolved_calls:
            cid = str(call["id"])
            if cid in recovered_results:
                ordered_results.append(recovered_results[cid])
            elif saw_interrupt and interrupt_item is not None:
                ordered_results.append(
                    ToolDispatchResult(
                        call_id=cid,
                        name=str(call["name"]),
                        model_name=str(call.get("modelName") or call["name"]),
                        args=dict(call.get("args") or {}),
                        output={
                            "status": "skipped",
                            "reason": "interrupted_by_prior_tool_call",
                            "interruptedBy": interrupt_item.call_id,
                        },
                        status="skipped_due_to_interrupt",
                        is_offloadable=False,
                    )
                )
            elif cid in synthetic_results:
                ordered_results.append(synthetic_results[cid])
                if self.tool_preview_handler is not None and cid in synthetic_previews_by_id:
                    preview_name, preview_key, preview_status = synthetic_previews_by_id[cid]
                    self.tool_preview_handler(preview_name, preview_key, "running")
                    self.tool_preview_handler(preview_name, preview_key, preview_status)
            elif cid in dispatched_by_id:
                ordered_results.append(dispatched_by_id[cid])
            elif interrupt_exc is not None and interrupt_item is not None and interrupt_item.call_id == cid:
                saw_interrupt = True
                ordered_results.append(
                    self._build_interrupt_result(interrupt_item, interrupt_exc)
                )

        ordered_results = self._apply_argument_guard(
            guard,
            ordered_results,
            skip_call_ids=set(recovered_results),
        )

        # --- Transaction C: PersistToolResults ---
        updated_state = self._tx_c_persist_tool_results(
            step_index=step_index,
            ordered_results=ordered_results,
            execution_state=execution_state,
            seen_signatures=seen_signatures,
            interrupt_exc=interrupt_exc,
            guard_state=guard.to_state(),
        )
        if self.on_after_tx_c is not None:
            self.on_after_tx_c(step_index, ordered_results)

        if isinstance(interrupt_exc, ApprovalRequired):
            return AgentLoopResult(
                status="waiting_approval",
                model=self.provider.model_name,
                step_count=step_index,
                tool_calls=requested_calls,
                execution_state=updated_state,
                pending_approval=dict(getattr(interrupt_exc, "draft", None) or {}),
            )
        if isinstance(interrupt_exc, HumanInputRequired):
            return AgentLoopResult(
                status="waiting_input",
                model=self.provider.model_name,
                step_count=step_index,
                tool_calls=requested_calls,
                execution_state=updated_state,
                pending_human_input=dict(getattr(interrupt_exc, "request", None) or {}),
            )
        if isinstance(interrupt_exc, ToolBudgetHardStop):
            return AgentLoopResult(
                status="failed",
                model=self.provider.model_name,
                error=str(interrupt_exc),
                error_code="tool_budget_hard_stop",
                step_count=step_index,
                tool_calls=requested_calls,
                execution_state=updated_state,
            )
        return None

    @staticmethod
    def _apply_argument_guard(
        guard: ToolArgumentCircuitBreaker,
        ordered_results: list[ToolDispatchResult],
        *,
        skip_call_ids: set[str],
    ) -> list[ToolDispatchResult]:
        """Feed executed results to the circuit breaker (in call order) and annotate failures."""
        annotated: list[ToolDispatchResult] = []
        for result in ordered_results:
            if result.call_id in skip_call_ids or result.status not in {"completed", "failed"}:
                annotated.append(result)
                continue
            if result.error_code == str(guard.circuit_open_output(result.name)["code"]):
                annotated.append(result)
                continue
            failed = result.status == "failed"
            opened = guard.record(result.name, error_code=result.error_code, failed=failed)
            if failed and is_argument_failure(result.error_code) and isinstance(result.output, dict):
                if opened:
                    logger.warning(
                        "AI tool argument circuit opened tool=%s threshold=%s",
                        result.name,
                        guard.threshold,
                    )
                annotated.append(
                    replace(result, output=guard.annotate_failure(result.name, result.output, opened=opened))
                )
                continue
            annotated.append(result)
        return annotated

    @staticmethod
    def _build_interrupt_result(item: ToolDispatchItem, exc: BaseException) -> ToolDispatchResult:
        if isinstance(exc, ApprovalRequired):
            return ToolDispatchResult(
                call_id=item.call_id,
                name=item.name,
                model_name=item.model_name,
                args=item.args,
                output={
                    "status": "waiting_approval",
                    "draft": dict(getattr(exc, "draft", None) or {}),
                },
                status="waiting_approval",
                is_offloadable=False,
            )
        if isinstance(exc, HumanInputRequired):
            return ToolDispatchResult(
                call_id=item.call_id,
                name=item.name,
                model_name=item.model_name,
                args=item.args,
                output={
                    "status": "waiting_input",
                    "request": dict(getattr(exc, "request", None) or {}),
                },
                status="waiting_input",
                is_offloadable=False,
            )
        output = getattr(exc, "output", None)
        return ToolDispatchResult(
            call_id=item.call_id,
            name=item.name,
            model_name=item.model_name,
            args=item.args,
            output=dict(output) if isinstance(output, dict) else {"error": str(exc), "code": "tool_budget_hard_stop"},
            status="budget_stopped",
            error_code="tool_budget_hard_stop",
            is_offloadable=False,
        )

    def _tx_c_persist_tool_results(
        self,
        *,
        step_index: int,
        ordered_results: list[ToolDispatchResult],
        execution_state: dict[str, Any],
        seen_signatures: set[str],
        interrupt_exc: BaseException | None,
        guard_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        step_made_progress = False
        invoked_non_preread = False
        executed_count = 0
        plan_updated_this_step = False
        plan_reminder_emitted_this_step = False
        synthetic_statuses = {"waiting_approval", "waiting_input", "budget_stopped", "skipped_due_to_interrupt"}

        with self.session_factory() as db:
            fence = ExecutionFence(db, self.lease)
            fence.install()
            try:
                fence.check(force=True)
                run = db.scalar(
                    select(AIAgentRun)
                    .where(
                        AIAgentRun.id == self.run_id,
                        AIAgentRun.family_id == self.family_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                # Merge updates into fresh persisted execution_state so any keys
                # mutated by tool handlers during execution are never clobbered.
                updated_state = dict(run.execution_state or {}) if run is not None else dict(execution_state)
                batch_entries: list[dict[str, Any]] = []
                for result in ordered_results:
                    entry_type = "skill_injection" if result.name == "skill.inject" else "tool_result"
                    summary_text = (
                        summarize_tool_result(result.name, result.output)
                        if result.is_offloadable
                        else None
                    )
                    batch_entries.append(
                        {
                            "entry_type": entry_type,
                            "role": "tool",
                            "tool_call_id": result.call_id,
                            "tool_name": result.name,
                            "content_json": {
                                "output": result.output,
                                "modelName": result.model_name,
                                "status": result.status,
                                "errorCode": result.error_code,
                                "durationMs": result.duration_ms,
                            },
                            "summary_text": summary_text,
                            "is_offloadable": result.is_offloadable,
                        }
                    )
                    if (
                        result.name == "plan.update"
                        and result.status == "completed"
                        and isinstance(result.output, dict)
                        and isinstance(result.output.get("plan"), dict)
                    ):
                        updated_state["planState"] = dict(result.output["plan"])
                        plan_updated_this_step = True
                    if isinstance(result.output, dict) and bool(result.output.get("planReminder")):
                        plan_reminder_emitted_this_step = True
                    if result.status in synthetic_statuses:
                        continue
                    executed_count += 1
                    if result.name not in _IMAGE_PRESERVING_PREREAD_TOOLS:
                        invoked_non_preread = True
                    sig = _step_signature(result.name, result.args, result.output)
                    is_error = result.status == "failed" or (
                        isinstance(result.output, dict) and bool(result.output.get("error"))
                    )
                    if not is_error and sig not in seen_signatures:
                        step_made_progress = True
                    seen_signatures.add(sig)
                if batch_entries:
                    append_tape_entries(
                        db,
                        family_id=self.family_id,
                        run_id=self.run_id,
                        conversation_id=self.conversation_id,
                        step_index=step_index,
                        entries=batch_entries,
                    )

                if invoked_non_preread and not updated_state.get("imagesOffloaded"):
                    updated_state["imagesOffloaded"] = True

                if guard_state is not None and (
                    guard_state.get("streaks")
                    or guard_state.get("openTools")
                    or TOOL_ARGUMENT_GUARD_STATE_KEY in updated_state
                ):
                    updated_state[TOOL_ARGUMENT_GUARD_STATE_KEY] = guard_state

                total_tool_calls = int(updated_state.get("totalToolCalls") or 0) + executed_count
                updated_state["totalToolCalls"] = total_tool_calls

                plan_counts = _unfinished_plan_counts(updated_state.get("planState"))
                if plan_counts is None:
                    updated_state.pop("planStaleSteps", None)
                elif plan_updated_this_step or plan_reminder_emitted_this_step:
                    updated_state["planStaleSteps"] = 0

                no_progress_triggered = False
                if interrupt_exc is None and executed_count > 0:
                    streak = 0 if step_made_progress else int(updated_state.get("noProgressStreak") or 0) + 1
                    if streak >= self.no_progress_window:
                        append_tape_entry(
                            db,
                            family_id=self.family_id,
                            run_id=self.run_id,
                            conversation_id=self.conversation_id,
                            step_index=step_index,
                            entry_type="system_note",
                            role="system_note",
                            content_json={
                                "code": "no_progress_guard",
                                "text": NO_PROGRESS_CORRECTION_NOTE,
                                "streak": streak,
                            },
                        )
                        updated_state["noProgressStreak"] = 0
                        updated_state["noProgressInterventions"] = (
                            int(updated_state.get("noProgressInterventions") or 0) + 1
                        )
                        no_progress_triggered = True
                    else:
                        updated_state["noProgressStreak"] = streak

                    if (
                        plan_counts is not None
                        and not plan_updated_this_step
                        and not plan_reminder_emitted_this_step
                        and step_made_progress
                        and not no_progress_triggered
                    ):
                        plan_stale_steps = int(updated_state.get("planStaleSteps") or 0) + 1
                        if plan_stale_steps >= self.plan_stale_reminder_window:
                            completed_count, total_count = plan_counts
                            append_tape_entry(
                                db,
                                family_id=self.family_id,
                                run_id=self.run_id,
                                conversation_id=self.conversation_id,
                                step_index=step_index,
                                entry_type="system_note",
                                role="system_note",
                                content_json={
                                    "code": "plan_progress_reminder",
                                    "text": (
                                        f"当前任务进度清单（已完成 {completed_count}/{total_count} 步）已连续多步未更新。"
                                        "请调用 plan.update 原位同步已完成的核查、起草或暂存阶段；"
                                        "在调用 changeset.submit、发起需确认草稿或输出最终回复前务必先更新进度"
                                        "（未获用户批准的正式写入不要标为 completed，确认环节保持 in_progress）。"
                                    ),
                                    "completedCount": completed_count,
                                    "totalCount": total_count,
                                    "staleSteps": plan_stale_steps,
                                },
                            )
                            updated_state["planStaleSteps"] = 0
                        else:
                            updated_state["planStaleSteps"] = plan_stale_steps

                if isinstance(interrupt_exc, ApprovalRequired):
                    updated_state["pendingApproval"] = True
                elif isinstance(interrupt_exc, HumanInputRequired):
                    updated_state["pendingHumanInput"] = True

                if run is not None:
                    run.execution_state = updated_state
                db.commit()
                return updated_state
            finally:
                fence.remove()
