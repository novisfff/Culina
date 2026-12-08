from __future__ import annotations

import ast
from contextlib import contextmanager
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.runtime.dashscope_chat import DashScopeChatProvider
from app.ai.runtime.execution_guard import GuardedChatProvider
from app.ai.runtime.factory import (
    FamilyChatProviderFactory,
    FamilyChatProviderSelection,
    FixedChatProviderFactory,
)
from app.ai.runtime.family_transport import dashscope_compatible_endpoint_url
from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.ai.runtime.single_turn import (
    DashScopeChatSingleTurnProvider,
    ModelCapabilities,
    ModelStreamEvent,
    OpenAIChatSingleTurnProvider,
    OpenAIResponsesSingleTurnProvider,
    SingleTurnRequest,
    canonical_messages_from_prompt,
    filter_reasoning_items_for_protocol,
    infer_model_capabilities,
)
from tests.ai_infra._support import run_provider_in_agent_loop
from app.ai.runtime.types import BaseChatProvider, ChatProviderResult
from app.ai.tools.base import ToolDefinition
from app.ai.harness.workspace_runner import WorkspaceHarnessRunner
from app.ai.workflows.runner_support.user_message_preparer import UserMessagePreparer
from app.ai.workspace_service import AIApplicationService
from app.core.enums import (
    FamilyModelConfigRevisionStatus,
    FamilyModelProviderStatus,
    ModelUsageCapability,
)
from app.db.base import Base
from app.models.domain import AIAgentRun, Family, User
from app.models.family_model_settings import (
    FamilyModelCapabilityBinding,
    FamilyModelConfigRevision,
    FamilyModelProviderProfile,
    FamilyModelProviderProfileVersion,
    FamilyModelSettings,
)
from app.services.family_model_settings.network_policy import ProviderNetworkPolicy
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver
from app.services.family_model_settings.streaming import ProviderStreamResponse
from app.services.family_model_settings.transport import ProviderResponse
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)


def _binding(
    *,
    model: str = "gpt-4o",
    adapter_kind: str = "openai_compatible_http",
    url: str = "https://provider.example/v1",
    options: dict[str, Any] | None = None,
    variant_key: str = "primary",
) -> ResolvedCapabilityBinding:
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    return ResolvedCapabilityBinding(
        family_id="family-1",
        config_revision_id="rev-1",
        provider_profile_id="prof-1",
        provider_profile_version_id="pver-1",
        adapter_kind=adapter_kind,  # type: ignore[arg-type]
        auth_mode="api_key",
        endpoint=ResolvedProviderEndpoint(
            normalized_url=url.rstrip("/"),
            scheme="https" if parsed.scheme == "https" else "http",
            host=parsed.hostname or "provider.example",
            port=parsed.port or (443 if parsed.scheme == "https" else 80),
            base_path=parsed.path or "/",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        websocket_endpoint=None,
        requested_model=model,
        billing_model=model,
        capability="llm",
        variant_key=variant_key,
        billing_scheme_key="llm-split-v1",
        options=dict(options or {"max_output_tokens": 256}),
    )


def _credential_resolver(api_key: str = "sk-test-key"):
    def _resolve(binding: ResolvedCapabilityBinding, secret_version_id: str | None) -> DispatchCredential:
        return DispatchCredential(
            family_id=binding.family_id,
            provider_profile_id=binding.provider_profile_id,
            secret_version_id=secret_version_id,
            api_key=api_key,
        )

    return _resolve


def _sse_payload(events: list[dict[str, Any]], *, append_done: bool = True) -> bytes:
    chunks = [f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8") for event in events]
    if append_done:
        chunks.append(b"data: [DONE]\n\n")
    return b"".join(chunks)


class _ScriptedTransport:
    def __init__(self, responses: list[ProviderResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: object | None = None,
    ) -> ProviderResponse:
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "json": json, "stream": False})
        return self._responses.pop(0)

    @contextmanager
    def stream_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: object | None = None,
    ):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "json": json, "stream": True})
        response = self._responses.pop(0)
        yield ProviderStreamResponse(
            status_code=response.status_code,
            headers=response.headers,
            chunks=iter([response.content]),
            max_bytes=1024 * 1024,
            abort=lambda: None,
        )


def _sample_tool() -> ToolDefinition:
    return ToolDefinition(
        name="inventory.read_available_items",
        display_name="读取可用库存",
        description="读取家庭当前可用食材批次",
        input_schema={
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
            "required": ["limit"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        permission="ai:read",
        side_effect="read",
        handler=lambda _ctx, _args: {"items": []},
    )


def test_infer_model_capabilities_covers_reasoning_strict_and_overrides() -> None:
    gpt4o = infer_model_capabilities(protocol="openai_chat", model_name="gpt-4o", options={"supports_vision": True})
    assert isinstance(gpt4o, ModelCapabilities)
    assert gpt4o.protocol == "openai_chat"
    assert gpt4o.supports_vision is True
    assert gpt4o.supports_temperature is True
    assert gpt4o.supports_strict_tools is True
    assert gpt4o.reasoning_mode == "none"

    gpt5 = infer_model_capabilities(protocol="openai_responses", model_name="gpt-5-mini", options={})
    assert gpt5.supports_temperature is False
    assert gpt5.supports_strict_tools is True
    assert gpt5.reasoning_mode == "openai_reasoning_effort"

    o3 = infer_model_capabilities(protocol="openai_responses", model_name="openai/o3-mini", options={})
    assert o3.supports_temperature is False
    assert o3.reasoning_mode == "openai_reasoning_effort"

    deepseek_r1 = infer_model_capabilities(protocol="openai_chat", model_name="deepseek-reasoner", options={})
    assert deepseek_r1.supports_temperature is False
    assert deepseek_r1.supports_strict_tools is False
    assert deepseek_r1.reasoning_mode == "chat_reasoning_content"

    qwen_thinking = infer_model_capabilities(
        protocol="dashscope_chat",
        model_name="qwen3-max",
        options={"enable_thinking": True, "max_output_tokens": 2048, "max_context_tokens": 65536},
    )
    assert qwen_thinking.protocol == "dashscope_chat"
    assert qwen_thinking.supports_temperature is False
    assert qwen_thinking.reasoning_mode == "chat_reasoning_content"
    assert qwen_thinking.max_output_tokens == 2048
    assert qwen_thinking.max_context_tokens == 65536

    overridden = infer_model_capabilities(
        protocol="dashscope_chat",
        model_name="qwen-plus",
        options={
            "supports_temperature": False,
            "supports_strict_tools": True,
            "reasoning_mode": "chat_reasoning_content",
            "prompt_cache_enabled": False,
        },
    )
    assert overridden.supports_temperature is False
    assert overridden.supports_strict_tools is True
    assert overridden.supports_prompt_cache is False
    assert overridden.reasoning_mode == "chat_reasoning_content"


def test_reasoning_models_omit_temperature_and_non_reasoning_keep_it() -> None:
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "好的"}}]}]),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"type": "response.output_text.delta", "delta": "明白"},
                        {"type": "response.completed", "response": {"id": "resp-1", "model": "o3-mini", "output": []}},
                    ],
                    append_done=False,
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "收到"}}]}]),
            ),
        ]
    )

    r1_provider = OpenAIChatSingleTurnProvider(
        binding=_binding(model="deepseek-reasoner"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    r1_provider.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            temperature=0.0,
        )
    )
    assert "temperature" not in transport.calls[0]["json"]

    o3_provider = OpenAIResponsesSingleTurnProvider(
        binding=_binding(model="o3-mini", options={"runtime_protocol": "responses", "reasoning_effort": "medium"}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    o3_provider.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            temperature=0.0,
        )
    )
    assert "temperature" not in transport.calls[1]["json"]
    assert transport.calls[1]["json"]["reasoning"] == {"effort": "medium"}

    gpt4o_provider = OpenAIChatSingleTurnProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    gpt4o_provider.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            temperature=0.0,
        )
    )
    assert transport.calls[2]["json"]["temperature"] == 0.0


