from __future__ import annotations

import inspect
import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.ai.kitchen.context import load_agent_context
from app.ai.kitchen.recipe_drafts import (
    RecipeDraftGenerationInput,
    build_recipe_draft_messages,
    build_recipe_image_render_payload,
)
from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.observability.tracer import AIRunTracer
from app.ai.runtime.execution_guard import GuardedChatProvider
from app.ai.runtime.prompt_cache import prompt_cache_request_options
from app.ai.runtime.single_turn import (
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    canonical_messages_from_prompt,
)
from app.ai.runtime.tool_argument_guard import (
    ToolArgumentCircuitBreaker,
    invalid_arguments_output,
    is_argument_failure,
)
from app.ai.runtime.tooling import (
    invoke_tool_handler,
    model_tools_for_cache_options,
    tool_error_message,
)
from app.ai.runtime.types import ChatProviderResult
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.core.utils import create_id
from app.models.domain import AIAgentRun
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.services.ai_operations.execution_scope import RunExecutionScope
from app.services.model_usage.errors import ModelUsageError
from app.services.model_usage.types import UsageAttribution

logger = logging.getLogger(__name__)

RECIPE_DRAFT_MAX_ROUNDS = 4


def _resolve_single_turn_provider(provider: Any) -> SingleTurnModelProvider | None:
    if isinstance(provider, SingleTurnModelProvider):
        return provider
    candidate = getattr(provider, "single_turn", None)
    if isinstance(candidate, SingleTurnModelProvider):
        return candidate
    return None


def _run_lightweight_recipe_draft_loop(
    *,
    raw_single_turn: SingleTurnModelProvider,
    guarded_single_turn: Any,
    system: str,
    user: str,
    tools: list[Any],
    tool_handler: Any,
    trace_recorder: LLMExchangeRecorder | None,
    usage_attribution: UsageAttribution,
    max_rounds: int = RECIPE_DRAFT_MAX_ROUNDS,
) -> ChatProviderResult:
    """Lightweight bounded tool loop directly on `SingleTurnModelProvider.complete_turn()`."""
    messages = canonical_messages_from_prompt(
        system,
        user,
        supports_vision=raw_single_turn.capabilities.supports_vision,
    )
    requested_calls: list[dict[str, Any]] = []
    used_call_ids: set[str] = set()
    next_synthetic_seq = 1
    selected_model = raw_single_turn.model_name
    is_responses = raw_single_turn.capabilities.protocol == "openai_responses"
    trace_mode = "responses_stream_tools" if is_responses else "stream_tools"
    id_prefix = "call" if is_responses else "tool_call"
    argument_guard = ToolArgumentCircuitBreaker()

    for round_index in range(max(1, max_rounds)):
        model_tools = model_tools_for_cache_options(raw_single_turn, tools, strict_tools=False)
        cache_options = prompt_cache_request_options(
            model_name=raw_single_turn.model_name,
            prompt_cache_enabled=raw_single_turn.capabilities.supports_prompt_cache,
            provider_protocol=raw_single_turn.trace_protocol_name,
            system=system,
            user=user,
            model_tools=model_tools,
        )
        try:
            turn_result: SingleTurnResult = guarded_single_turn.complete_turn(
                SingleTurnRequest(
                    messages=messages,
                    tools=tools,
                    temperature=0.0,
                    strict_tools=False,
                    stream=True,
                    prompt_cache_options=cache_options,
                    trace_recorder=trace_recorder,
                    trace_mode=trace_mode,
                    trace_round=round_index + 1,
                    trace_attempt=1,
                    trace_request_options={
                        "roundIndex": round_index + 1,
                        "attemptIndex": 1,
                        "maxRounds": max_rounds,
                    },
                    usage_attribution=usage_attribution,
                )
            )
        except ExecutionLeaseLost:
            raise
        except ModelUsageError as exc:
            return ChatProviderResult(
                text=None,
                status="failed",
                model=selected_model,
                error=exc.code,
                tool_calls=requested_calls,
            )
        except Exception as exc:  # pragma: no cover - network/provider failure
            logger.warning(
                "Recipe draft single-turn provider invoke failed protocol=%s model=%s round=%s error=%s",
                raw_single_turn.capabilities.protocol,
                raw_single_turn.model_name,
                round_index + 1,
                exc,
                exc_info=True,
            )
            return ChatProviderResult(
                text=None,
                status="failed",
                model=selected_model,
                error=str(exc),
                tool_calls=requested_calls,
            )

        if not turn_result.text.strip() and not turn_result.tool_calls:
            return ChatProviderResult(
                text=None,
                status="failed",
                model=selected_model,
                error="empty model response",
                tool_calls=requested_calls,
            )
        if not turn_result.tool_calls:
            return ChatProviderResult(
                text=turn_result.text.strip() or None,
                status="completed",
                model=selected_model,
                error=None,
                tool_calls=requested_calls,
            )

        resolved_assistant_calls: list[dict[str, Any]] = []
        tool_result_messages: list[dict[str, Any]] = []
        created_draft_this_round = False
        for call in turn_result.tool_calls:
            if not call.id or call.synthetic_id or call.id in used_call_ids:
                while f"{id_prefix}_{next_synthetic_seq}" in used_call_ids:
                    next_synthetic_seq += 1
                call_id = f"{id_prefix}_{next_synthetic_seq}"
                next_synthetic_seq += 1
            else:
                call_id = call.id
            used_call_ids.add(call_id)
            requested_calls.append({"id": call_id, "name": call.name, "args": call.args})
            intercepted = bool(call.args_error) or argument_guard.is_open(call.name)
            if call.args_error:
                output: Any = invalid_arguments_output(call.name, call.args_error)
            elif argument_guard.is_open(call.name):
                output = argument_guard.circuit_open_output(call.name)
            else:
                try:
                    output = invoke_tool_handler(tool_handler, call.name, call.args, None, call_id)
                except ExecutionLeaseLost:
                    raise
                except Exception as exc:
                    output = tool_error_message(call.name, exc)
            if not intercepted or call.args_error:
                output_failed = isinstance(output, dict) and output.get("status") == "failed"
                output_code = str(output.get("code") or "") if isinstance(output, dict) else ""
                opened = argument_guard.record(call.name, error_code=output_code or None, failed=output_failed)
                if output_failed and is_argument_failure(output_code) and isinstance(output, dict):
                    output = argument_guard.annotate_failure(call.name, output, opened=opened)
            if (
                call.name == "recipe.create_draft"
                and isinstance(output, dict)
                and isinstance(output.get("draft"), dict)
                and output["draft"].get("action") == "create"
                and isinstance(output["draft"].get("payload"), dict)
            ):
                created_draft_this_round = True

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

        if created_draft_this_round:
            return ChatProviderResult(
                text=turn_result.text.strip() or None,
                status="completed",
                model=selected_model,
                error=None,
                tool_calls=requested_calls,
            )

        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": turn_result.text or "",
            "tool_calls": resolved_assistant_calls,
        }
        if turn_result.reasoning_items:
            assistant_message["reasoning_items"] = list(turn_result.reasoning_items)
        messages.append(assistant_message)
        messages.extend(tool_result_messages)

    return ChatProviderResult(
        text=None,
        status="failed",
        model=selected_model,
        error=f"tool conversation exceeded max_rounds={max_rounds}",
        tool_calls=requested_calls,
    )


