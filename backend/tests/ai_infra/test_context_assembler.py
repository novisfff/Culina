from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from app.ai.evals.benchmark_loader import compare_tool_prefix_strategies
from app.ai.runtime.messages import offload_historical_image_blocks, openai_chat_messages, responses_input
from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.ai.runtime.prompt_cache import prompt_cache_request_options
from app.ai.runtime.types import ProviderImageInput, ProviderUserInput
from app.ai.skills.base import SkillContext
from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.tools.base import ToolContext, ToolDefinition
from app.ai.tools.executor import ToolExecutor
from app.ai.tools.registry import build_workspace_tool_registry
from app.ai.workflows.orchestrator.context_assembler import (
    ContextAssembler,
    extract_current_user_text,
    parse_runtime_context,
    visible_tools,
)
from app.ai.workflows.orchestrator.profiles import (
    COOKING_ASSISTANT_PROFILE,
    MAIN_WORKSPACE_PROFILE,
    OrchestratorBudgetConfig,
    OrchestratorCapabilityPolicy,
)
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.services.family_model_settings.streaming import ProviderStreamResponse
from app.services.family_model_settings.transport import ProviderResponse
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)


def _skill_context(
    *,
    conversation: list[dict[str, Any]] | None = None,
    current_message: str = "今晚吃什么？",
    subject: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    images: list[ProviderImageInput] | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> SkillContext:
    return SkillContext(
        db=MagicMock(),
        family_id="family-ctx-test",
        user_id="user-ctx-test",
        conversation_id="conv-ctx-test",
        run_id="run-ctx-test",
        conversation=conversation if conversation is not None else [],
        current_message=current_message,
        current_message_attachments=attachments or [],
        current_message_images=images or [],
        subject=subject or {},
        orchestrator_profile=profile or MAIN_WORKSPACE_PROFILE.to_state(),
        tool_executor=ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=MagicMock(),
                family_id="family-ctx-test",
                user_id="user-ctx-test",
                conversation_id="conv-ctx-test",
                run_id="run-ctx-test",
            ),
        ),
    )