def test_chat_reasoning_content_streams_roundtrips_same_protocol_and_strips_cross_protocol() -> None:
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"choices": [{"delta": {"reasoning_content": "先查"}}]},
                        {"choices": [{"delta": {"reasoning_content": "库存"}}]},
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call-r1-1",
                                                "function": {"name": "inventory_read_available_items", "arguments": '{"limit": 5}'},
                                            }
                                        ]
                                    }
                                }
                            ]
                        },
                    ]
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "库存已查好。"}}]}]),
            ),
        ]
    )
    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="deepseek-reasoner"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )

    events = list(
        provider.stream_turn(
            SingleTurnRequest(
                messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "查库存"}],
                tools=[_sample_tool()],
            )
        )
    )
    assert [event.kind for event in events[:3]] == ["reasoning_delta", "reasoning_delta", "tool_call_preview"]
    assert "".join(event.text for event in events if event.kind == "reasoning_delta") == "先查库存"
    assert events[-1].kind == "turn_completed"
    first_result = events[-1].result
    assert first_result is not None
    assert first_result.reasoning_text == "先查库存"
    assert first_result.reasoning_items == [
        {
            "protocol": "openai_chat",
            "kind": "chat_reasoning_content",
            "item": {"reasoning_content": "先查库存"},
        }
    ]

    # Roundtrip inside same protocol attaches assistant.reasoning_content
    second_result = provider.single_turn.complete_turn(
        SingleTurnRequest(
            messages=[
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "查库存"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-r1-1",
                            "type": "function",
                            "function": {"name": "inventory_read_available_items", "arguments": '{"limit": 5}'},
                        }
                    ],
                    "reasoning_items": first_result.reasoning_items,
                },
                {"role": "tool", "tool_call_id": "call-r1-1", "content": '{"items": []}'},
            ]
        )
    )
    assert second_result.text == "库存已查好。"
    sent_assistant = transport.calls[1]["json"]["messages"][2]
    assert sent_assistant["reasoning_content"] == "先查库存"
    assert "reasoning_items" not in sent_assistant

    # Cross-protocol filtering strips foreign reasoning items completely
    assert filter_reasoning_items_for_protocol(first_result.reasoning_items, target_protocol="dashscope_chat") == []
    assert filter_reasoning_items_for_protocol(first_result.reasoning_items, target_protocol="openai_responses") == []


def test_responses_encrypted_reasoning_items_roundtrip_and_strip_on_other_protocols() -> None:
    reasoning_item = {
        "type": "reasoning",
        "id": "rs_01",
        "summary": [{"type": "summary_text", "text": "checking inventory"}],
        "encrypted_content": "enc_blob_xyz",
    }
    function_call = {
        "type": "function_call",
        "call_id": "call-resp-1",
        "name": "inventory_read_available_items",
        "arguments": '{"limit": 3}',
        "status": "completed",
    }
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"type": "response.reasoning_summary_text.delta", "delta": "thinking..."},
                        {"type": "response.output_item.done", "item": reasoning_item},
                        {"type": "response.output_item.done", "item": function_call},
                        {
                            "type": "response.completed",
                            "response": {
                                "id": "resp-turn-1",
                                "model": "gpt-5-mini",
                                "output": [reasoning_item, function_call],
                            },
                        },
                    ],
                    append_done=False,
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"type": "response.output_text.delta", "delta": "完成"},
                        {"type": "response.completed", "response": {"id": "resp-turn-2", "model": "gpt-5-mini", "output": []}},
                    ],
                    append_done=False,
                ),
            ),
        ]
    )
    provider = OpenAIResponsesChatProvider(
        binding=_binding(model="gpt-5-mini", options={"runtime_protocol": "responses"}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )

    result = run_provider_in_agent_loop(
        provider,
        system="sys",
        user="查一下库存",
        tools=lambda: [_sample_tool()],
        tool_handler=lambda _name, _args: {"items": []},
    )
    assert result.status == "completed"
    assert result.text == "完成"
    assert len(transport.calls) == 2
    assert "temperature" not in transport.calls[0]["json"]
    assert "stream_options" not in transport.calls[0]["json"]
    assert transport.calls[0]["json"]["include"] == ["reasoning.encrypted_content"]
    second_input = transport.calls[1]["json"]["input"]
    reasoning_positions = [idx for idx, item in enumerate(second_input) if item.get("type") == "reasoning"]
    call_positions = [idx for idx, item in enumerate(second_input) if item.get("type") == "function_call"]
    assert reasoning_positions and call_positions
    assert reasoning_positions[0] < call_positions[0]
    assert second_input[reasoning_positions[0]]["encrypted_content"] == "enc_blob_xyz"

    # Foreign OpenAI Responses encrypted reasoning is stripped when sent to Chat Completions
    chat_transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "降级成功"}}]}]),
            )
        ]
    )
    chat_provider = OpenAIChatSingleTurnProvider(
        binding=_binding(model="gpt-4o"),
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    chat_provider.complete_turn(
        SingleTurnRequest(
            messages=[
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
                {
                    "role": "assistant",
                    "content": "思考完毕",
                    "reasoning_items": [
                        {
                            "protocol": "openai_responses",
                            "kind": "responses_reasoning",
                            "item": reasoning_item,
                        }
                    ],
                },
                {"role": "user", "content": "继续"},
            ]
        )
    )
    wire_assistant = chat_transport.calls[0]["json"]["messages"][2]
    assert "reasoning_content" not in wire_assistant
    assert "reasoning_items" not in wire_assistant
    assert "enc_blob_xyz" not in json.dumps(chat_transport.calls[0]["json"])


def test_strict_tools_honors_capabilities_and_degrades_safely() -> None:
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "ok"}}]}]),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "ok"}}]}]),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"type": "response.output_text.delta", "delta": "ok"},
                        {"type": "response.completed", "response": {"id": "r1", "model": "gpt-5", "output": []}},
                    ],
                    append_done=False,
                ),
            ),
        ]
    )

    strict_chat = OpenAIChatSingleTurnProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    strict_chat.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            tools=[_sample_tool()],
            strict_tools=True,
        )
    )
    assert transport.calls[0]["json"]["tools"][0]["function"]["strict"] is True

    non_strict_dashscope = DashScopeChatSingleTurnProvider(
        binding=_binding(
            model="qwen-plus",
            adapter_kind="dashscope",
            url="https://dashscope.aliyuncs.com/api/v1",
        ),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    non_strict_dashscope.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            tools=[_sample_tool()],
            strict_tools=True,
        )
    )
    assert "strict" not in transport.calls[1]["json"]["tools"][0]["function"]
    assert transport.calls[1]["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"

    strict_responses = OpenAIResponsesSingleTurnProvider(
        binding=_binding(model="gpt-5", options={"runtime_protocol": "responses"}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    strict_responses.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            tools=[_sample_tool()],
            strict_tools=True,
        )
    )
    assert transport.calls[2]["json"]["tools"][0]["strict"] is True


def test_dashscope_transport_unification_and_legacy_compat_removal() -> None:
    # AST guard: dashscope_chat.py must never import openai SDK directly
    dashscope_path = Path(__file__).resolve().parents[2] / "app" / "ai" / "runtime" / "dashscope_chat.py"
    tree = ast.parse(dashscope_path.read_text(encoding="utf-8"))
    imported_modules = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert "openai" not in imported_modules

    # URL mapping preserves scheme/host/port while mapping /api/v1 -> /compatible-mode/v1
    api_binding = _binding(adapter_kind="dashscope", url="https://dashscope.aliyuncs.com/api/v1")
    compat_binding = _binding(adapter_kind="dashscope", url="https://dashscope.aliyuncs.com/compatible-mode/v1")
    local_binding = _binding(adapter_kind="dashscope", url="http://127.0.0.1:18080/v1")
    assert (
        dashscope_compatible_endpoint_url(api_binding, "chat/completions")
        == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    )
    assert (
        dashscope_compatible_endpoint_url(compat_binding, "chat/completions")
        == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    )
    assert (
        dashscope_compatible_endpoint_url(local_binding, "chat/completions")
        == "http://127.0.0.1:18080/v1/chat/completions"
    )

    # Binding without transport fails closed
    with pytest.raises(ValueError, match="family_model_llm_transport_required"):
        DashScopeChatProvider(binding=api_binding)

    # Legacy compat kwargs removed from chat & responses providers
    for cls in (OpenAICompatibleChatProvider, OpenAIResponsesChatProvider):
        with pytest.raises(TypeError):
            cls(model_name="m", api_base="https://example.invalid/v1")  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            cls(model_name="m", api_key="sk-legacy")  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            cls(model_name="m", timeout_seconds=5.0)  # type: ignore[call-arg]

    chat = OpenAICompatibleChatProvider(model_name="gpt-4o")
    resp = OpenAIResponsesChatProvider(model_name="gpt-5-mini")
    assert not hasattr(chat, "openai_client")
    assert not hasattr(resp, "client")


def test_guarded_provider_guards_stream_turn_generator() -> None:
    guard_calls: list[str] = []
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "你好"}}]}]),
            )
        ]
    )
    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    guarded = GuardedChatProvider(provider, lambda: guard_calls.append("checked"))
    events = list(guarded.stream_turn(SingleTurnRequest(messages=[{"role": "user", "content": "hi"}])))
    assert any(event.kind == "text_delta" and event.text == "你好" for event in events)
    assert events[-1].kind == "turn_completed"
    assert len(guard_calls) >= 2  # once on stream_turn enter + once in check_dispatch_guard


