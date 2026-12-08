from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import pytest

from app.ai.tools.argument_repair import (
    repair_mode_for_side_effect,
    repair_tool_arguments,
)
from app.ai.tools.base import ToolDefinition
from app.ai.tools.catalog.meal_plan import TODAY_RECOMMENDATION_INPUT
from app.ai.tools.validation import validate_json_value
from app.ai.workflows.orchestrator.tools import OrchestratorToolGateway

READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["query"],
    "properties": {
        "query": {"type": "string", "minLength": 1},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        "ratio": {"type": "number"},
        "exact": {"type": "boolean"},
        "ids": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "mealType": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]},
        "recipeId": {"type": "string", "minLength": 1},
        "foodId": {"type": "string"},
        "filters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
        },
    },
}


# --- Real production failure (qwen3.8-flash, meal_plan.recommend_today) ---------

REAL_STRINGIFIED_RECOMMENDATIONS = {
    "mealType": "dinner",
    "targetDate": "2026-12-05",
    "recommendations": (
        '[{"foodId":"food-b167e8d5306b","recipeId":"recipe-a452d6ce4fa5",'
        '"reason":"库存匹配度最高，面饼、火腿、酱料、油都有","evidence":[{"type":"ingredient",'
        '"label":"烤冷面面饼 8张","status":"available"}]},'
        '{"foodId":"food-c3aab2d6a883","reason":"不想开火时的外卖备选"},'
        '{"foodId":"food-53cac2231af0","reason":"速食备选，当前成品库存为0，需先采购"}]'
    ),
}

# Round 4 of the production failure: an extra object was appended inside the string.
REAL_MALFORMED_RECOMMENDATIONS = {
    "recommendations": (
        '[{"foodId": "food-b167e8d5306b", "reason": "库存匹配度最高"}], '
        '{"targetDate": "2026-12-05", "mealType": "dinner"}'
    ),
}


def test_replays_production_stringified_array_and_validates() -> None:
    result = repair_tool_arguments(REAL_STRINGIFIED_RECOMMENDATIONS, TODAY_RECOMMENDATION_INPUT, mode="conservative")

    assert [(r.path, r.kind) for r in result.repairs] == [("recommendations", "json_decoded")]
    assert isinstance(result.args["recommendations"], list)
    assert result.args["recommendations"][0]["evidence"][0]["label"] == "烤冷面面饼 8张"
    validate_json_value(result.args, TODAY_RECOMMENDATION_INPUT, location="meal_plan.recommend_today input")


def test_malformed_production_string_is_not_repaired() -> None:
    result = repair_tool_arguments(REAL_MALFORMED_RECOMMENDATIONS, TODAY_RECOMMENDATION_INPUT, mode="conservative")

    assert result.repairs == []
    assert result.args == REAL_MALFORMED_RECOMMENDATIONS


# --- Lossless repairs (all tools) ----------------------------------------------


@pytest.mark.parametrize("mode", ["lossless", "conservative"])
def test_lossless_repairs_apply_in_both_modes(mode: str) -> None:
    args = {
        "query": "番茄",
        "limit": "20",
        "ratio": "0.5",
        "exact": "true",
        "ids": '["food-1", "food-2"]',
        "filters": '{"tags": ["快手"]}',
    }
    result = repair_tool_arguments(args, READ_SCHEMA, mode=mode)  # type: ignore[arg-type]

    assert result.args == {
        "query": "番茄",
        "limit": 20,
        "ratio": 0.5,
        "exact": True,
        "ids": ["food-1", "food-2"],
        "filters": {"tags": ["快手"]},
    }
    kinds = {(r.path, r.kind) for r in result.repairs}
    assert ("limit", "number_coerced") in kinds
    assert ("ratio", "number_coerced") in kinds
    assert ("exact", "boolean_coerced") in kinds
    assert ("ids", "json_decoded") in kinds
    assert ("filters", "json_decoded") in kinds
    validate_json_value(result.args, READ_SCHEMA, location="t input")


def test_double_encoded_nested_string_is_decoded() -> None:
    import json

    inner = json.dumps(["food-1"])
    result = repair_tool_arguments({"query": "x", "ids": json.dumps(inner)}, READ_SCHEMA, mode="lossless")

    assert result.args["ids"] == ["food-1"]