def _binding(*, model: str = "gpt-4o", options: dict[str, Any] | None = None) -> ResolvedCapabilityBinding:
    return ResolvedCapabilityBinding(
        family_id="family-1",
        config_revision_id="rev-1",
        provider_profile_id="prof-1",
        provider_profile_version_id="pver-1",
        adapter_kind="openai_compatible_http",
        auth_mode="api_key",
        endpoint=ResolvedProviderEndpoint(
            normalized_url="https://provider.example/v1",
            scheme="https",
            host="provider.example",
            port=443,
            base_path="/v1",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        websocket_endpoint=None,
        requested_model=model,
        billing_model=model,
        capability="llm",
        variant_key="primary",
        billing_scheme_key="llm-split-v1",
        options=dict(options or {"max_output_tokens": 512, "supports_vision": True}),
    )


def _resolve_cred(binding: ResolvedCapabilityBinding, secret_version_id: str | None) -> DispatchCredential:
    return DispatchCredential(
        family_id=binding.family_id,
        provider_profile_id=binding.provider_profile_id,
        secret_version_id=secret_version_id,
        api_key="sk-test",
    )


def _sse(events: list[dict[str, Any]], *, append_done: bool = True) -> bytes:
    lines = [f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events]
    if append_done:
        lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


class _ScriptedTransport:
    def __init__(self, responses: list[ProviderResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    @contextmanager
    def stream_request(self, method: str, url: str, *, headers: dict[str, str], json: dict[str, Any] | None = None):
        self.calls.append({"method": method, "url": url, "json": json})
        resp = self._responses.pop(0)
        yield ProviderStreamResponse(
            status_code=resp.status_code,
            headers=resp.headers,
            chunks=iter([resp.content]),
            max_bytes=1024 * 1024,
            abort=lambda: None,
        )


def test_legacy_payloads_and_tool_schemas_modules_are_deleted() -> None:
    orchestrator_dir = Path(__file__).resolve().parents[2] / "app" / "ai" / "workflows" / "orchestrator"
    assert not (orchestrator_dir / "payloads.py").exists()
    assert not (orchestrator_dir / "tool_schemas.py").exists()


def test_context_assembler_emits_native_multiturn_messages_and_offloads_historical_images() -> None:
    manager = SkillInjectionManager(build_workspace_skill_registry())
    assembler = ContextAssembler(manager)
    current_image = ProviderImageInput(
        media_id="media-current-1",
        content_type="image/png",
        payload=b"\x89PNG\r\n\x1a\nfake",
        filename="receipt.png",
    )
    context = _skill_context(
        conversation=[
            {
                "id": "m1",
                "role": "user",
                "content": "这是上周的冰箱照片",
                "attachments": [{"type": "image", "mediaId": "media-old-1", "alt": "旧冰箱图"}],
                "artifacts": [],
            },
            {
                "id": "m2",
                "role": "assistant",
                "content": "看到还有番茄和鸡蛋。",
                "artifacts": [
                    {
                        "id": "card-old-1",
                        "type": "inventory_summary",
                        "kind": "result_card",
                        "status": "completed",
                        "summary": "库存概览",
                        "payload": {},
                    }
                ],
            },
            {
                "id": "m3",
                "role": "user",
                "content": "帮我看下这张新小票",
                "attachments": [{"type": "image", "mediaId": "media-current-1", "alt": "新小票"}],
                "artifacts": [],
            },
        ],
        current_message="帮我看下这张新小票",
        attachments=[{"type": "image", "mediaId": "media-current-1", "alt": "新小票"}],
        images=[current_image],
    )

    with patch(
        "app.ai.workflows.orchestrator.context_assembler.now_for_family",
        return_value=datetime.fromisoformat("2026-07-10T18:35:49+08:00"),
    ):
        user_input = assembler.provider_user_input(context, [], [])

    assert isinstance(user_input, ProviderUserInput)
    # Historical turn 1 (user), turn 2 (assistant), current turn 3 (user) — trailing duplicate dropped!
    assert len(user_input.messages) == 3
    assert [m["role"] for m in user_input.messages] == ["user", "assistant", "user"]
    # Historical user message has image_ref JSON summary instead of raw binary pixels
    assert "image_ref" in user_input.messages[0]["content"]
    assert "media-old-1" in user_input.messages[0]["content"]
    assert "旧冰箱图" in user_input.messages[0]["content"]
    # Historical assistant message preserves compact artifact index
    assert "看到还有番茄和鸡蛋。" in user_input.messages[1]["content"]
    assert "card-old-1" in user_input.messages[1]["content"]
    # Current user message has plain text + trailing Layer-2 <runtime_context>
    assert extract_current_user_text(user_input) == "帮我看下这张新小票"
    runtime_ctx = parse_runtime_context(user_input)
    assert runtime_ctx["timeContext"] == {
        "timezone": "Asia/Shanghai",
        "localDate": "2026-07-10",
        "localTimeMinute": "2026-07-10T18:35:00+08:00",
        "suggestedMealType": "dinner",
    }
    assert "localDateTime" not in runtime_ctx["timeContext"]

    # Convert to Chat wire messages: Round 1 carries raw current image ONLY on the final user message
    chat_messages = openai_chat_messages("SYS", user_input, supports_vision=True)
    assert [m["role"] for m in chat_messages] == ["system", "user", "assistant", "user"]
    assert isinstance(chat_messages[1]["content"], str)
    assert isinstance(chat_messages[3]["content"], list)
    assert chat_messages[3]["content"][1]["type"] == "image_url"
    assert chat_messages[3]["content"][1]["_media_id"] == "media-current-1"

    # Responses input maps native multi-turn roles cleanly too
    resp_messages = responses_input(user_input, supports_vision=True)
    assert [m["role"] for m in resp_messages] == ["user", "assistant", "user"]
    assert resp_messages[1]["content"][0]["type"] == "output_text"
    assert resp_messages[2]["content"][1]["type"] == "input_image"

    # Vision-disabled model still fails closed
    with pytest.raises(ValueError, match="暂不支持图片识别"):
        openai_chat_messages("SYS", user_input, supports_vision=False)

    # Offloading converts the image block into a compact image_ref text block
    offloaded = offload_historical_image_blocks(chat_messages)
    assert all(part["type"] == "text" for part in offloaded[3]["content"])
    ref = json.loads(offloaded[3]["content"][1]["text"])
    assert ref == {
        "extractedSummary": "receipt.png",
        "mediaId": "media-current-1",
        "offloaded": True,
        "type": "image_ref",
    }


def test_stepwise_image_offloading_in_tool_loop_for_chat_and_responses() -> None:
    image = ProviderImageInput(
        media_id="media-fridge-42",
        content_type="image/png",
        payload=b"\x89PNG\r\n\x1a\nfridge-bytes",
        filename="fridge.png",
    )
    b64_marker = base64.b64encode(image.payload).decode("ascii")
    user_input = ProviderUserInput(
        text="看下冰箱里有什么\n\n<runtime_context>{}</runtime_context>",
        images=[image],
        messages=[
            {"role": "user", "content": "看下冰箱里有什么\n\n<runtime_context>{}</runtime_context>"},
        ],
    )
    read_tool = ToolDefinition(
        name="kitchen.read_planning_snapshot",
        display_name="快照",
        description="读取快照",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema={"type": "object"},
        permission="member",
        side_effect="read",
        handler=lambda _c, _p: {"ok": True},
    )

    # 1. Chat protocol: Round 1 sends data URL without _media_id leak; Round 2 sends image_ref only
    chat_transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_1",
                                                "type": "function",
                                                "function": {"name": "kitchen__read_planning_snapshot", "arguments": "{}"},
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ]
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse([{"choices": [{"delta": {"content": "冰箱里有番茄和鸡蛋。"}}]}]),
            ),
        ]
    )
    chat_provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_resolve_cred,
    )
    res = chat_provider.generate_with_tools(
        system="SYS",
        user=user_input,
        tools=lambda: [read_tool],
        tool_handler=lambda _n, _a, _e=None, _id=None: {"ok": True},
    )
    assert res.status == "completed"
    assert len(chat_transport.calls) == 2
    r1_wire = json.dumps(chat_transport.calls[0]["json"], ensure_ascii=False)
    r2_wire = json.dumps(chat_transport.calls[1]["json"], ensure_ascii=False)
    assert b64_marker in r1_wire
    assert "_media_id" not in r1_wire
    assert "_filename" not in r1_wire
    assert b64_marker not in r2_wire
    assert "media-fridge-42" in r2_wire
    assert "image_ref" in r2_wire

    # 2. Responses protocol: same Round 1 -> Round 2 offloading
    resp_transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse(
                    [
                        {
                            "type": "response.output_item.done",
                            "item": {
                                "type": "function_call",
                                "call_id": "call_r1",
                                "name": "kitchen__read_planning_snapshot",
                                "arguments": "{}",
                            },
                        },
                        {
                            "type": "response.completed",
                            "response": {
                                "id": "resp-1",
                                "model": "gpt-4o",
                                "status": "completed",
                                "output": [
                                    {
                                        "type": "function_call",
                                        "call_id": "call_r1",
                                        "name": "kitchen__read_planning_snapshot",
                                        "arguments": "{}",
                                    }
                                ],
                            },
                        },
                    ],
                    append_done=False,
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse(
                    [
                        {"type": "response.output_text.delta", "delta": "冰箱有番茄。"},
                        {
                            "type": "response.completed",
                            "response": {
                                "id": "resp-2",
                                "model": "gpt-4o",
                                "status": "completed",
                                "output": [
                                    {
                                        "type": "message",
                                        "content": [{"type": "output_text", "text": "冰箱有番茄。"}],
                                    }
                                ],
                            },
                        },
                    ],
                    append_done=False,
                ),
            ),
        ]
    )
    resp_provider = OpenAIResponsesChatProvider(
        binding=_binding(model="gpt-4o", options={"max_output_tokens": 512, "supports_vision": True, "runtime_protocol": "responses"}),
        transport=resp_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_resolve_cred,
    )
    resp_res = resp_provider.generate_with_tools(
        system="SYS",
        user=user_input,
        tools=lambda: [read_tool],
        tool_handler=lambda _n, _a, _e=None, _id=None: {"ok": True},
    )
    assert resp_res.status == "completed"
    r1_resp = json.dumps(resp_transport.calls[0]["json"], ensure_ascii=False)
    r2_resp = json.dumps(resp_transport.calls[1]["json"], ensure_ascii=False)
    assert b64_marker in r1_resp
    assert b64_marker not in r2_resp
    assert "media-fridge-42" in r2_resp
    assert "image_ref" in r2_resp