def test_llm_fast_resolver_fallback_factory_and_recipe_cook_page_routing() -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    policy = ProviderNetworkPolicy(resolver=type("_R", (), {"resolve_all": staticmethod(lambda _h: ("93.184.216.34",))})())

    try:
        with SessionLocal() as db:
            db.add(Family(id="fam-tier", name="测试家庭"))
            db.add(User(id="user-tier", username="tier_u", display_name="小厨"))
            db.add(
                FamilyModelProviderProfile(
                    id="prof-tier",
                    family_id="fam-tier",
                    display_name="Primary Provider",
                    status=FamilyModelProviderStatus.ACTIVE,
                    credential_scope_checksum="chk-1",
                )
            )
            db.flush()
            db.add(
                FamilyModelProviderProfileVersion(
                    id="pver-tier",
                    family_id="fam-tier",
                    profile_id="prof-tier",
                    version_number=1,
                    adapter_kind="openai_compatible_http",
                    auth_mode="api_key",
                    api_base_url="https://provider.example/v1",
                    credential_scope_checksum="chk-1",
                    endpoint_fingerprint="fp-1",
                )
            )
            db.add(
                FamilyModelConfigRevision(
                    id="rev-only-primary",
                    family_id="fam-tier",
                    version_number=1,
                    status=FamilyModelConfigRevisionStatus.PUBLISHED,
                    config_checksum="s1",
                    published_by="user-tier",
                )
            )
            db.add(
                FamilyModelConfigRevision(
                    id="rev-with-fast",
                    family_id="fam-tier",
                    version_number=2,
                    status=FamilyModelConfigRevisionStatus.PUBLISHED,
                    config_checksum="s2",
                    published_by="user-tier",
                )
            )
            db.flush()
            db.add(
                FamilyModelCapabilityBinding(
                    id="bind-primary-1",
                    family_id="fam-tier",
                    config_revision_id="rev-only-primary",
                    capability=ModelUsageCapability.LLM,
                    variant_key="primary",
                    enabled=True,
                    provider_profile_id="prof-tier",
                    provider_profile_version_id="pver-tier",
                    requested_model="gpt-5",
                    billing_scheme_key="llm-split-v1",
                    options_json={"max_output_tokens": 1024},
                    identity_checksum="ic-1",
                )
            )
            db.add_all(
                [
                    FamilyModelCapabilityBinding(
                        id="bind-primary-2",
                        family_id="fam-tier",
                        config_revision_id="rev-with-fast",
                        capability=ModelUsageCapability.LLM,
                        variant_key="primary",
                        enabled=True,
                        provider_profile_id="prof-tier",
                        provider_profile_version_id="pver-tier",
                        requested_model="gpt-5",
                        billing_scheme_key="llm-split-v1",
                        options_json={"max_output_tokens": 1024},
                        identity_checksum="ic-2",
                    ),
                    FamilyModelCapabilityBinding(
                        id="bind-fast-2",
                        family_id="fam-tier",
                        config_revision_id="rev-with-fast",
                        capability=ModelUsageCapability.LLM,
                        variant_key="fast",
                        enabled=True,
                        provider_profile_id="prof-tier",
                        provider_profile_version_id="pver-tier",
                        requested_model="gpt-4o-mini",
                        billing_scheme_key="llm-split-v1",
                        options_json={"max_output_tokens": 512},
                        identity_checksum="ic-3",
                    ),
                ]
            )
            db.add(
                FamilyModelSettings(
                    family_id="fam-tier",
                    active_config_revision_id="rev-only-primary",
                    version_number=1,
                )
            )
            db.commit()

            resolver = FamilyModelConfigurationResolver(db, network_policy=policy)
            # Without llm:fast configured, tier="fast" automatically falls back to primary
            resolved_fallback = resolver.resolve_llm_tier("fam-tier", tier="fast")
            assert resolved_fallback.requested_model == "gpt-5"
            assert resolved_fallback.variant_key == "primary"

            # With llm:fast configured on revision 2, tier="fast" resolves fast binding
            resolved_fast = resolver.resolve_llm_tier("fam-tier", config_revision_id="rev-with-fast", tier="fast")
            assert resolved_fast.requested_model == "gpt-4o-mini"
            assert resolved_fast.variant_key == "fast"
            resolved_primary = resolver.resolve_llm_tier("fam-tier", config_revision_id="rev-with-fast", tier="primary")
            assert resolved_primary.requested_model == "gpt-5"
            assert resolved_primary.variant_key == "primary"

            # Factory selection exposes fast + provider_for_tier
            factory = FamilyChatProviderFactory(
                session_factory=SessionLocal,
                resolver_factory=lambda session: FamilyModelConfigurationResolver(session, network_policy=policy),
            )
            sel_primary_only = factory.for_run_revision(db, family_id="fam-tier", config_revision_id="rev-only-primary")
            assert sel_primary_only.fast is None
            assert sel_primary_only.provider_for_tier("fast") is sel_primary_only.primary
            assert sel_primary_only.binding_for_tier("fast") is sel_primary_only.primary_binding

            sel_with_fast = factory.for_run_revision(db, family_id="fam-tier", config_revision_id="rev-with-fast")
            assert sel_with_fast.fast is not None
            assert sel_with_fast.provider_for_tier("fast") is sel_with_fast.fast
            assert sel_with_fast.provider_for_tier("fast").model_name == "gpt-4o-mini"
            assert sel_with_fast.provider_for_tier("primary").model_name == "gpt-5"

            # Activate rev-with-fast and verify UserMessagePreparer + runner route recipe_cook_page to fast
            settings_row = db.get(FamilyModelSettings, "fam-tier")
            assert settings_row is not None
            settings_row.active_config_revision_id = "rev-with-fast"
            db.commit()

            preparer = UserMessagePreparer(db=db, provider_factory=factory, json_record=lambda v: v)
            cook_prepared = preparer.prepare(
                family_id="fam-tier",
                user_id="user-tier",
                conversation_id=None,
                prompt="把计时器暂停",
                message_summary="把计时器暂停",
                client_message_id=None,
                client_run_id="run-cook-tier",
                quick_task=None,
                subject={"type": "recipe", "source": "recipe_cook_page", "extra": {"surface": "recipe_cook_page"}},
            )
            cook_run = db.get(AIAgentRun, cook_prepared.run_id)
            assert cook_run is not None
            assert cook_run.model == "gpt-4o-mini"

            normal_prepared = preparer.prepare(
                family_id="fam-tier",
                user_id="user-tier",
                conversation_id=None,
                prompt="今晚吃什么",
                message_summary="今晚吃什么",
                client_message_id=None,
                client_run_id="run-main-tier",
                quick_task=None,
                subject=None,
            )
            normal_run = db.get(AIAgentRun, normal_prepared.run_id)
            assert normal_run is not None
            assert normal_run.model == "gpt-5"

            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider_factory=factory))
            runner._bind_provider_for_run(family_id="fam-tier", run_id=cook_run.id)
            assert runner.provider.model_name == "gpt-4o-mini"

            runner._bind_provider_for_run(family_id="fam-tier", run_id=normal_run.id)
            assert runner.provider.model_name == "gpt-5"
    finally:
        engine.dispose()