@pytest.mark.parametrize(
    "value",
    ["007", "1.5", "1e3", " twenty ", "yes", "on", "", "12345678901234567890"],
)
def test_ambiguous_scalar_strings_are_left_for_validation(value: str) -> None:
    schema = {"type": "object", "properties": {"limit": {"type": "integer"}, "exact": {"type": "boolean"}}}
    result = repair_tool_arguments({"limit": value, "exact": value}, schema, mode="conservative")

    assert result.args == {"limit": value, "exact": value}


def test_number_coercion_preserves_exact_integers_and_rejects_non_finite() -> None:
    schema = {"type": "object", "properties": {"n": {"type": "number"}}}

    exact = repair_tool_arguments({"n": "123456789012345678"}, schema, mode="lossless")
    assert exact.args["n"] == 123456789012345678
    assert isinstance(exact.args["n"], int)

    oversized = repair_tool_arguments({"n": "12345678901234567891"}, schema, mode="lossless")
    assert oversized.args["n"] == "12345678901234567891"
    assert oversized.repairs == []

    overflow = repair_tool_arguments({"n": "1e400"}, schema, mode="lossless")
    assert overflow.args["n"] == "1e400"
    assert overflow.repairs == []


def test_triple_encoded_or_quoted_string_is_not_wrapped_into_array() -> None:
    import json

    triple = json.dumps(json.dumps(json.dumps(["food-1"])))
    result = repair_tool_arguments({"query": "x", "ids": triple}, READ_SCHEMA, mode="conservative")

    assert result.args["ids"] == triple
    assert result.repairs == []


def test_deeply_nested_field_string_does_not_raise_recursion_error() -> None:
    deep = "[" * 10000
    repaired = repair_tool_arguments({"query": "x", "ids": deep}, READ_SCHEMA, mode="conservative")
    assert repaired.args["ids"] == deep

    with pytest.raises(ValueError, match="ids must be array, got string"):
        validate_json_value(repaired.args, READ_SCHEMA, location="t input")


def test_decoded_value_must_match_schema_type() -> None:
    # A JSON object string where an array is expected stays untouched.
    result = repair_tool_arguments({"query": "x", "ids": '{"a": 1}'}, READ_SCHEMA, mode="conservative")

    assert result.args["ids"] == '{"a": 1}'
    assert not any(r.kind == "json_decoded" for r in result.repairs)


def test_strings_are_never_decoded_when_schema_accepts_strings() -> None:
    schema = {"type": "object", "properties": {"note": {"type": ["string", "array"]}}}
    result = repair_tool_arguments({"note": '["a"]'}, schema, mode="conservative")

    assert result.args == {"note": '["a"]'}
    assert result.repairs == []


def test_input_is_never_mutated_and_repair_is_idempotent() -> None:
    args = copy.deepcopy(REAL_STRINGIFIED_RECOMMENDATIONS)
    snapshot = copy.deepcopy(args)

    first = repair_tool_arguments(args, TODAY_RECOMMENDATION_INPUT, mode="conservative")
    second = repair_tool_arguments(first.args, TODAY_RECOMMENDATION_INPUT, mode="conservative")

    assert args == snapshot
    assert second.args == first.args
    assert second.repairs == []


# --- Conservative normalizations (read/control only) -------------------------


def test_conservative_normalizations() -> None:
    args = {
        "query": "番茄",
        "recipeId": None,
        "ids": "food-1",
        "mealType": "Dinner",
        "food_id": "food-9",
    }
    result = repair_tool_arguments(args, READ_SCHEMA, mode="conservative")

    assert result.args == {"query": "番茄", "ids": ["food-1"], "mealType": "dinner", "foodId": "food-9"}
    kinds = {(r.path, r.kind) for r in result.repairs}
    assert ("recipeId", "null_dropped") in kinds
    assert ("ids", "wrapped_in_array") in kinds
    assert ("mealType", "enum_case_normalized") in kinds
    assert ("foodId", "key_renamed") in kinds
    validate_json_value(result.args, READ_SCHEMA, location="t input")


