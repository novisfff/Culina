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
    filter_reasoning_items_for_protocol,
    infer_model_capabilities,
)
from app.ai.runtime.types import BaseChatProvider, ChatProviderResult
from app.ai.tools.base import ToolDefinition
from app.ai.workflows.runner import WorkspaceGraphRunner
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

    result = provider.generate_with_tools(
        system="sys",
        user="查一下库存",
        tools=lambda: [_sample_tool()],
        tool_handler=lambda _name, _args: {"items": []},
    )
    assert result.status == "completed"
    assert result.text == "完成"
    assert len(transport.calls) == 2
    assert "temperature" not in transport.calls[0]["json"]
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

            runner = WorkspaceGraphRunner(AIApplicationService(db, provider_factory=factory))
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