def test_fixed_chat_provider_factory_supports_optional_fast_provider() -> None:
    class _StubProvider(BaseChatProvider):
        def __init__(self, name: str) -> None:
            self.model_name = name

        def generate(self, *, system: str, user: Any, **_: Any) -> ChatProviderResult:
            del system, user
            return ChatProviderResult(text="ok", status="completed", model=self.model_name)

    primary = _StubProvider("strong-model")
    fast = _StubProvider("fast-model")
    factory = FixedChatProviderFactory(primary, fast_provider=fast)
    selection = factory.for_active_family(None, family_id="fam")  # type: ignore[arg-type]
    assert isinstance(selection, FamilyChatProviderSelection)
    assert selection.provider_for_tier("primary") is primary
    assert selection.provider_for_tier("fast") is fast


def test_responses_strips_unencrypted_reasoning_items_and_supports_non_streaming() -> None:
    unencrypted_reasoning = {"type": "reasoning", "id": "rs_no_cipher", "summary": []}
    function_call = {
        "type": "function_call",
        "call_id": "call-no-enc",
        "name": "inventory_read_available_items",
        "arguments": '{"limit": 2}',
        "status": "completed",
    }
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"type": "response.output_item.done", "item": unencrypted_reasoning},
                        {"type": "response.output_item.done", "item": function_call},
                        {
                            "type": "response.completed",
                            "response": {"id": "resp-1", "model": "gpt-5-mini", "output": [unencrypted_reasoning, function_call]},
                        },
                    ],
                    append_done=False,
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"type": "response.output_text.delta", "delta": "完成"},
                        {"type": "response.completed", "response": {"id": "resp-2", "model": "gpt-5-mini", "output": []}},
                    ],
                    append_done=False,
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "resp-nonstream",
                        "model": "gpt-5-mini",
                        "output": [
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": "非流式回复"}],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
            ),
        ]
    )
    provider = OpenAIResponsesChatProvider(
        binding=_binding(model="gpt-5-mini", options={"runtime_protocol": "responses"}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    result = run_provider_in_agent_loop(
        provider,
        system="sys",
        user="hi",
        tools=lambda: [_sample_tool()],
        tool_handler=lambda _name, _args: {"items": []},
    )
    assert result.status == "completed"
    # Unencrypted reasoning item must NOT be replayed under store=False
    assert all(item.get("type") != "reasoning" for item in transport.calls[1]["json"]["input"])

    # Non-streaming Responses single-turn call respects stream=False
    non_stream = provider.single_turn.complete_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], stream=False)
    )
    assert non_stream.text == "非流式回复"
    assert transport.calls[2]["stream"] is False
    assert "stream" not in transport.calls[2]["json"]


def test_openai_reasoning_chat_uses_max_completion_tokens_and_request_level_thinking_omits_temp() -> None:
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "ok1"}}]}]),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "ok2"}}]}]),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "ok3"}}]}]),
            ),
        ]
    )

    o3_chat = OpenAIChatSingleTurnProvider(
        binding=_binding(model="o3-mini"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    o3_chat.complete_turn(SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], temperature=0.0))
    assert "max_completion_tokens" in transport.calls[0]["json"]
    assert "max_tokens" not in transport.calls[0]["json"]
    assert "temperature" not in transport.calls[0]["json"]

    qwen_provider = DashScopeChatSingleTurnProvider(
        binding=_binding(model="qwen3-max", adapter_kind="dashscope", url="https://dashscope.aliyuncs.com/api/v1"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    # Request-level enable_thinking=True omits temperature
    qwen_provider.complete_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], temperature=0.0, enable_thinking=True)
    )
    assert transport.calls[1]["json"]["enable_thinking"] is True
    assert "temperature" not in transport.calls[1]["json"]

    # Explicit enable_thinking=False is forwarded and preserves temperature
    qwen_provider.complete_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], temperature=0.0, enable_thinking=False)
    )
    assert transport.calls[2]["json"]["enable_thinking"] is False
    assert transport.calls[2]["json"]["temperature"] == 0.0

    # Empty reasoning_effort string does not misclassify non-reasoning models
    empty_effort = infer_model_capabilities(
        protocol="openai_responses",
        model_name="gpt-4o",
        options={"reasoning_effort": ""},
    )
    assert empty_effort.reasoning_mode == "none"
    assert empty_effort.supports_temperature is True