def test_lossless_mode_skips_conservative_normalizations() -> None:
    args = {"query": "番茄", "recipeId": None, "ids": "food-1", "mealType": "Dinner", "food_id": "food-9"}
    result = repair_tool_arguments(args, READ_SCHEMA, mode="lossless")

    # Lossless drops optional non-nullable null and applies unambiguous key rename,
    # while skipping conservative-only single->array wrap and enum case folding.
    assert result.args == {"query": "番茄", "ids": "food-1", "mealType": "Dinner", "foodId": "food-9"}
    kinds = {(r.path, r.kind) for r in result.repairs}
    assert ("recipeId", "null_dropped") in kinds
    assert ("foodId", "key_renamed") in kinds
    assert ("ids", "wrapped_in_array") not in kinds
    assert ("mealType", "enum_case_normalized") not in kinds


def test_required_null_and_ambiguous_keys_are_not_normalized() -> None:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["recipeId"],
        "properties": {"recipeId": {"type": "string"}, "foodId": {"type": "string"}, "food_Id": {"type": "string"}},
    }
    result = repair_tool_arguments({"recipeId": None, "FOODID": "x"}, schema, mode="conservative")

    # Required null kept (validation will report it); FOODID maps to two candidates -> untouched.
    assert result.args == {"recipeId": None, "FOODID": "x"}


def test_key_rename_never_overwrites_existing_field() -> None:
    result = repair_tool_arguments({"query": "x", "foodId": "keep", "food_id": "drop?"}, READ_SCHEMA, mode="conservative")

    assert result.args["foodId"] == "keep"
    assert result.args["food_id"] == "drop?"


def test_wrap_requires_value_to_validate_against_items() -> None:
    result = repair_tool_arguments({"query": "x", "ids": ""}, READ_SCHEMA, mode="conservative")

    assert result.args["ids"] == ""


def test_nullable_fields_keep_null() -> None:
    result = repair_tool_arguments(
        {"recommendations": [{"foodId": "food-1", "recipeId": None, "reason": "ok"}], "mealType": None},
        TODAY_RECOMMENDATION_INPUT,
        mode="conservative",
    )

    assert result.args["recommendations"][0]["recipeId"] is None
    assert result.args["mealType"] is None
    assert result.repairs == []


# --- Draft safety --------------------------------------------------------------

DRAFT_MODEL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draft"],
    "properties": {
        "draft": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "items": {"type": "array", "items": {"type": "object"}},
                "note": {"type": "string"},
                "servings": {"type": "integer"},
            },
        },
        "intentEvidence": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"quotes": {"type": "array", "items": {"type": "string"}}, "level": {"type": "string", "enum": ["explicit", "implied"]}},
        },
        "continuation": {"type": ["object", "null"], "properties": {"nextSkillKey": {"type": "string"}}},
    },
}


def test_side_effect_mode_mapping() -> None:
    assert repair_mode_for_side_effect("read") == "conservative"
    assert repair_mode_for_side_effect("control") == "conservative"
    assert repair_mode_for_side_effect("draft") == "lossless"
    assert repair_mode_for_side_effect("write") == "lossless"
    assert repair_mode_for_side_effect(None) == "lossless"


def test_draft_tools_only_get_lossless_repairs() -> None:
    args = {
        "draft": '{"items": [{"a": 1}], "note": null, "servings": "2"}',
        "intentEvidence": '{"quotes": "就要这个", "level": "Explicit"}',
    }
    result = repair_tool_arguments(args, DRAFT_MODEL_SCHEMA, mode=repair_mode_for_side_effect("draft"))

    # Optional non-nullable null is dropped losslessly; servings coerced to int.
    assert result.args["draft"] == {"items": [{"a": 1}], "servings": 2}
    # intentEvidence: decoded only; no wrap / enum normalization.
    assert result.args["intentEvidence"] == {"quotes": "就要这个", "level": "Explicit"}