def test_visible_tools_keeps_skill_inject_schema_immutable_and_canonical_sorted() -> None:
    manager = SkillInjectionManager(build_workspace_skill_registry())
    context = _skill_context()
    policy = MAIN_WORKSPACE_PROFILE.capability_policy
    base_budget = OrchestratorBudgetConfig(max_business_skills_per_run=4)

    schemas_by_step: list[dict[str, Any]] = []
    for active in ([], ["meal_plan"], ["meal_plan", "shopping_list"], ["meal_plan", "shopping_list", "recipe_cook", "food_profile"]):
        state = OrchestratorRunState(
            active_skill_keys=list(active),
            profile_key="main_workspace",
            response_style="markdown_friendly",
            capability_policy=policy,
            base_budget_config=base_budget,
            budget_config=base_budget,
            injection_history=[],
            trace_round_index=1,
            message_id="msg-1",
            part_id="part-1",
            historical_tool_signatures=[],
        )
        raw_tools, _ = manager.tool_definitions(state.active_skill_keys, context, policy)
        resolved = visible_tools(raw_tools, injection_manager=manager, state=state)
        names = [tool.name for tool in resolved]
        assert names == sorted(names)
        assert "kitchen.read_planning_snapshot" in names
        inject_tool = next(tool for tool in resolved if tool.name == "skill.inject")
        schemas_by_step.append(inject_tool.input_schema)

    # skill.inject schema (maxItems & enum) is byte-identical across 0, 1, 2, 4 injected skills!
    first = json.dumps(schemas_by_step[0], sort_keys=True)
    for schema in schemas_by_step[1:]:
        assert json.dumps(schema, sort_keys=True) == first
    assert schemas_by_step[0]["properties"]["skills"]["maxItems"] == 4

    # Non-main profiles never gain kitchen.read_planning_snapshot automatically
    cook_policy = COOKING_ASSISTANT_PROFILE.capability_policy
    assert "kitchen.read_planning_snapshot" not in cook_policy.base_tools
    disabled_policy = OrchestratorCapabilityPolicy(skill_injection="disabled")
    assert "kitchen.read_planning_snapshot" not in disabled_policy.base_tools