def test_chat_multi_round_missing_tool_call_ids_are_unique_and_cross_protocol_raw_is_stripped() -> None:
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "function": {"name": "inventory_read_available_items", "arguments": '{"limit": 1}'},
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
                content=_sse_payload(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "function": {"name": "inventory_read_available_items", "arguments": '{"limit": 2}'},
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
                content=_sse_payload([{"choices": [{"delta": {"content": "完成两轮"}}]}]),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "clean"}}]}]),
            ),
        ]
    )
    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    seen_call_ids: list[str | None] = []

    def _tool_handler(_name: str, _args: dict[str, Any], _event_id: str | None = None, call_id: str | None = None):
        seen_call_ids.append(call_id)
        return {"items": []}

    result = run_provider_in_agent_loop(
        provider,
        system="sys",
        user="hi",
        tools=lambda: [_sample_tool()],
        tool_handler=_tool_handler,
    )
    assert result.status == "completed"
    assert seen_call_ids == ["tool_call_1", "tool_call_2"]

    # Cross-protocol replay strips `_raw` from chat wire payload
    provider.single_turn.complete_turn(
        SingleTurnRequest(
            messages=[
                {"role": "user", "content": "hi"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-x",
                            "type": "function",
                            "function": {"name": "inventory_read_available_items", "arguments": '{"limit": 1}'},
                            "_raw": {"type": "function_call", "item_id": "fc_private"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call-x", "content": "{}"},
            ]
        )
    )
    sent_tool_call = transport.calls[3]["json"]["messages"][1]["tool_calls"][0]
    assert "_raw" not in sent_tool_call
    assert set(sent_tool_call.keys()) == {"id", "type", "function"}


def test_strict_tools_gates_per_tool_schema_compatibility_and_cache_key_matches_binding_option() -> None:
    from app.ai.runtime.tooling import is_strict_tool_schema_compatible

    compilable_optional_tool = ToolDefinition(
        name="skill.inject",
        display_name="注入技能",
        description="按需注入技能",
        input_schema={
            "type": "object",
            "properties": {
                "skills": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"},
            },
            "required": ["skills"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        permission="ai:read",
        side_effect="control",
        handler=lambda _ctx, _args: {},
    )
    open_dict_tool = ToolDefinition(
        name="changeset.update_item",
        display_name="更新暂存项",
        description="更新自由结构载荷",
        input_schema={
            "type": "object",
            "properties": {
                "itemDraftId": {"type": "string"},
                "payload": {"type": "object"},
            },
            "required": ["itemDraftId"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        permission="ai:control",
        side_effect="control",
        handler=lambda _ctx, _args: {},
    )
    assert is_strict_tool_schema_compatible(_sample_tool().input_schema) is True
    assert is_strict_tool_schema_compatible(compilable_optional_tool.input_schema) is False
    assert is_strict_tool_schema_compatible(open_dict_tool.input_schema) is False

    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload([{"choices": [{"delta": {"content": "ok"}}]}]),
            )
        ]
    )
    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o", options={"max_output_tokens": 256, "strict_tools": True}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    provider.complete_turn(
        SingleTurnRequest(
            messages=canonical_messages_from_prompt("sys", "hi", supports_vision=False),
            tools=[_sample_tool(), compilable_optional_tool, open_dict_tool],
            strict_tools=True,
        )
    )
    sent_tools = {item["function"]["name"]: item["function"] for item in transport.calls[0]["json"]["tools"]}
    assert sent_tools["inventory_read_available_items"]["strict"] is True
    # PR-H2-03: closed optional fields compile losslessly to strict=True (widened to nullable + required).
    assert sent_tools["skill_inject"]["strict"] is True
    assert sent_tools["skill_inject"]["parameters"]["properties"]["reason"]["type"] == ["string", "null"]
    assert set(sent_tools["skill_inject"]["parameters"]["required"]) == {"skills", "reason"}
    # Truly open-dict tools fail closed to strict=False rather than amputating `payload`.
    assert "strict" not in sent_tools["changeset_update_item"]


def test_openai_chat_strict_tool_call_strips_optional_nulls_without_frozen_error() -> None:
    compilable_optional_tool = ToolDefinition(
        name="skill.inject",
        display_name="注入技能",
        description="按需注入技能",
        input_schema={
            "type": "object",
            "properties": {
                "skills": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"},
                "note": {"type": ["string", "null"]},
            },
            "required": ["skills"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        permission="ai:control",
        side_effect="control",
        handler=lambda _ctx, _args: {"ok": True},
    )
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call-strict-1",
                                                "function": {
                                                    "name": "skill_inject",
                                                    "arguments": '{"skills":["meal_plan"],"reason":null,"note":null}',
                                                },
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
                content=_sse_payload([{"choices": [{"delta": {"content": "done"}}]}]),
            ),
        ]
    )
    received_calls: list[tuple[str, dict[str, object]]] = []

    def _handle(name: str, args: dict[str, object]) -> dict[str, object]:
        received_calls.append((name, dict(args)))
        return {"ok": True}

    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o", options={"max_output_tokens": 256, "strict_tools": True}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    result = run_provider_in_agent_loop(
        provider,
        system="sys",
        user="hi",
        tools=lambda: [compilable_optional_tool],
        tool_handler=_handle,
    )
    assert result.text == "done"
    assert received_calls == [("skill.inject", {"skills": ["meal_plan"], "note": None})]


def test_execution_lease_lost_propagates_and_dispatch_guard_covers_retries_and_complete_turn() -> None:
    from app.services.ai_operations.execution_lease import ExecutionLeaseLost

    # 1. ExecutionLeaseLost propagates out of tool_loop and generate without being swallowed
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call-lease",
                                                "function": {"name": "inventory_read_available_items", "arguments": '{"limit": 1}'},
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ]
                ),
            )
        ]
    )
    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    with pytest.raises(ExecutionLeaseLost):
        run_provider_in_agent_loop(
            provider,
            system="sys",
            user="hi",
            tools=lambda: [_sample_tool()],
            tool_handler=lambda _n, _a: (_ for _ in ()).throw(ExecutionLeaseLost("lease lost")),
        )

    # 2. Dispatch guard runs on every optional-param fallback attempt and on complete_turn
    attempts = 0
    guard_hits = 0

    class _RetryingTransport:
        @contextmanager
        def stream_request(self, method, url, *, headers, json=None):
            nonlocal attempts
            del method, url, headers, json
            attempts += 1
            if attempts == 1:
                raise TypeError("unexpected keyword argument 'prompt_cache_key'")
            yield ProviderStreamResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                chunks=iter([_sse_payload([{"choices": [{"delta": {"content": "ok"}}]}])]),
                max_bytes=1024 * 1024,
                abort=lambda: None,
            )

    def _guard():
        nonlocal guard_hits
        guard_hits += 1

    single = OpenAIChatSingleTurnProvider(
        binding=_binding(model="gpt-4o"),
        transport=_RetryingTransport(),  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    guarded_single = GuardedChatProvider(single, _guard)
    turn_result = guarded_single.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            prompt_cache_options={"promptCacheKey": "culina:abc"},
        )
    )
    assert turn_result.text == "ok"
    assert attempts == 2
    assert guard_hits == 3  # 1 on complete_turn entry + 1 per send attempt (2)


def test_trace_redaction_protects_reasoning_content_and_encrypted_content() -> None:
    from app.ai.observability.redaction import redact_for_trace

    sample = {
        "role": "assistant",
        "content": "秘密餐食内容",
        "reasoning_content": "用户对花生严重过敏，避免花生",
        "encrypted_content": "enc_secret_ciphertext_999",
    }
    redacted = redact_for_trace(sample, payload_mode="redacted", capture_message_content=False)
    assert redacted["encrypted_content"] == "[REDACTED]"
    assert isinstance(redacted["reasoning_content"], dict)
    assert "花生" not in json.dumps(redacted, ensure_ascii=False)

    full_mode = redact_for_trace(sample, payload_mode="full", capture_message_content=True)
    assert full_mode["encrypted_content"] == "[REDACTED]"


def test_responses_incomplete_records_usage_and_aborted_stream_closes_exchange() -> None:
    recorded: list[Any] = []
    exchange_events: list[tuple[str, dict[str, Any]]] = []

    class _FakeExchange:
        def finish(self, **kwargs):
            exchange_events.append(("finish", kwargs))

        def fail(self, **kwargs):
            exchange_events.append(("fail", kwargs))

    class _FakeRecorder:
        def start_exchange(self, **_kwargs):
            return _FakeExchange()

        def stream_chunks_payload(self, chunks):
            return [{"text": c} for c in chunks]

        def extract_token_usage(self, _resp):
            return None

    from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
    from app.services.model_usage.types import UsageAttribution

    attribution = UsageAttribution(
        family_id="family-1",
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id="user-1",
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id="run-inc",
    )

    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {
                            "type": "response.incomplete",
                            "response": {
                                "id": "resp-inc-1",
                                "model": "gpt-5-mini",
                                "usage": {"input_tokens": 20, "output_tokens": 10},
                                "incomplete_details": {"reason": "max_output_tokens"},
                            },
                        }
                    ],
                    append_done=False,
                ),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"choices": [{"delta": {"content": "A"}}]},
                        {"choices": [{"delta": {"content": "B"}}]},
                    ]
                ),
            ),
        ]
    )
    resp_single = OpenAIResponsesSingleTurnProvider(
        binding=_binding(model="gpt-5-mini", options={"runtime_protocol": "responses"}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
        usage_recorder=lambda record, **_kw: recorded.append(record) or "evt-1",
    )
    with pytest.raises(RuntimeError, match="max_output_tokens"):
        resp_single.complete_turn(
            SingleTurnRequest(
                messages=[{"role": "user", "content": "hi"}],
                usage_attribution=attribution,
                trace_recorder=_FakeRecorder(),
            )
        )
    assert len(recorded) == 1

    # Early GeneratorExit marks trace exchange failed instead of leaving it running
    chat_single = OpenAIChatSingleTurnProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    stream = chat_single.stream_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], trace_recorder=_FakeRecorder())
    )
    first = next(stream)
    assert first.kind == "text_delta"
    stream.close()
    assert exchange_events[-1][0] == "fail"
    assert exchange_events[-1][1]["error_code"] == "stream_aborted"