def test_intent_evidence_and_continuation_subtrees_are_decode_only() -> None:
    schema = {
        "type": "object",
        "properties": {
            "draft": {"type": "object", "properties": {"note": {"type": "string"}, "servings": {"type": "integer"}}},
            "intentEvidence": {
                "type": "object",
                "properties": {
                    "quotes": {"type": "array", "items": {"type": "string"}},
                    "level": {"type": "string", "enum": ["explicit", "implied"]},
                    "rowVersion": {"type": "integer"},
                    "ok": {"type": "boolean"},
                },
            },
            "continuation": {
                "type": ["object", "null"],
                "properties": {"nextSkillKey": {"type": "string"}, "step": {"type": "integer"}},
            },
        },
    }
    args = {
        "draft": {"note": None, "servings": "2"},
        "intentEvidence": '{"quotes": "一句话", "level": "Explicit", "rowVersion": "3", "ok": "true"}',
        "continuation": '{"nextSkillKey": "shopping", "step": "1"}',
    }
    result = repair_tool_arguments(args, schema, mode="conservative")

    # Container strings decode, but no scalar coercion or conservative normalization inside.
    assert result.args["intentEvidence"] == {
        "quotes": "一句话",
        "level": "Explicit",
        "rowVersion": "3",
        "ok": "true",
    }
    assert result.args["continuation"] == {"nextSkillKey": "shopping", "step": "1"}
    # The draft subtree itself follows the requested mode.
    assert result.args["draft"] == {"servings": 2}


def test_fields_are_never_moved_across_levels() -> None:
    args = {"draft": {"note": "x", "intentEvidence": {"quotes": ["a"]}}}
    result = repair_tool_arguments(args, DRAFT_MODEL_SCHEMA, mode="conservative")

    assert "intentEvidence" not in result.args
    assert result.args["draft"]["intentEvidence"] == {"quotes": ["a"]}


def test_any_of_json_string_is_decoded_only_when_an_option_matches() -> None:
    schema = {
        "type": "object",
        "properties": {
            "target": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "object", "required": ["id"]}]}
        },
    }
    ok = repair_tool_arguments({"target": '{"id": "x"}'}, schema, mode="lossless")
    bad = repair_tool_arguments({"target": '{"other": 1}'}, schema, mode="lossless")

    assert ok.args["target"] == {"id": "x"}
    assert bad.args["target"] == '{"other": 1}'


# --- Gateway integration -------------------------------------------------------


def _gateway_with(definition: ToolDefinition, events: list[dict[str, Any]]) -> OrchestratorToolGateway:
    gateway = OrchestratorToolGateway.__new__(OrchestratorToolGateway)
    tracer = SimpleNamespace(record_event=lambda *args, **kwargs: events.append({"args": args, **kwargs}))
    gateway.context = SimpleNamespace(run_id="run-1", tracer=tracer, trace_parent_span_id="span-root")
    gateway.state = SimpleNamespace(current_tool_definitions={definition.name: definition}, trace_round_index=4)
    return gateway


def _definition(name: str, *, side_effect: str, input_schema: dict[str, Any]) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        display_name=name,
        description=name,
        input_schema=input_schema,
        output_schema={"type": "object"},
        permission="family:read",
        side_effect=side_effect,  # type: ignore[arg-type]
        handler=lambda _c, _p: {},
    )


def test_gateway_repairs_against_model_schema_and_records_value_free_trace() -> None:
    events: list[dict[str, Any]] = []
    definition = _definition("meal_plan.recommend_today", side_effect="read", input_schema=TODAY_RECOMMENDATION_INPUT)
    gateway = _gateway_with(definition, events)

    repaired = gateway._repair_tool_arguments("meal_plan.recommend_today", dict(REAL_STRINGIFIED_RECOMMENDATIONS))

    assert isinstance(repaired["recommendations"], list)
    assert len(events) == 1
    event = events[0]
    assert event["args"] == ("tool_argument_repair", "meal_plan.recommend_today")
    assert event["payload"] == {"repairs": [{"path": "recommendations", "kind": "json_decoded"}], "repairCount": 1}
    assert "food-b167e8d5306b" not in repr(event)


def test_gateway_leaves_unknown_tools_and_clean_payloads_untouched() -> None:
    events: list[dict[str, Any]] = []
    definition = _definition("food.search", side_effect="read", input_schema=READ_SCHEMA)
    gateway = _gateway_with(definition, events)
    payload = {"query": "番茄", "limit": 5}

    assert gateway._repair_tool_arguments("food.search", payload) is payload
    assert gateway._repair_tool_arguments("missing.tool", {"limit": "5"}) == {"limit": "5"}
    assert events == []


