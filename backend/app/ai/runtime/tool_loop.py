from __future__ import annotations

from collections.abc import Generator
import json
import logging
from typing import Any

from app.ai.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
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
from app.ai.runtime.tooling import (
    chat_tool_definition_to_model_tool,
    invoke_tool_handler,
    responses_tool_definition_to_model_tool,
    tool_error_message,
)
from app.ai.runtime.tool_argument_guard import (
    ToolArgumentCircuitBreaker,
    invalid_arguments_output,
    is_argument_failure,
)
from app.ai.runtime.types import (
    AssistantMessageHandler,
    ChatProviderResult,
    ProviderUserContent,
    ToolCallHandler,
    ToolPreviewHandler,
    ToolProvider,
    attach_provider_control_flow_metadata,
)
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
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
        "shopping.read_pending",
        "shopping.read_by_id",
        "inventory.read",
        "inventory.read_summary",
        "inventory.read_available_items",
        "inventory.read_expiring_items",
        "inventory.read_low_stock_items",
        "meal_plan.read_existing",
        "meal_plan.read_by_id",
        "meal_log.read_recent",
        "meal_log.read_by_id",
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


def max_rounds_finalization_round(
    *,
    round_index: int,
    max_rounds: int,
    requested_tool_call_count: int,
) -> bool:
    return bool(requested_tool_call_count and round_index == max(1, max_rounds) - 1)


def max_rounds_finalization_trace_options(finalization_round: bool) -> dict[str, bool]:
    return {
        "finalizationRound": finalization_round,
        "softFinalizedByMaxRounds": finalization_round,
    }


def _model_tools_for_cache_options(
    single_turn_provider: SingleTurnModelProvider,
    tools: list[Any],
    *,
    strict_tools: bool,
) -> list[dict[str, Any]]:
    effective_strict = single_turn_provider.effective_strict_tools(strict_tools)
    if single_turn_provider.capabilities.protocol == "openai_responses":
        return sorted(
            [responses_tool_definition_to_model_tool(tool, strict=effective_strict) for tool in tools],
            key=lambda item: str(item.get("name") or ""),
        )
    return [chat_tool_definition_to_model_tool(tool, strict=effective_strict) for tool in tools]


def _canonical_assistant_turn_message(
    result: SingleTurnResult,
    resolved_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": result.text or "",
    }
    if result.reasoning_items:
        message["reasoning_items"] = list(result.reasoning_items)
    if resolved_calls:
        message["tool_calls"] = resolved_calls
    return message