def test_disabled_fast_provider_falls_back_to_primary_without_breaking_primary_paths() -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    policy = ProviderNetworkPolicy(resolver=type("_R", (), {"resolve_all": staticmethod(lambda _h: ("93.184.216.34",))})())
    try:
        with SessionLocal() as db:
            db.add(Family(id="fam-fallback", name="回落家庭"))
            db.add(User(id="user-fallback", username="fb_u", display_name="小厨"))
            db.add_all(
                [
                    FamilyModelProviderProfile(
                        id="prof-primary",
                        family_id="fam-fallback",
                        display_name="Primary Active",
                        status=FamilyModelProviderStatus.ACTIVE,
                        credential_scope_checksum="chk-p",
                    ),
                    FamilyModelProviderProfile(
                        id="prof-fast-disabled",
                        family_id="fam-fallback",
                        display_name="Fast Disabled",
                        status=FamilyModelProviderStatus.DISABLED,
                        credential_scope_checksum="chk-f",
                    ),
                ]
            )
            db.flush()
            db.add_all(
                [
                    FamilyModelProviderProfileVersion(
                        id="pver-primary",
                        family_id="fam-fallback",
                        profile_id="prof-primary",
                        version_number=1,
                        adapter_kind="openai_compatible_http",
                        auth_mode="api_key",
                        api_base_url="https://primary.example/v1",
                        credential_scope_checksum="chk-p",
                        endpoint_fingerprint="fp-p",
                    ),
                    FamilyModelProviderProfileVersion(
                        id="pver-fast",
                        family_id="fam-fallback",
                        profile_id="prof-fast-disabled",
                        version_number=1,
                        adapter_kind="openai_compatible_http",
                        auth_mode="api_key",
                        api_base_url="https://fast.example/v1",
                        credential_scope_checksum="chk-f",
                        endpoint_fingerprint="fp-f",
                    ),
                ]
            )
            db.add(
                FamilyModelConfigRevision(
                    id="rev-fb",
                    family_id="fam-fallback",
                    version_number=1,
                    status=FamilyModelConfigRevisionStatus.PUBLISHED,
                    config_checksum="s-fb",
                    published_by="user-fallback",
                )
            )
            db.flush()
            db.add_all(
                [
                    FamilyModelCapabilityBinding(
                        id="bind-fb-p",
                        family_id="fam-fallback",
                        config_revision_id="rev-fb",
                        capability=ModelUsageCapability.LLM,
                        variant_key="primary",
                        enabled=True,
                        provider_profile_id="prof-primary",
                        provider_profile_version_id="pver-primary",
                        requested_model="gpt-5",
                        billing_scheme_key="llm-split-v1",
                        options_json={"max_output_tokens": 1024},
                        identity_checksum="ic-fb-p",
                    ),
                    FamilyModelCapabilityBinding(
                        id="bind-fb-f",
                        family_id="fam-fallback",
                        config_revision_id="rev-fb",
                        capability=ModelUsageCapability.LLM,
                        variant_key="fast",
                        enabled=True,
                        provider_profile_id="prof-fast-disabled",
                        provider_profile_version_id="pver-fast",
                        requested_model="gpt-4o-mini",
                        billing_scheme_key="llm-split-v1",
                        options_json={"max_output_tokens": 512},
                        identity_checksum="ic-fb-f",
                    ),
                ]
            )
            db.add(
                FamilyModelSettings(
                    family_id="fam-fallback",
                    active_config_revision_id="rev-fb",
                    version_number=1,
                )
            )
            db.commit()

            resolver = FamilyModelConfigurationResolver(db, network_policy=policy)
            resolved_fast = resolver.resolve_llm_tier("fam-fallback", tier="fast")
            assert resolved_fast.requested_model == "gpt-5"
            assert resolved_fast.variant_key == "primary"

            factory = FamilyChatProviderFactory(
                session_factory=SessionLocal,
                resolver_factory=lambda s: FamilyModelConfigurationResolver(s, network_policy=policy),
            )
            sel_active = factory.for_active_family(db, family_id="fam-fallback")
            assert sel_active.primary.model_name == "gpt-5"
            assert sel_active.fast is None
            assert sel_active.provider_for_tier("fast") is sel_active.primary

            sel_rev = factory.for_run_revision(db, family_id="fam-fallback", config_revision_id="rev-fb")
            assert sel_rev.primary.model_name == "gpt-5"
            assert sel_rev.fast is None
    finally:
        engine.dispose()


def test_dashscope_prefixed_path_mapping_and_runtime_network_constructor_inventory() -> None:
    from app.services.family_model_settings.transport import provider_network_constructor_inventory

    prefixed = _binding(adapter_kind="dashscope", url="https://gateway.example/tenant/api/v1")
    assert (
        dashscope_compatible_endpoint_url(prefixed, "chat/completions")
        == "https://gateway.example/tenant/compatible-mode/v1/chat/completions"
    )
    runtime_dir = Path(__file__).resolve().parents[2] / "app" / "ai" / "runtime"
    assert provider_network_constructor_inventory(runtime_dir) == []


def test_round2_lease_loss_propagates_cleanly_across_orchestrator_tool_loop_and_pre_exchange() -> None:
    from app.ai.runtime.execution_guard import _dispatch_guard
    from app.ai.skills.base import SkillContext
    from app.ai.skills.registry import build_workspace_skill_registry
    from app.ai.tools.base import ToolContext
    from app.ai.tools.executor import ToolExecutor
    from app.ai.tools.registry import build_workspace_tool_registry
    from app.ai.workflows.orchestrator.agent import WorkspaceOrchestratorAgent
    from app.services.ai_operations.execution_lease import ExecutionLeaseLost

    # 1. WorkspaceOrchestratorAgent.run() outer except propagates ExecutionLeaseLost directly
    class _LeaseLostProvider(BaseChatProvider):
        model_name = "gpt-4o"

        def generate_with_tools(self, **_kwargs):
            raise ExecutionLeaseLost("lease_evicted")

    span_finished = False

    class _RecordingSpan:
        span_id = "span-1"

        def finish(self, **_kwargs):
            nonlocal span_finished
            span_finished = True

        def fail(self, **_kwargs):
            nonlocal span_finished
            span_finished = True

    class _FakeTrace:
        def start_span(self, *_args, **_kwargs):
            return _RecordingSpan()

        def finish_span(self, *_args, **_kwargs):
            nonlocal span_finished
            span_finished = True

        def record_event(self, *_args, **_kwargs):
            return None

    agent = WorkspaceOrchestratorAgent(
        provider=_LeaseLostProvider(),
        skill_registry=build_workspace_skill_registry(),
    )
    tool_executor = ToolExecutor(
        build_workspace_tool_registry(),
        ToolContext(
            db=None,  # type: ignore[arg-type]
            family_id="fam-1",
            user_id="user-1",
            conversation_id="conv-1",
            run_id="run-1",
        ),
    )
    ctx = SkillContext(
        db=None,  # type: ignore[arg-type]
        family_id="fam-1",
        user_id="user-1",
        conversation_id="conv-1",
        run_id="run-1",
        conversation=[],
        current_message="帮我规划晚餐",
        tool_executor=tool_executor,
        tracer=_FakeTrace(),
    )
    with pytest.raises(ExecutionLeaseLost):
        agent.run(ctx)
    assert span_finished is False

    # 2. Lease loss in message_handler mid-stream does NOT mark exchange failed with stream_aborted
    exchange_events: list[tuple[str, dict[str, Any]]] = []

    class _FakeExchange:
        def finish(self, **kwargs):
            exchange_events.append(("finish", kwargs))

        def fail(self, **kwargs):
            exchange_events.append(("fail", kwargs))

    class _FakeRecorder:
        def start_exchange(self, **_kwargs):
            exchange_events.append(("start", {}))
            return _FakeExchange()

        def stream_chunks_payload(self, chunks):
            return [{"text": c} for c in chunks]

        def extract_token_usage(self, _resp):
            return None

    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {"choices": [{"delta": {"content": "chunk1"}}]},
                        {"choices": [{"delta": {"content": "chunk2"}}]},
                    ]
                ),
            ),
        ]
    )
    facade = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )

    def _evicted_message_handler(_delta: str) -> None:
        raise ExecutionLeaseLost("lease_lost_mid_stream")

    with pytest.raises(ExecutionLeaseLost):
        run_provider_in_agent_loop(
            facade,
            system="sys",
            user="hi",
            tools=lambda: [],
            tool_handler=lambda *_args, **_kw: {},
            message_handler=_evicted_message_handler,
            trace_recorder=_FakeRecorder(),
        )
    assert [name for name, _ in exchange_events] == ["start"]

    # 3. Lease loss BEFORE start_exchange creates zero orphan running exchange rows
    exchange_events.clear()
    token = _dispatch_guard.set(lambda: (_ for _ in ()).throw(ExecutionLeaseLost("lease_evicted_before_round")))
    try:
        with pytest.raises(ExecutionLeaseLost):
            facade.complete_turn(
                SingleTurnRequest(
                    messages=[{"role": "user", "content": "hi"}],
                    trace_recorder=_FakeRecorder(),
                )
            )
    finally:
        _dispatch_guard.reset(token)
    assert exchange_events == []