def test_prompt_cache_key_stable_across_turns_and_tool_prefix_strategy_comparison() -> None:
    manager = SkillInjectionManager(build_workspace_skill_registry())
    assembler = ContextAssembler(manager)
    ctx_a = _skill_context(current_message="今晚吃什么？")
    ctx_b = _skill_context(
        conversation=[
            {"id": "1", "role": "user", "content": "今晚吃什么？", "artifacts": []},
            {"id": "2", "role": "assistant", "content": "可以吃番茄炒蛋。", "artifacts": []},
        ],
        current_message="换个清淡一点的",
    )
    sys_a = assembler.system_prompt(ctx_a, [])
    sys_b = assembler.system_prompt(ctx_b, [])
    assert sys_a == sys_b

    user_a = assembler.provider_user_input(ctx_a, [], [])
    user_b = assembler.provider_user_input(ctx_b, [], [])
    opts_a = prompt_cache_request_options(
        model_name="gpt-4o",
        prompt_cache_enabled=True,
        provider_protocol="chat_completions",
        system=sys_a,
        user=user_a,
        model_tools=[{"type": "function", "function": {"name": "kitchen__read_planning_snapshot"}}],
    )
    opts_b = prompt_cache_request_options(
        model_name="gpt-4o",
        prompt_cache_enabled=True,
        provider_protocol="chat_completions",
        system=sys_b,
        user=user_b,
        model_tools=[{"type": "function", "function": {"name": "kitchen__read_planning_snapshot"}}],
    )
    assert opts_a["promptCacheKey"] == opts_b["promptCacheKey"]

    comparison = compare_tool_prefix_strategies()
    assert comparison["defaultStrategy"] == "per_skill_lazy_canonical"
    assert comparison["baseOnly"]["toolCount"] == 3
    assert comparison["baseOnly"]["schemaChars"] < comparison["allStatic"]["schemaChars"]
    assert comparison["coldStartSavingsPct"] > 80.0
    assert comparison["singleSkillAvgSavingsPct"] > 40.0
