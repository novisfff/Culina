from __future__ import annotations

import pytest

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.runtime.tooling import tool_error_message
from app.ai.tools.catalog.meal_plan import TODAY_RECOMMENDATION_INPUT
from app.ai.tools.validation import (
    MAX_VALIDATION_ISSUES,
    ToolInputValidationError,
    collect_validation_issues,
    describe_schema_shape,
    expected_shape_for_issues,
    validate_json_value,
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["query", "mealType"],
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 5},
        "mealType": {"type": "string", "enum": ["breakfast", "lunch", "dinner"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        "foodId": {"type": "string"},
        "items": {"type": "array", "maxItems": 2, "items": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}},
    },
}


def _issues(value):
    with pytest.raises(ToolInputValidationError) as exc_info:
        validate_json_value(value, SCHEMA, location="demo.tool input")
    return exc_info.value


def test_type_mismatch_reports_received_type_and_keeps_legacy_prefix() -> None:
    exc = _issues({"query": "ok", "mealType": "dinner", "items": "nope"})

    assert str(exc) == "demo.tool input.items must be array, got string"
    assert exc.issue_payloads() == [
        {"path": "items", "code": "type_mismatch", "expected": "array", "received": "string"}
    ]


def test_json_encoded_string_gets_explicit_hint() -> None:
    exc = _issues({"query": "ok", "mealType": "dinner", "items": '[{"id": "a"}]'})

    issue = exc.issue_payloads()[0]
    assert issue["code"] == "json_encoded_string"
    assert "do not wrap it in quotes" in issue["hint"]


def test_collects_multiple_issues_across_siblings_without_values() -> None:
    exc = _issues({"query": "toolongvalue", "limit": 99, "food_id": "secret-food", "items": [{"x": 1}, {}, {}]})

    codes = [issue.code for issue in exc.issues]
    assert codes[0] == "missing_required"
    assert "unknown_field" in codes
    assert len(exc.issues) == MAX_VALIDATION_ISSUES
    assert "secret-food" not in repr(exc.issue_payloads())
    unknown = next(issue for issue in exc.issues if issue.code == "unknown_field")
    assert "did you mean 'foodId'" in (unknown.hint or "")


def test_missing_required_lists_expected_types() -> None:
    exc = _issues({})

    assert exc.issues[0].code == "missing_required"
    assert exc.issues[0].expected == "query: string, mealType: string"
    assert str(exc).startswith("demo.tool input missing required fields: query, mealType")


def test_enum_case_hint_and_null_hint() -> None:
    exc = _issues({"query": "ok", "mealType": "Dinner", "foodId": None})

    by_code = {issue.code: issue for issue in exc.issues}
    assert by_code["enum_mismatch"].hint == "Use the exact value 'dinner'."
    assert by_code["type_mismatch"].hint == "Omit optional fields instead of sending null."


def test_list_type_rendering_is_backward_compatible() -> None:
    issues = collect_validation_issues(
        {"recommendations": [{"foodId": 1, "reason": "x"}]},
        TODAY_RECOMMENDATION_INPUT,
        location="t input",
    )

    assert issues[0].message == "t input.recommendations[0].foodId must be ['string', 'null'], got integer"
    assert issues[0].path == "recommendations[0].foodId"


def test_valid_payload_passes() -> None:
    validate_json_value({"query": "ok", "mealType": "lunch", "items": [{"id": "a"}]}, SCHEMA, location="x")


def test_issue_summary_is_value_free() -> None:
    exc = _issues({"query": "ok", "mealType": "dinner", "items": "secret"})

    assert exc.issue_summary() == "items[type_mismatch]"


def test_expected_shape_is_compact_for_touched_top_level_fields() -> None:
    issues = collect_validation_issues({"recommendations": "[]"}, TODAY_RECOMMENDATION_INPUT, location="t input")
    shapes = expected_shape_for_issues(TODAY_RECOMMENDATION_INPUT, issues)

    assert list(shapes) == ["recommendations"]
    assert shapes["recommendations"] == (
        "array(1-3) of {foodId?: string|null, recipeId?: string|null, reason?: string, evidence?: array(<=10)}"
    )


def test_expected_shape_falls_back_to_root_for_root_issues() -> None:
    issues = collect_validation_issues({}, TODAY_RECOMMENDATION_INPUT, location="t input")

    assert expected_shape_for_issues(TODAY_RECOMMENDATION_INPUT, issues) == {
        "(root)": describe_schema_shape(TODAY_RECOMMENDATION_INPUT, depth=1)
    }


def test_tool_error_message_includes_structured_details() -> None:
    issues = collect_validation_issues({"recommendations": "[]"}, TODAY_RECOMMENDATION_INPUT, location="t input")
    exc = ToolExecutionError(
        "t input.recommendations must be array, got string",
        code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        details={
            "issues": [issue.to_payload() for issue in issues],
            "expectedShape": expected_shape_for_issues(TODAY_RECOMMENDATION_INPUT, issues),
        },
    )
    output = tool_error_message("meal_plan.recommend_today", exc)

    assert output["code"] == "tool_input_validation_failed"
    assert output["issues"][0]["code"] == "json_encoded_string"
    assert "recommendations" in output["expectedShape"]
    assert output["recoverable"] is True


def test_tool_error_message_classifies_raw_validation_errors() -> None:
    with pytest.raises(ToolInputValidationError) as exc_info:
        validate_json_value({"query": 1, "mealType": "lunch"}, SCHEMA, location="script input")

    output = tool_error_message("skill.script", exc_info.value)

    assert output["code"] == "tool_input_validation_failed"
    assert output["issues"][0]["path"] == "query"


def test_tool_error_message_without_details_is_unchanged() -> None:
    output = tool_error_message("x.tool", ToolExecutionError("boom", code="tool_handler_failed"))

    assert output == {
        "status": "failed",
        "code": "tool_handler_failed",
        "tool": "x.tool",
        "error": "boom",
        "recoverable": True,
    }