def test_gateway_uses_draft_wrapper_schema_with_lossless_mode() -> None:
    events: list[dict[str, Any]] = []
    draft_input = {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft"],
        "properties": {
            "draft": {
                "type": "object",
                "properties": {"servings": {"type": "integer"}, "note": {"type": "string"}},
            }
        },
    }
    definition = _definition("recipe.create_draft", side_effect="draft", input_schema=draft_input)
    gateway = _gateway_with(definition, events)

    repaired = gateway._repair_tool_arguments(
        "recipe.create_draft",
        {"draft": '{"servings": "2", "note": null}'},
    )

    assert repaired == {"draft": {"servings": 2}}


def _real_gateway(active_skills: list[str], *, message: str = "今晚吃什么") -> OrchestratorToolGateway:
    from unittest.mock import MagicMock

    from app.ai.skills.base import SkillContext
    from app.ai.skills.registry import build_workspace_skill_registry
    from app.ai.tools.base import ToolContext
    from app.ai.tools.executor import ToolExecutor
    from app.ai.tools.registry import build_workspace_tool_registry
    from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
    from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
    from app.ai.workflows.orchestrator.state import OrchestratorRunState

    registry = build_workspace_tool_registry()
    skill_registry = build_workspace_skill_registry()
    injection_manager = SkillInjectionManager(skill_registry)
    assembler = ContextAssembler(injection_manager)
    tool_executor = ToolExecutor(
        registry,
        ToolContext(
            db=MagicMock(),
            family_id="fam-1",
            user_id="user-1",
            conversation_id="conv-1",
            run_id="run-1",
        ),
    )
    context = SkillContext(
        db=MagicMock(),
        family_id="fam-1",
        user_id="user-1",
        conversation_id="conv-1",
        run_id="run-1",
        conversation=[],
        current_message=message,
        tool_executor=tool_executor,
    )
    profile_state = assembler.profile_state(context)
    capability_policy = assembler.capability_policy(profile_state)
    base_budget = assembler.budget_config(profile_state, capability_policy)
    budget = injection_manager.budget_config_for(active_skills, base_budget, capability_policy)
    state = OrchestratorRunState(
        active_skill_keys=list(active_skills),
        profile_key=str(profile_state.get("key") or ""),
        response_style=str(profile_state.get("responseStyle") or ""),
        capability_policy=capability_policy,
        base_budget_config=base_budget,
        budget_config=budget,
        injection_history=[],
        trace_round_index=1,
        message_id="msg-1",
        part_id="part-1",
        historical_tool_signatures=[],
    )
    gateway = OrchestratorToolGateway(
        context=context,
        injection_manager=injection_manager,
        state=state,
    )
    gateway.refresh_tools()
    return gateway


def test_gateway_prepare_parallel_read_repairs_before_returning_payload() -> None:
    gateway = _real_gateway(["meal_plan"])

    short_circuit, prepared, _runtime_def, _sig = gateway.prepare_parallel_read(
        "meal_plan.recommend_today",
        dict(REAL_STRINGIFIED_RECOMMENDATIONS),
    )

    assert short_circuit is None
    assert prepared is not None
    assert isinstance(prepared["recommendations"], list)
    assert len(prepared["recommendations"]) == 3


def test_gateway_call_tool_still_rejects_intent_evidence_nested_inside_json_string_draft() -> None:
    import json

    from app.services.ai_contracts.errors import ToolExecutionError
    from app.ai.observability import error_codes

    gateway = _real_gateway(["food_profile"], message="收藏这道菜")
    nested_draft_str = json.dumps(
        {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "set_favorite",
            "targetId": "food-1",
            "expectedRowVersion": 1,
            "payload": {"favorite": True, "intentEvidence": {"level": "explicit", "quotes": ["收藏"]}},
        }
    )
    with pytest.raises(ToolExecutionError) as exc_info:
        gateway.call_tool("food_profile.create_draft", {"draft": nested_draft_str})

    assert exc_info.value.code == error_codes.TOOL_INPUT_VALIDATION_FAILED
    assert "top-level arguments.intentEvidence" in str(exc_info.value)
