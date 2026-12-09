from __future__ import annotations

import json

import pytest

from app.ai.runtime.family_transport import (
    FamilyProviderResponseInvalidError,
    _sse_events,
)
from app.ai.runtime.single_turn_chat import OpenAIChatSingleTurnProvider
from app.services.family_model_settings.errors import FamilyModelProviderTransportError
from app.services.family_model_settings.streaming import ProviderStreamResponse


def response(chunks, *, content_type="text/event-stream", extra_headers=None):
    headers = {"Content-Type": content_type} if content_type is not None else {}
    if extra_headers:
        headers.update(extra_headers)
    return ProviderStreamResponse(200, headers, iter(chunks), 4096, lambda: None)


@pytest.mark.parametrize("size", [1, 2, 7, 4096])
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_incremental_utf8_multiline_sse_and_tail_usage(size, newline):
    wire = newline.join([
        '\ufeff: heartbeat', 'event: message', 'data: {"choices":',
        'data: [{"delta":{"content":"晚餐🍜"}}]}', '',
        'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}', '',
        'data: [DONE]', '', '',
    ]).encode()
    chunks = [wire[index:index + size] for index in range(0, len(wire), size)]
    assert list(_sse_events(response(chunks))) == [
        {"choices": [{"delta": {"content": "晚餐🍜"}}]},
        {"choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 2}},
    ]


@pytest.mark.parametrize("terminal", [
    b'data: [DONE]\n\n',
    b'data: {"type":"response.completed","response":{"usage":{"input_tokens":1}}}\n\n',
])
def test_terminal_event_does_not_wait_for_http_eof(terminal):
    def chunks():
        yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
        yield terminal
        raise AssertionError("terminal event must close an otherwise idle connection")

    events = _sse_events(response(chunks()))
    assert next(events)["choices"][0]["delta"]["content"] == "first"
    assert len(list(events)) == (0 if b"[DONE]" in terminal else 1)


@pytest.mark.parametrize("wire", [
    b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
    b'data: {"unfinished":true}',
    b'data: [DONE]\n',
    b'data: {bad json}\n\n',
    b'data: []\n\n',
    b'data: {"content":"\xe6\x99',
    b'data: {"error":{"message":"sensitive provider payload"}}\n\ndata: [DONE]\n\n',
])
def test_malformed_or_truncated_stream_is_not_silently_successful(wire):
    with pytest.raises(FamilyModelProviderTransportError) as caught:
        list(_sse_events(response([wire])))
    assert "sensitive provider payload" not in str(caught.value)


def test_non_sse_json_compatibility_remains_bounded():
    wire = json.dumps({"choices": [{"message": {"content": "hello"}}]}).encode()
    assert list(_sse_events(response([wire[:4], wire[4:]], content_type="application/json"))) == [
        {"choices": [{"message": {"content": "hello"}}]},
    ]


def test_stream_cannot_reset_size_accounting_with_a_second_iterator():
    stream = response([b"first", b"second"])
    original = stream.iter_bytes()
    assert next(original) == b"first"
    with pytest.raises(FamilyModelProviderTransportError, match="already_consumed"):
        next(stream.iter_bytes())
    original.close()


@pytest.mark.parametrize("content_type", ["application/octet-stream", "text/plain", "application/json", None])
@pytest.mark.parametrize("size", [1, 2, 4096])
def test_sse_body_is_sniffed_even_without_event_stream_content_type(content_type, size):
    wire = (
        '\ufeffdata: {"choices":[{"delta":{"content":"你好"}}]}\n\n'
        'data: [DONE]\n\n'
    ).encode()
    chunks = [wire[index:index + size] for index in range(0, len(wire), size)]
    assert list(_sse_events(response(chunks, content_type=content_type))) == [
        {"choices": [{"delta": {"content": "你好"}}]},
    ]


def test_sse_tolerates_whitespace_separator_heartbeats_and_missing_blank_line_between_json_frames():
    wire = (
        b'event: ping\ndata: ping\n\n'
        b'event: heartbeat\ndata: keep-alive\n \n'
        b'data: {"choices":[{"delta":{"content":"A"}}]}\n'
        b'data: {"choices":[{"delta":{"content":"B"}}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":2}}\n'
        b'data: [DONE]\n\n'
    )
    assert list(_sse_events(response([wire]))) == [
        {"choices": [{"delta": {"content": "A"}}]},
        {"choices": [{"delta": {"content": "B"}}]},
        {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    ]


def test_missing_blank_line_recovery_still_fails_closed_when_any_line_is_malformed():
    wire = (
        b'data: {"choices":[{"delta":{"content":"A"}}]}\n'
        b'data: {corrupted-secret-payload}\n\n'
    )
    with pytest.raises(FamilyProviderResponseInvalidError) as caught:
        list(_sse_events(response([wire])))
    assert caught.value.code == "family_model_provider_response_invalid"
    assert caught.value.reason == "sse_invalid_json"
    assert "corrupted-secret-payload" not in str(caught.value)


def test_content_length_with_surrounding_whitespace_is_accepted():
    wire = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
    stream = response([wire], extra_headers={"Content-Length": f" {len(wire)} "})
    assert list(_sse_events(stream)) == [{"choices": [{"delta": {"content": "ok"}}]}]


def test_non_sse_json_error_payload_is_rejected_without_leaking_body():
    wire = b'{"error":{"message":"top-secret-error-body"}}'
    with pytest.raises(FamilyModelProviderTransportError) as caught:
        list(_sse_events(response([wire], content_type="application/json")))
    assert caught.value.code == "family_model_provider_stream_rejected"
    assert "top-secret-error-body" not in str(caught.value)


@pytest.mark.parametrize(
    ("wire", "content_type", "expected_reason", "expected_media"),
    [
        (b"", "application/json", "non_sse_empty_body", "application/json"),
        (b"", None, "non_sse_empty_body", "missing"),
        (b"<html>sensitive-html</html>", "text/html; secret=leak-me", "non_sse_invalid_json", "text/html"),
        (b"[]", "application/json", "non_sse_non_object", "application/json"),
        (b"data: {bad-secret}\n\n", "text/event-stream; charset=utf-8", "sse_invalid_json", "text/event-stream"),
        (b"data: []\n\n", "text/event-stream", "sse_non_object", "text/event-stream"),
        (b'data: {"content":"\xe6\x99', "text/event-stream", "sse_utf8_invalid", "text/event-stream"),
    ],
)
def test_invalid_response_reports_safe_structured_diagnostics_without_payload_leaks(
    wire, content_type, expected_reason, expected_media
):
    with pytest.raises(FamilyProviderResponseInvalidError) as caught:
        list(_sse_events(response([wire], content_type=content_type)))
    err = caught.value
    assert err.code == "family_model_provider_response_invalid"
    assert err.reason == expected_reason
    assert err.status_code == 200
    assert err.content_type == expected_media
    text = str(err)
    assert f"reason={expected_reason}" in text
    assert "http_status=200" in text
    assert f"content_type={expected_media}" in text
    assert "sensitive-html" not in text
    assert "leak-me" not in text
    assert "bad-secret" not in text


def test_consume_chat_stream_accepts_non_sse_message_fallback():
    provider = OpenAIChatSingleTurnProvider(model_name="deepseek-v4.1-flash")
    events = _sse_events(
        response(
            [json.dumps({"choices": [{"message": {"content": "非流式兼容回复"}}]}).encode()],
            content_type="application/json",
        )
    )
    gen = provider._consume_chat_stream(events, name_map={})
    emitted = []
    while True:
        try:
            emitted.append(next(gen))
        except StopIteration as stop:
            result = stop.value
            break
    assert [item.text for item in emitted if item.kind == "text_delta"] == ["非流式兼容回复"]
    assert result.text == "非流式兼容回复"


@pytest.mark.parametrize("size", [1, 7, 4096])
def test_double_wrapped_sse_data_prefix_from_gateway_relays(size):
    wire = (
        b'data:: keep-alive\n\n'
        b'data:data: {"id":"chatcmpl-1","choices":[{"index":0,"delta":{"role":"assistant","content":""}}]}\n'
        b'data:\n\n'
        b'data:\n'
        b'data:\n\n'
        b'data: data: {"id":"chatcmpl-1","choices":[{"index":0,"delta":{"reasoning":"think"}}]}\n'
        b'data:\n\n'
        b'data:event: message\n'
        b'data:data: {"id":"chatcmpl-1","choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}]}\n'
        b'data:\n\n'
        b'data:data: {"id":"chatcmpl-1","choices":[],"usage":{"prompt_tokens":10,"completion_tokens":3}}\n'
        b'data:\n\n'
        b'data:data: [DONE]\n'
        b'data:\n\n'
        b'data:\n'
        b'data:\n\n'
    )
    chunks = [wire[index:index + size] for index in range(0, len(wire), size)]
    assert list(_sse_events(response(chunks))) == [
        {"id": "chatcmpl-1", "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
        {"id": "chatcmpl-1", "choices": [{"index": 0, "delta": {"reasoning": "think"}}]},
        {"id": "chatcmpl-1", "choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": "stop"}]},
        {"id": "chatcmpl-1", "choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3}},
    ]


@pytest.mark.parametrize(
    ("wire", "expected_code"),
    [
        (b'data:data: {bad-secret-body}\n\n', "family_model_provider_response_invalid"),
        (b'data:data: []\n\n', "family_model_provider_response_invalid"),
        (b'data:data: {"error":{"message":"top-secret-error"}}\n\n', "family_model_provider_stream_rejected"),
        (b'data:data: {"choices":[{"delta":{"content":"partial"}}]}\n\n', "family_model_provider_stream_incomplete"),
        (b'data:data: [DONE]\n', "family_model_provider_stream_incomplete"),
        (b'data:data: {"a":1}\ndata:not-sse-garbage\n\n', "family_model_provider_response_invalid"),
    ],
)
def test_double_wrapped_sse_malformed_or_error_frames_still_fail_closed(wire, expected_code):
    with pytest.raises(FamilyModelProviderTransportError) as caught:
        list(_sse_events(response([wire])))
    assert caught.value.code == expected_code
    assert "bad-secret-body" not in str(caught.value)
    assert "top-secret-error" not in str(caught.value)
    assert "not-sse-garbage" not in str(caught.value)
