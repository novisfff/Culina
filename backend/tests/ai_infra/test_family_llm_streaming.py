from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.services.ai_contracts.errors import AIExecutionCancelled
from app.ai.runtime.dashscope_chat import DashScopeChatProvider
from app.ai.runtime.execution_guard import GuardedChatProvider
from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.ai.runtime.single_turn import SingleTurnRequest, canonical_messages_from_prompt
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.services.model_usage.types import UsageAttribution
from tests.family_model_settings.test_provider_streaming import FIRST, TAIL, deferred, gated_server, local_transport


ATTRIBUTION = UsageAttribution(
    family_id="family-stream",
    attribution_kind=ModelUsageAttributionKind.USER,
    actor_user_id="user-stream",
    operation_source=ModelUsageOperationSource.INTERACTIVE,
    logical_operation_id="run-stream",
)

RESP_FIRST = b'data: {"type":"response.output_text.delta","delta":"A"}\n\n'
RESP_TAIL = b'data: {"type":"response.completed","response":{"id":"request-stream","model":"model-stream","usage":{"prompt_tokens":4,"completion_tokens":2},"output":[]}}\n\n'


def provider_for(transport, protocol):
    facade = deferred(transport)
    if protocol == "dashscope":
        cls = DashScopeChatProvider
    elif protocol == "chat":
        cls = OpenAICompatibleChatProvider
    else:
        cls = OpenAIResponsesChatProvider
    return cls(
        binding=facade.binding,
        transport=transport,
        resolve_dispatch_credential=facade.resolve_credential,
    )


@pytest.mark.parametrize("protocol", ["chat", "responses", "dashscope"])
@pytest.mark.parametrize("proxy", [False, True])
@pytest.mark.parametrize("mode", ["tools", "text"])
def test_provider_delivers_real_network_delta_before_tail_and_records_final_usage(monkeypatch, protocol, proxy, mode):
    first, tail = (FIRST, TAIL) if protocol in {"chat", "dashscope"} else (RESP_FIRST, RESP_TAIL)
    recorded = []
    monkeypatch.setattr(
        "app.ai.runtime.openai_chat.record_simple_usage",
        lambda record, **_kw: recorded.append(record) or "evt-chat",
    )
    monkeypatch.setattr(
        "app.ai.runtime.openai_responses.record_simple_usage",
        lambda record, **_kw: recorded.append(record) or "evt-resp",
    )
    with gated_server(first=first, tail=tail) as (port, sent, release, finished, calls):
        transport, _ = local_transport(monkeypatch, port, proxy=proxy)
        provider = provider_for(transport, protocol)
        consumed = Event()
        chunks = []

        def message(delta):
            chunks.append(delta)
            consumed.set()

        def invoke():
            if mode == "tools":
                final_result = None
                for event in provider.stream_turn(
                    SingleTurnRequest(
                        messages=canonical_messages_from_prompt("test", "test", supports_vision=False),
                        tools=[],
                        stream=True,
                        usage_attribution=ATTRIBUTION,
                    )
                ):
                    if event.kind == "text_delta" and event.text:
                        message(event.text)
                    elif event.kind == "turn_completed":
                        final_result = event.result
                return final_result
            for delta in provider.stream_generate(
                system="test",
                user="test",
                usage_attribution=ATTRIBUTION,
            ):
                message(delta)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(invoke)
            try:
                assert consumed.wait(1), "provider buffered the delta until completion"
                assert chunks == ["A"]
                assert recorded == []
                assert not release.is_set()
                release.set()
                result = future.result(timeout=2)
            finally:
                release.set()
        if mode == "tools":
            assert result is not None and result.text == "A"
        assert len(recorded) == 1
        assert len(calls) == 1


@pytest.mark.parametrize("protocol", ["chat", "responses", "dashscope"])
@pytest.mark.parametrize("partial_text", [False, True])
def test_network_eof_never_replays_an_ambiguous_call(monkeypatch, protocol, partial_text):
    first = (FIRST if protocol in {"chat", "dashscope"} else RESP_FIRST) if partial_text else b": keepalive\n\n"
    recorded = []
    monkeypatch.setattr(
        "app.ai.runtime.openai_chat.record_simple_usage",
        lambda record, **_kw: recorded.append(record) or "evt-chat",
    )
    monkeypatch.setattr(
        "app.ai.runtime.openai_responses.record_simple_usage",
        lambda record, **_kw: recorded.append(record) or "evt-resp",
    )
    with gated_server(first=first, tail=b"") as (port, sent, release, finished, calls):
        transport, _ = local_transport(monkeypatch, port)
        provider = provider_for(transport, protocol)
        release.set()
        with pytest.raises(Exception):
            provider.complete_turn(
                SingleTurnRequest(
                    messages=canonical_messages_from_prompt("test", "test", supports_vision=False),
                    tools=[],
                    stream=True,
                    usage_attribution=ATTRIBUTION,
                )
            )
        assert len(calls) == 1
        assert recorded == []


@pytest.mark.parametrize("protocol", ["chat", "responses", "dashscope"])
@pytest.mark.parametrize("proxy", [False, True])
def test_guarded_run_cancels_idle_network_stream(monkeypatch, protocol, proxy):
    first, tail = (FIRST, TAIL) if protocol in {"chat", "dashscope"} else (RESP_FIRST, RESP_TAIL)
    consumed, cancelled = Event(), Event()
    guard_calls = []

    def check_cancel():
        if cancelled.is_set():
            raise AIExecutionCancelled("cancelled")

    with gated_server(first=first, tail=tail) as (port, sent, release, finished, calls):
        transport, _ = local_transport(monkeypatch, port, proxy=proxy, request_timeout_seconds=4)
        provider = provider_for(transport, protocol)
        guarded = GuardedChatProvider(
            provider,
            lambda: guard_calls.append("dispatch-check"),
            cancel_check=check_cancel,
        )
        def consume_guarded():
            for event in guarded.stream_turn(
                SingleTurnRequest(
                    messages=canonical_messages_from_prompt("test", "test", supports_vision=False),
                    tools=[],
                    stream=True,
                    usage_attribution=ATTRIBUTION,
                )
            ):
                if event.kind == "text_delta" and event.text:
                    consumed.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(consume_guarded)
            try:
                assert consumed.wait(2)
                checks_before_cancel = len(guard_calls)
                cancelled.set()
                with pytest.raises(AIExecutionCancelled):
                    future.result(timeout=1)
                assert finished.wait(1)
                assert not release.is_set()
                assert len(guard_calls) == checks_before_cancel
            finally:
                release.set()
        assert len(calls) == 1


@pytest.mark.parametrize("protocol", ["chat", "responses", "dashscope"])
def test_partial_text_stream_raises_instead_of_ending_successfully(monkeypatch, protocol):
    with gated_server(first=FIRST if protocol in {"chat", "dashscope"} else RESP_FIRST, tail=b"") as (
        port,
        sent,
        release,
        finished,
        calls,
    ):
        transport, _ = local_transport(monkeypatch, port)
        provider = provider_for(transport, protocol)
        release.set()
        stream = provider.stream_generate(
            system="test",
            user="test",
            usage_attribution=ATTRIBUTION,
        )
        assert next(stream) == "A"
        with pytest.raises(Exception, match="family_model_provider_stream_incomplete"):
            next(stream)
        assert len(calls) == 1
