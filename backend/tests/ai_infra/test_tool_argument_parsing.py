from __future__ import annotations

import json

import pytest

from app.ai.runtime.single_turn import (
    OpenAIChatSingleTurnProvider,
    OpenAIResponsesSingleTurnProvider,
)
from app.ai.runtime.tooling import parse_tool_arguments


def test_plain_object_and_empty_arguments() -> None:
    assert parse_tool_arguments('{"a": 1}').args == {"a": 1}
    assert parse_tool_arguments("").args == {}
    assert parse_tool_arguments("   ").error is None
    assert parse_tool_arguments(None).args == {}
    assert parse_tool_arguments("null").args == {}
    assert parse_tool_arguments("null").error is None
    assert parse_tool_arguments('"null"').args == {}
    assert parse_tool_arguments('"null"').error is None
    assert parse_tool_arguments({"a": 1}).args == {"a": 1}


def test_deeply_nested_json_returns_error_instead_of_recursion_error() -> None:
    deep = '{"secretKey":' + "[" * 10000
    parsed = parse_tool_arguments(deep)

    assert parsed.args == {}
    assert parsed.error is not None
    assert "secretKey" not in parsed.error

    double_deep = json.dumps(deep)
    parsed_double = parse_tool_arguments(double_deep)
    assert parsed_double.args == {}
    assert parsed_double.error is not None


def test_code_fence_is_stripped() -> None:
    parsed = parse_tool_arguments('```json\n{"limit": 5}\n```')

    assert parsed.args == {"limit": 5}
    assert parsed.repairs == ("code_fence_stripped",)
    assert parsed.error is None


def test_double_encoded_arguments_are_decoded_once() -> None:
    parsed = parse_tool_arguments(json.dumps(json.dumps({"query": "番茄"})))

    assert parsed.args == {"query": "番茄"}
    assert parsed.repairs == ("double_encoded_decoded",)


@pytest.mark.parametrize(
    "raw",
    [
        '{"recommendations": [{"foodId": "f"}], {"mealType": "dinner"}',  # appended object (prod round 4)
        '{"recommendations": [',  # truncated stream
        "not json at all",
    ],
)
def test_invalid_json_reports_position_without_echoing_raw_text(raw: str) -> None:
    parsed = parse_tool_arguments(raw)

    assert parsed.args == {}
    assert parsed.error is not None
    assert "char" in parsed.error
    assert "dinner" not in parsed.error and "foodId" not in parsed.error


@pytest.mark.parametrize("raw", ["[1, 2]", "42", '"just text"'])
def test_non_object_arguments_are_reported(raw: str) -> None:
    parsed = parse_tool_arguments(raw)

    assert parsed.args == {}
    assert parsed.error is not None


def test_chat_stream_chunks_carry_args_error_and_repairs() -> None:
    provider = OpenAIChatSingleTurnProvider.__new__(OpenAIChatSingleTurnProvider)
    calls = provider._build_tool_calls_from_chunks(
        {
            "0": {"id": "call_1", "name": "food_search", "args": '{"query": "番茄"'},
            "1": {"id": "call_2", "name": "food_search", "args": '```json\n{"query": "鸡蛋"}\n```'},
        },
        {"food_search": "food.search"},
    )

    assert calls[0].args == {} and calls[0].args_error
    assert calls[0].name == "food.search"
    assert calls[1].args == {"query": "鸡蛋"} and calls[1].args_error is None
    assert calls[1].args_repairs == ("code_fence_stripped",)


def test_responses_function_call_items_carry_args_error() -> None:
    provider = OpenAIResponsesSingleTurnProvider.__new__(OpenAIResponsesSingleTurnProvider)
    broken = provider._responses_function_call_from_item(
        {"type": "function_call", "call_id": "c1", "name": "food_search", "arguments": "{oops"}
    )
    ok = provider._responses_function_call_from_item(
        {"type": "function_call", "call_id": "c2", "name": "food_search", "arguments": '{"query": "x"}'}
    )

    assert broken is not None and broken["args"] == {} and broken["argsError"]
    assert ok is not None and ok["args"] == {"query": "x"} and "argsError" not in ok