def run_single_turn_tool_loop(
    single_turn_provider: SingleTurnModelProvider,
    *,
    system: str,
    user: ProviderUserContent,
    tools: ToolProvider,
    tool_handler: ToolCallHandler,
    message_handler: AssistantMessageHandler | None = None,
    tool_preview_handler: ToolPreviewHandler | None = None,
    max_rounds: int = 8,
    trace_recorder: Any | None = None,
    trace_request_options: dict[str, Any] | None = None,
    usage_attribution: UsageAttribution | None = None,
    temperature: float | None = 0.0,
    strict_tools: bool = False,
) -> Generator[str, None, ChatProviderResult]:
    """Protocol-agnostic outer multi-step loop driving a stateless `SingleTurnModelProvider`."""
    messages = canonical_messages_from_prompt(
        system,
        user,
        supports_vision=single_turn_provider.capabilities.supports_vision,
    )
    requested_calls: list[dict[str, Any]] = []
    used_call_ids: set[str] = set()
    next_synthetic_seq = 1
    text_parts: list[str] = []
    selected_model = single_turn_provider.model_name
    fallback_used = False
    fallback_reason_code: str | None = None
    images_offloaded = False
    is_responses = single_turn_provider.capabilities.protocol == "openai_responses"
    trace_mode = "responses_stream" if is_responses else "stream"
    argument_guard = ToolArgumentCircuitBreaker()

    for round_index in range(max(1, max_rounds)):
        finalization_round = max_rounds_finalization_round(
            round_index=round_index,
            max_rounds=max_rounds,
            requested_tool_call_count=len(requested_calls),
        )
        current_tools = [] if finalization_round else tools()
        model_tools = _model_tools_for_cache_options(
            single_turn_provider,
            current_tools,
            strict_tools=strict_tools,
        )
        cache_options = prompt_cache_request_options(
            model_name=single_turn_provider.model_name,
            prompt_cache_enabled=single_turn_provider.capabilities.supports_prompt_cache,
            provider_protocol=single_turn_provider.trace_protocol_name,
            system=system,
            user=user,
            model_tools=model_tools,
        )
        round_messages = (
            [*messages, {"role": "user", "content": MAX_ROUNDS_FINALIZATION_PROMPT}]
            if finalization_round
            else messages
        )
        round_trace_options: dict[str, Any] = {
            "roundIndex": round_index + 1,
            "attemptIndex": 1,
            "maxRounds": max_rounds,
            **max_rounds_finalization_trace_options(finalization_round),
        }
        if trace_request_options:
            round_trace_options.update(trace_request_options)

        turn_result: SingleTurnResult | None = None
        try:
            stream = single_turn_provider.stream_turn(
                SingleTurnRequest(
                    messages=round_messages,
                    tools=current_tools,
                    temperature=temperature,
                    strict_tools=strict_tools,
                    stream=True,
                    prompt_cache_options=cache_options,
                    trace_recorder=trace_recorder,
                    trace_mode=trace_mode,
                    trace_round=round_index + 1,
                    trace_attempt=1,
                    trace_request_options=round_trace_options,
                    usage_attribution=usage_attribution,
                )
            )
            with closing_provider_stream(stream):
                for event in stream:
                    if event.kind == "text_delta" and event.text:
                        text_parts.append(event.text)
                        try:
                            if message_handler is not None:
                                message_handler(event.text)
                            yield event.text
                        except ExecutionLeaseLost as lease_exc:
                            # Propagate ExecutionLeaseLost into the paused generator so it closes
                            # the upstream socket cleanly without writing `stream_aborted` trace.
                            throw_fn = getattr(stream, "throw", None)
                            if callable(throw_fn):
                                try:
                                    throw_fn(lease_exc)
                                except ExecutionLeaseLost:
                                    pass
                            raise
                    elif event.kind == "turn_completed" and event.result is not None:
                        turn_result = event.result
        except (
            GeneratorExit,
            AIExecutionCancelled,
            ExecutionLeaseLost,
            ApprovalRequired,
            HumanInputRequired,
            ToolBudgetHardStop,
        ) as exc:
            if isinstance(exc, (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop)):
                attach_provider_control_flow_metadata(
                    exc,
                    model=selected_model,
                    fallback_used=fallback_used,
                    fallback_reason_code=fallback_reason_code,
                )
            raise
        except ModelUsageError as exc:
            return ChatProviderResult(
                text=None,
                status="failed",
                model=selected_model,
                error=exc.code,
                tool_calls=requested_calls,
                fallback_used=fallback_used,
                fallback_reason_code=fallback_reason_code,
            )
        except Exception as exc:  # pragma: no cover - network/provider failure
            logger.warning(
                "AI single-turn provider invoke failed protocol=%s model=%s round=%s tool_count=%s requested_calls=%s error=%s",
                single_turn_provider.capabilities.protocol,
                single_turn_provider.model_name,
                round_index + 1,
                len(current_tools),
                len(requested_calls),
                exc,
                exc_info=True,
            )
            return ChatProviderResult(
                text=None,
                status="failed",
                model=selected_model,
                error=str(exc),
                tool_calls=requested_calls,
                fallback_used=fallback_used,
                fallback_reason_code=fallback_reason_code,
            )

        if turn_result is None or (not turn_result.text.strip() and not turn_result.tool_calls):
            return ChatProviderResult(
                text=None,
                status="failed",
                model=selected_model,
                error="empty model response",
                tool_calls=requested_calls,
                fallback_used=fallback_used,
                fallback_reason_code=fallback_reason_code,
            )
        if not turn_result.tool_calls:
            messages.append(_canonical_assistant_turn_message(turn_result, []))
            return ChatProviderResult(
                text="".join(text_parts).strip() or None,
                status="completed",
                model=selected_model,
                error=None,
                tool_calls=requested_calls,
                fallback_used=fallback_used,
                fallback_reason_code=fallback_reason_code,
            )
        if finalization_round:
            break

        resolved_assistant_calls: list[dict[str, Any]] = []
        tool_result_messages: list[dict[str, Any]] = []
        id_prefix = "call" if is_responses else "tool_call"
        for index, call in enumerate(turn_result.tool_calls):
            if not call.id or call.synthetic_id or call.id in used_call_ids:
                while f"{id_prefix}_{next_synthetic_seq}" in used_call_ids:
                    next_synthetic_seq += 1
                call_id = f"{id_prefix}_{next_synthetic_seq}"
                next_synthetic_seq += 1
            else:
                call_id = call.id
            used_call_ids.add(call_id)
            preview_key = str(index)
            progress_event_id = (
                tool_preview_handler(call.name, preview_key, "running")
                if tool_preview_handler is not None
                else None
            )
            requested_calls.append({"id": call_id, "name": call.name, "args": call.args})
            logger.info(
                "AI provider requested tool protocol=%s model=%s call_id=%s tool=%s arg_keys=%s",
                single_turn_provider.capabilities.protocol,
                single_turn_provider.model_name,
                call_id,
                call.name,
                sorted(call.args.keys()),
            )
            intercepted = bool(call.args_error) or argument_guard.is_open(call.name)
            if call.args_error:
                output = invalid_arguments_output(call.name, call.args_error)
                if tool_preview_handler is not None:
                    tool_preview_handler(call.name, preview_key, "failed")
            elif argument_guard.is_open(call.name):
                output = argument_guard.circuit_open_output(call.name)
                if tool_preview_handler is not None:
                    tool_preview_handler(call.name, preview_key, "circuit_open")
            else:
                try:
                    output = invoke_tool_handler(tool_handler, call.name, call.args, progress_event_id, call_id)
                except (AIExecutionCancelled, AutoExecutionBlockRequired, ExecutionLeaseLost):
                    raise
                except (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop) as exc:
                    attach_provider_control_flow_metadata(
                        exc,
                        model=selected_model,
                        fallback_used=fallback_used,
                        fallback_reason_code=fallback_reason_code,
                    )
                    raise
                except Exception as exc:
                    logger.warning(
                        "AI provider tool handler returned recoverable error protocol=%s model=%s call_id=%s tool=%s error=%s",
                        single_turn_provider.capabilities.protocol,
                        single_turn_provider.model_name,
                        call_id,
                        call.name,
                        exc,
                        exc_info=True,
                    )
                    output = tool_error_message(call.name, exc)
                    if tool_preview_handler is not None and progress_event_id is None:
                        tool_preview_handler(call.name, preview_key, "failed")
            if not intercepted or call.args_error:
                output_failed = isinstance(output, dict) and output.get("status") == "failed"
                output_code = str(output.get("code") or "") if isinstance(output, dict) else ""
                opened = argument_guard.record(call.name, error_code=output_code or None, failed=output_failed)
                if output_failed and is_argument_failure(output_code) and isinstance(output, dict):
                    output = argument_guard.annotate_failure(call.name, output, opened=opened)

            assistant_call_entry: dict[str, Any] = {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": call.model_name,
                    "arguments": json.dumps(call.args, ensure_ascii=False, default=str),
                },
            }
            if call.raw is not None:
                assistant_call_entry["_raw"] = call.raw
            resolved_assistant_calls.append(assistant_call_entry)
            tool_result_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": call.model_name,
                    "content": json.dumps(output, ensure_ascii=False, default=str),
                }
            )

        messages.append(_canonical_assistant_turn_message(turn_result, resolved_assistant_calls))
        messages.extend(tool_result_messages)
        if not images_offloaded:
            pure_preread_round = (
                bool(turn_result.tool_calls)
                and all(call.name in _IMAGE_PRESERVING_PREREAD_TOOLS for call in turn_result.tool_calls)
            )
            if not pure_preread_round:
                # Offload raw vision image payloads once the model invokes a
                # non-routing/extraction/resolution/draft tool so subsequent
                # steps stay strictly append-only without resending base64 pixels.
                messages = offload_historical_image_blocks(messages)
                images_offloaded = True

    logger.warning(
        "AI provider tool-call exceeded max rounds protocol=%s model=%s max_rounds=%s requested_calls=%s",
        single_turn_provider.capabilities.protocol,
        single_turn_provider.model_name,
        max_rounds,
        len(requested_calls),
    )
    return ChatProviderResult(
        text=None,
        status="failed",
        model=selected_model,
        error=f"tool conversation exceeded max_rounds={max_rounds}",
        tool_calls=requested_calls,
        fallback_used=fallback_used,
        fallback_reason_code=fallback_reason_code,
    )