def test_round2_summary_redaction_and_safe_responses_error_formatting() -> None:
    from app.ai.observability.redaction import redact_for_trace

    sample = {
        "role": "assistant",
        "content": "秘密餐食菜单",
        "reasoning_content": "绝对机密过敏史",
        "reasoning": "内部思考秘密",
        "encrypted_content": "enc_ciphertext_secret",
    }
    summary = redact_for_trace(sample, payload_mode="summary", capture_message_content=False)
    rendered = json.dumps(summary, ensure_ascii=False)
    assert "秘密餐食菜单" not in rendered
    assert "绝对机密过敏史" not in rendered
    assert "内部思考秘密" not in rendered
    assert "enc_ciphertext_secret" not in rendered

    resp_single = OpenAIResponsesSingleTurnProvider(
        binding=_binding(model="gpt-5", options={"runtime_protocol": "responses"}),
        transport=_ScriptedTransport([]),  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    err_str = resp_single._responses_event_error(
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "error": {"code": "rate_limit", "message": "limit hit"},
                "output": [
                    {"type": "reasoning", "encrypted_content": "SUPER_SECRET_ENC"},
                    {"type": "message", "content": [{"type": "output_text", "text": "PRIVATE_USER_OUTPUT"}]},
                ],
            },
        }
    )
    assert "max_output_tokens" in err_str
    assert "rate_limit" in err_str
    assert "SUPER_SECRET_ENC" not in err_str
    assert "PRIVATE_USER_OUTPUT" not in err_str


def test_round2_responses_non_streaming_status_billing_order_and_abort() -> None:
    from app.core.enums import (
        ModelUsageAttributionKind,
        ModelUsageOperationSource,
        ModelUsageProviderOutcome,
    )
    from app.services.model_usage.types import UsageAttribution

    recorded: list[Any] = []
    exchange_events: list[tuple[str, dict[str, Any]]] = []

    class _FakeExchange:
        def finish(self, **kwargs):
            exchange_events.append(("finish", kwargs))

        def fail(self, **kwargs):
            exchange_events.append(("fail", kwargs))

    class _FakeRecorder:
        def start_exchange(self, **_kwargs):
            return _FakeExchange()

        def stream_chunks_payload(self, chunks):
            return [{"text": c} for c in chunks]

        def extract_token_usage(self, _resp):
            return None

    attribution = UsageAttribution(
        family_id="family-1",
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id="user-1",
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id="run-nonstream",
    )

    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "resp-ns-inc",
                        "model": "gpt-5",
                        "status": "incomplete",
                        "incomplete_details": {"reason": "max_output_tokens"},
                        "usage": {"input_tokens": 15, "output_tokens": 30},
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": "partial"}]}],
                    }
                ).encode("utf-8"),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "resp-ns-fail",
                        "model": "gpt-5",
                        "status": "failed",
                        "error": {"code": "server_error", "message": "boom"},
                        "output": [],
                    }
                ).encode("utf-8"),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "resp-ns-ok",
                        "model": "gpt-5",
                        "status": "completed",
                        "usage": {"input_tokens": 10, "output_tokens": 5},
                        "output": [
                            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先看库存"}]},
                            {"type": "message", "content": [{"type": "output_text", "text": "做番茄炒蛋"}]},
                        ],
                    }
                ).encode("utf-8"),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "resp-ns-abort",
                        "model": "gpt-5",
                        "status": "completed",
                        "output": [
                            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "思考中"}]},
                            {"type": "message", "content": [{"type": "output_text", "text": "结果"}]},
                        ],
                    }
                ).encode("utf-8"),
            ),
        ]
    )
    resp_single = OpenAIResponsesSingleTurnProvider(
        binding=_binding(model="gpt-5", options={"runtime_protocol": "responses"}),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
        usage_recorder=lambda record, **_kw: recorded.append(record) or "evt-1",
    )

    with pytest.raises(RuntimeError, match="max_output_tokens"):
        resp_single.complete_turn(
            SingleTurnRequest(
                messages=[{"role": "user", "content": "hi"}],
                stream=False,
                usage_attribution=attribution,
                trace_recorder=_FakeRecorder(),
            )
        )
    assert len(recorded) == 1
    assert recorded[0].provider_outcome == ModelUsageProviderOutcome.FAILED_BILLED

    with pytest.raises(RuntimeError, match="server_error"):
        resp_single.complete_turn(
            SingleTurnRequest(
                messages=[{"role": "user", "content": "hi"}],
                stream=False,
                trace_recorder=_FakeRecorder(),
            )
        )

    events = list(
        resp_single.stream_turn(
            SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], stream=False)
        )
    )
    assert [e.kind for e in events] == ["reasoning_delta", "text_delta", "turn_completed"]

    exchange_events.clear()
    aborted_stream = resp_single.stream_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            stream=False,
            trace_recorder=_FakeRecorder(),
        )
    )
    first = next(aborted_stream)
    assert first.kind == "reasoning_delta"
    aborted_stream.close()
    assert exchange_events[-1][0] == "fail"
    assert exchange_events[-1][1]["error_code"] == "stream_aborted"


def test_round2_reasoning_overrides_output_cap_clamp_and_guarded_single_turn() -> None:
    # 1. Output cap clamps request override to family ceiling
    chat_transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8"),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8"),
            ),
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8"),
            ),
        ]
    )
    qwen_chat = OpenAIChatSingleTurnProvider(
        binding=_binding(
            model="qwen3-max",
            options={"max_output_tokens": 512, "enable_thinking": True},
        ),
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    # Explicit enable_thinking=False restores temperature; max_output_tokens clamped to 512
    qwen_chat.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            stream=False,
            temperature=0.3,
            enable_thinking=False,
            max_output_tokens=4096,
        )
    )
    qwen_payload = chat_transport.calls[0]["json"]
    assert qwen_payload["max_tokens"] == 512
    assert qwen_payload["enable_thinking"] is False
    assert qwen_payload["temperature"] == 0.3

    # Chat forwards reasoning_effort when requested
    qwen_chat.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            stream=False,
            temperature=0.3,
            reasoning_effort="medium",
            max_output_tokens=200,
        )
    )
    effort_payload = chat_transport.calls[1]["json"]
    assert effort_payload["max_tokens"] == 200
    assert effort_payload["reasoning_effort"] == "medium"
    assert "temperature" not in effort_payload

    # GuardedChatProvider guards both facade.complete_turn and facade.single_turn.complete_turn
    guard_hits = 0

    def _guard() -> None:
        nonlocal guard_hits
        guard_hits += 1

    facade = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o", options={"max_output_tokens": 512}),
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    guarded = GuardedChatProvider(facade, _guard)
    guarded.single_turn.complete_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], stream=False)
    )
    assert guard_hits == 2  # outer GuardedChatProvider.complete_turn + inner check_dispatch_guard

    # Responses: explicit reasoning_effort="none" overrides binding reasoning_effort="high"
    resp_transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "resp-none",
                        "model": "gpt-4o",
                        "status": "completed",
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
                    }
                ).encode("utf-8"),
            )
        ]
    )
    resp_provider = OpenAIResponsesSingleTurnProvider(
        binding=_binding(
            model="gpt-4o",
            options={"runtime_protocol": "responses", "reasoning_effort": "high"},
        ),
        transport=resp_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    resp_provider.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            stream=False,
            reasoning_effort="none",
        )
    )
    resp_payload = resp_transport.calls[0]["json"]
    assert "reasoning" not in resp_payload
    assert "include" not in resp_payload