def run_recipe_draft(
    db: Session,
    *,
    provider_factory: Any,
    family_id: str,
    user_id: str,
    prompt: str,
    subject: dict[str, Any],
    generate_image: bool,
    generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
) -> dict[str, Any]:
    selection = provider_factory.for_active_family(db, family_id=family_id)
    provider = selection.primary
    draft_input = RecipeDraftGenerationInput(prompt=prompt, subject=subject)
    context = load_agent_context(
        db,
        family_id=family_id,
        subject=subject,
    )
    system, user_prompt = build_recipe_draft_messages(context, draft_input)
    run = AIAgentRun(
        id=create_id("agent_run"),
        family_id=family_id,
        config_revision_id=selection.config_revision_id,
        agent_key="recipe_draft_agent",
        feature_key="aiRecipeDraft",
        intent="recipe_draft",
        input_summary=prompt[:255],
        context_summary=context.to_record(),
        output_summary="",
        status="running",
        model=getattr(provider, "model_name", ""),
        input={
            "prompt": prompt,
            "subject": subject,
            "responseFormat": "recipe_draft_tool_call",
            "context": context.to_record(),
        },
        output={},
        tool_calls=[],
        error=None,
        created_by=user_id,
    )
    db.add(run)
    db.flush()
    run_id = run.id
    tracer = AIRunTracer(
        db=db,
        family_id=family_id,
        run_id=run_id,
        conversation_id=None,
        user_id=user_id,
    )
    tracer.record_event(
        "run",
        "recipe_draft.initialize",
        payload={"subjectKeys": sorted(subject.keys()), "generateImage": generate_image},
    )
    scope = RunExecutionScope(db, family_id=family_id, run_id=run_id)
    scope.start()
    guarded_provider = GuardedChatProvider(provider, scope.before_dispatch)
    db_bind = db.get_bind()
    bind_dialect = getattr(getattr(db_bind, "dialect", None), "name", None)
    is_sqlite_static_pool = (
        bind_dialect == "sqlite"
        and isinstance(getattr(db_bind, "pool", None), StaticPool)
    )
    release_read_tx_after_tool = not is_sqlite_static_pool
    tool_executor = ToolExecutor(
        build_workspace_tool_registry(),
        ToolContext(
            db=db,
            family_id=family_id,
            user_id=user_id,
            conversation_id="recipe-draft",
            run_id=run_id,
            generation_contracts=frozenset(generation_contracts or ()),
        ),
        allowed_tools={"ingredient.search", "recipe.create_draft"},
        allowed_side_effects={"read", "draft"},
    )
    recipe_tool = tool_executor.registry.get("recipe.create_draft")
    ingredient_search_tool = tool_executor.registry.get("ingredient.search")
    draft_output: dict[str, Any] | None = None

    def call_recipe_tool(name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal draft_output
        if name not in {"ingredient.search", "recipe.create_draft"}:
            return {"error": f"独立菜谱生成不允许调用 {name}", "code": "unavailable_tool"}
        try:
            output = tool_executor.call(name, payload)
            if name == "recipe.create_draft":
                raw_draft = output.get("draft") if isinstance(output.get("draft"), dict) else None
                if (
                    isinstance(raw_draft, dict)
                    and raw_draft.get("action") == "create"
                    and isinstance(raw_draft.get("payload"), dict)
                ):
                    draft_output = dict(raw_draft["payload"])
                else:
                    draft_output = None
            return output
        finally:
            if (
                release_read_tx_after_tool
                and db.in_transaction()
                and not db.new
                and not db.dirty
                and not db.deleted
            ):
                db.rollback()

    draft: dict[str, Any] | None = None
    image_render_payload: dict[str, Any] | None = None
    status = "failed"
    error: str | None = None
    scope_failed = True
    lease_lost = False
    try:
        try:
            exchange_recorder = LLMExchangeRecorder(
                db=db,
                family_id=family_id,
                run_id=run_id,
                conversation_id=None,
                trace_id=tracer.trace_id,
                user_id=user_id,
                binding=getattr(provider, "binding", None),
            )
            usage_attribution = UsageAttribution(
                family_id=family_id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user_id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id=run_id,
            )
            raw_single_turn = _resolve_single_turn_provider(provider)
            if raw_single_turn is not None:
                guarded_single_turn = (
                    guarded_provider
                    if isinstance(provider, SingleTurnModelProvider)
                    else guarded_provider.single_turn
                )
                result = _run_lightweight_recipe_draft_loop(
                    raw_single_turn=raw_single_turn,
                    guarded_single_turn=guarded_single_turn,
                    system=system,
                    user=user_prompt,
                    tools=[ingredient_search_tool, recipe_tool],
                    tool_handler=call_recipe_tool,
                    trace_recorder=exchange_recorder,
                    usage_attribution=usage_attribution,
                    max_rounds=RECIPE_DRAFT_MAX_ROUNDS,
                )
            else:
                # Controlled test-adapter fallback for BaseChatProvider test doubles.
                provider_kwargs: dict[str, Any] = {
                    "system": system,
                    "user": user_prompt,
                    "tools": lambda: [ingredient_search_tool, recipe_tool],
                    "tool_handler": call_recipe_tool,
                    "max_rounds": RECIPE_DRAFT_MAX_ROUNDS,
                }
                if "trace_recorder" in inspect.signature(provider.generate_with_tools).parameters:
                    provider_kwargs["trace_recorder"] = exchange_recorder
                if "usage_attribution" in inspect.signature(provider.generate_with_tools).parameters:
                    provider_kwargs["usage_attribution"] = usage_attribution
                result = guarded_provider.generate_with_tools(**provider_kwargs)
        except ExecutionLeaseLost:
            raise
        except Exception as exc:
            result = None
            error = str(exc)
        else:
            error = result.error

        if result is not None and result.status == "completed" and draft_output:
            draft = draft_output
            status = "completed"
            error = None
            image_render_payload = build_recipe_image_render_payload(draft) if generate_image else None
        elif result is not None and result.status == "completed":
            error = error or "model did not call recipe.create_draft"
        else:
            error = error or "AI recipe draft provider is unavailable"

        assert scope.fence is not None
        scope.fence.check(force=True)
        persisted = db.scalar(
            select(AIAgentRun)
            .where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id)
            .execution_options(populate_existing=True)
        )
        if persisted is not None:
            run = persisted
        run.output_summary = "已生成可编辑的菜谱草稿。" if status == "completed" else "AI 菜谱生成失败，请稍后重试。"
        run.status = status
        run.model = (result.model if result is not None else None) or getattr(provider, "model_name", "")
        run.output = {"recipeDraft": draft, "imageRenderPayload": image_render_payload}
        run.tool_calls = tool_executor.records()
        run.error = error
        db.flush()
        scope_failed = False
    except ExecutionLeaseLost:
        lease_lost = True
    finally:
        try:
            scope.close(failed=scope_failed)
        except ExecutionLeaseLost:
            lease_lost = True

    if lease_lost:
        try:
            persisted = db.scalar(
                select(AIAgentRun)
                .where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id)
                .execution_options(populate_existing=True)
            )
            recovered_error = (
                persisted.error
                if persisted is not None and persisted.error
                else "处理因执行租约失效而中止，模型调用结果未确认。未自动重发；手动重试可能再次计费。"
            )
        finally:
            if (
                release_read_tx_after_tool
                and db.in_transaction()
                and not db.new
                and not db.dirty
                and not db.deleted
            ):
                db.rollback()
        return {
            "draft": None,
            "agent_run_id": run_id,
            "status": "failed",
            "error": recovered_error,
            "image_render_payload": None,
        }

    return {
        "draft": draft,
        "agent_run_id": run_id,
        "status": status,
        "error": error,
        "image_render_payload": image_render_payload,
    }