def test_round2_strict_tool_schema_guard_and_qualified_openai_constructor_inventory(
    tmp_path: Path,
) -> None:
    from app.ai.runtime.tooling import is_strict_tool_schema_compatible
    from app.ai.tools.registry import build_workspace_tool_registry
    from app.services.family_model_settings.transport import provider_network_constructor_inventory

    assert is_strict_tool_schema_compatible(
        {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        }
    )
    # Rejects OpenAI strict-unsupported keywords & incomplete schemas
    assert not is_strict_tool_schema_compatible(
        {
            "type": "object",
            "properties": {"id": {"type": "string", "minLength": 1}},
            "required": ["id"],
            "additionalProperties": False,
        }
    )
    assert not is_strict_tool_schema_compatible(
        {
            "type": "object",
            "properties": {"tags": {"type": "array"}},
            "required": ["tags"],
            "additionalProperties": False,
        }
    )
    assert not is_strict_tool_schema_compatible(
        {
            "type": "object",
            "additionalProperties": False,
        }
    )
    assert not is_strict_tool_schema_compatible(
        {
            "type": "object",
            "properties": {"choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
            "required": ["choice"],
            "additionalProperties": False,
        }
    )

    # Real catalog tools using minLength (such as *.read_by_id) must not be falsely flagged strict-compatible
    registry = build_workspace_tool_registry()
    for tool_name in ("recipe.read_by_id", "ingredient.read_by_id", "food.read_by_id"):
        tool = registry.get(tool_name)
        assert tool is not None
        assert not is_strict_tool_schema_compatible(tool.input_schema)

    # provider_network_constructor_inventory catches qualified openai.OpenAI / openai.AsyncOpenAI
    bad_file = tmp_path / "bad_runtime.py"
    bad_file.write_text(
        "import openai\nclient = openai.OpenAI(api_key='x')\nasync_c = openai.AsyncOpenAI(api_key='y')\n",
        encoding="utf-8",
    )
    hits = provider_network_constructor_inventory(tmp_path)
    assert hits == ["bad_runtime.py:openai.AsyncOpenAI", "bad_runtime.py:openai.OpenAI"]


def test_chat_and_responses_facades_forbid_legacy_generate_with_tools() -> None:
    chat = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=_ScriptedTransport([]),  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    responses = OpenAIResponsesChatProvider(
        binding=_binding(model="gpt-5-mini", options={"runtime_protocol": "responses"}),
        transport=_ScriptedTransport([]),  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
    )
    with pytest.raises(NotImplementedError):
        chat.generate_with_tools(
            system="sys",
            user="hi",
            tools=lambda: [],
            tool_handler=lambda _n, _a: {},
        )
    with pytest.raises(NotImplementedError):
        responses.generate_with_tools(
            system="sys",
            user="hi",
            tools=lambda: [],
            tool_handler=lambda _n, _a: {},
        )


def test_recipe_draft_runner_drives_real_single_turn_provider_multi_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from sqlalchemy import select
    from app.core.enums import IngredientExpiryMode, IngredientQuantityTrackingMode
    from app.models.domain import AIRunLLMExchange, Ingredient

    monkeypatch.setattr(
        "app.ai.observability.llm_exchange.get_settings",
        lambda: SimpleNamespace(
            ai_trace_enabled=True,
            ai_trace_capture_llm_exchanges=True,
            ai_trace_capture_stream_chunks=False,
            ai_trace_capture_image_bytes=False,
            ai_trace_capture_message_content=True,
            ai_trace_payload_mode="redacted",
            ai_trace_max_request_bytes=1024 * 1024,
            ai_trace_max_response_bytes=1024 * 1024,
            ai_otel_enabled=False,
        ),
    )

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)

    create_args = json.dumps(
        {
            "draft": {
                "draftType": "recipe",
                "schemaVersion": "recipe_operation.v1",
                "action": "create",
                "payload": {
                    "title": "番茄炒蛋",
                    "servings": 2,
                    "prep_minutes": 15,
                    "difficulty": "easy",
                    "ingredient_items": [
                        {
                            "ingredient_id": "ingredient-tomato",
                            "ingredient_name": "番茄",
                            "quantity": 2,
                            "unit": "个",
                            "note": "切块",
                        }
                    ],
                    "steps": [
                        {
                            "title": "备菜",
                            "text": "番茄洗净切块，保持大小均匀。切好后放在手边，方便后续连续操作。",
                            "icon": "tomato",
                            "summary": "处理番茄",
                            "estimated_minutes": 5,
                            "tip": "番茄切均匀。",
                            "key_points": ["切块"],
                        },
                        {
                            "title": "炒制",
                            "text": "锅中少油，中火下番茄翻炒 3 分钟。看到番茄出汁变软后继续小火收 2 分钟。",
                            "icon": "pan",
                            "summary": "炒出汁水",
                            "estimated_minutes": 7,
                            "tip": "保持中火。",
                            "key_points": ["炒出汁"],
                        },
                        {
                            "title": "装盘",
                            "text": "确认番茄软烂、汤汁略浓后调味。关火装盘，趁热食用口感更好。",
                            "icon": "plate",
                            "summary": "调味装盘",
                            "estimated_minutes": 3,
                            "tip": "出锅前尝味。",
                            "key_points": ["尝味"],
                        },
                    ],
                    "tips": "缺失食材不要强行写入配料行。",
                    "scene_tags": ["家常菜"],
                },
            }
        },
        ensure_ascii=False,
    )
    transport = _ScriptedTransport(
        [
            ProviderResponse(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=_sse_payload(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_search_1",
                                                "function": {
                                                    "name": "ingredient_search",
                                                    "arguments": '{"query":"番茄"}',
                                                },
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
                content=_sse_payload(
                    [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_draft_2",
                                                "function": {
                                                    "name": "recipe_create_draft",
                                                    "arguments": create_args,
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ]
                ),
            ),
        ]
    )
    provider = OpenAICompatibleChatProvider(
        binding=_binding(model="gpt-4o"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential_resolver(),
        usage_session_factory=SessionLocal,
    )
    try:
        with SessionLocal() as db:
            family = Family(id="fam-recipe-draft", name="菜谱测试家")
            user = User(id="user-recipe-draft", username="draft_user", display_name="小厨")
            tomato = Ingredient(
                id="ingredient-tomato",
                family_id=family.id,
                name="番茄",
                category="蔬菜",
                default_unit="个",
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=user.id,
                updated_by=user.id,
            )
            db.add_all([family, user, tomato])
            db.commit()

            service = AIApplicationService(db, provider_factory=FixedChatProviderFactory(provider))
            outcome = service.generate_recipe_draft(
                family_id=family.id,
                user_id=user.id,
                prompt="帮我做一份番茄炒蛋菜谱",
                subject={},
                generate_image=False,
            )
            db.commit()

            assert outcome["status"] == "completed"
            assert outcome["draft"] is not None
            assert outcome["draft"]["title"] == "番茄炒蛋"
            assert len(transport.calls) == 2
            exchanges = list(
                db.scalars(
                    select(AIRunLLMExchange).where(AIRunLLMExchange.run_id == outcome["agent_run_id"])
                )
            )
            assert len(exchanges) == 2
    finally:
        engine.dispose()
