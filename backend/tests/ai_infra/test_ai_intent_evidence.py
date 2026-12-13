from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import json

import pytest

from app.ai.tools.schemas import INTENT_EVIDENCE_SCHEMA
from app.ai.tools.validation import validate_json_value
from app.services.ai_auto_execution.intent_evidence import (
    intent_evidence_validation_record,
    trusted_sources_from_current_ui_subject,
    trusted_sources_from_human_input_result,
    trusted_sources_from_tool_output,
    validate_intent_evidence,
)
from app.services.ai_auto_execution.policy_types import (
    CriticalEvidenceRequirement,
    TrustedResolutionSource,
)
from app.services.clock import today_for_family


def _evidence(
    *,
    clarity: str = "explicit_complete",
    quotes: list[dict] | None = None,
    sources: list[dict] | None = None,
    ambiguity_codes: list[str] | None = None,
    defaulted_fields: list[str] | None = None,
) -> dict:
    return {
        "intentClarity": clarity,
        "sourceQuotes": quotes or [],
        "resolutionSources": sources or [],
        "ambiguityCodes": ambiguity_codes or [],
        "defaultedFields": defaulted_fields or [],
    }


def test_explicit_context_resolution_requires_trusted_call_and_version() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            quotes=[{"fields": ["action"], "text": "收藏这个"}],
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food-1",
                    "entityId": "food-tomato",
                    "rowVersion": 3,
                }
            ],
        ),
        current_message="  收藏这个  ",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-tomato", "entity_id"),
        ),
        trusted_sources={
            "call-food-1": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-1",
                family_id="family-ai",
                entity_versions={"food-tomato": 3},
            )
        },
    )

    assert validation.clarity == "explicit_context_resolved"
    assert validation.verified_fields == frozenset({"action", "targetId"})
    assert validation.verified_values["targetId"] == "food-tomato"
    assert validation.reason_codes == ()


def test_human_input_selection_is_trusted_only_for_selected_option() -> None:
    artifact = {
        "id": "human_input:req-1",
        "type": "human.input_result",
        "status": "completed",
        "payload": {
            "request": {"options": [{"id": "food-1"}, {"id": "food-2"}]},
            "selectedOptionIds": ["food-1"],
        },
    }
    trusted = trusted_sources_from_human_input_result(artifact=artifact, family_id="family-ai")
    assert set(trusted["human_input:req-1"].entity_versions) == {"food-1"}

    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            quotes=[{"fields": ["action"], "text": "收藏这个"}],
            sources=[{
                "fields": ["targetId"],
                "kind": "conversation_artifact",
                "referenceId": "human_input:req-1",
                "entityId": "food-2",
            }],
        ),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("targetId", "food-2", "entity_id"),),
        trusted_sources=trusted,
    )
    assert "resolution_source_untrusted" in validation.reason_codes


def test_tool_source_bridges_shallow_payload_favorite() -> None:
    trusted = trusted_sources_from_tool_output(
        tool_name="food.read_by_id",
        tool_call_id="call-food",
        family_id="family-ai",
        output={"item": {"id": "food-1", "favorite": True, "rowVersion": 2}},
    )
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            quotes=[{"fields": ["action", "payload.favorite"], "text": "收藏这个"}],
            sources=[{
                "fields": ["payload.favorite"],
                "kind": "tool_result",
                "referenceId": "call-food",
                "entityId": "food-1",
            }],
        ),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
        ),
        trusted_sources=trusted,
    )
    assert validation.reason_codes == ()


def test_server_binds_omitted_resolution_source_version() -> None:
    evidence = _evidence(
        clarity="explicit_context_resolved",
        quotes=[{"fields": ["action"], "text": "收藏这个"}],
        sources=[
            {
                "fields": ["targetId"],
                "kind": "tool_result",
                "referenceId": "call-food-omitted-version",
                "entityId": "food-tomato",
            }
        ],
    )
    validation = validate_intent_evidence(
        evidence=evidence,
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-tomato", "entity_id"),
        ),
        trusted_sources={
            "call-food-omitted-version": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-omitted-version",
                family_id="family-ai",
                entity_versions={"food-tomato": 3},
            )
        },
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset({"action", "targetId"})
    assert validation.normalized_evidence["resolutionSources"][0]["rowVersion"] == 3


def test_server_version_comparison_accepts_json_integer_string() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food-string-version",
                    "entityId": "food-tomato",
                    "rowVersion": "3",
                }
            ],
        ),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("targetId", "food-tomato", "entity_id"),),
        trusted_sources={
            "call-food-string-version": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-string-version",
                family_id="family-ai",
                entity_versions={"food-tomato": 3},
            )
        },
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset({"targetId"})


def test_model_declared_empty_defaults_does_not_prove_critical_fields() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-tomato", "entity_id"),
        ),
        trusted_sources={},
    )

    assert "intent_evidence_missing" in validation.reason_codes
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    "clarity",
    ["explicit_complete", "explicit_context_resolved", "explicit_incomplete", "inferred"],
)
def test_validator_preserves_all_model_clarity_levels_without_upgrading(clarity: str) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity=clarity,
            quotes=[{"fields": ["action"], "text": "收藏这个"}],
        ),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),),
        trusted_sources={},
    )

    assert validation.clarity == clarity
    assert validation.verified_fields == frozenset({"action"})


def test_source_quote_match_normalizes_nfc_and_all_unicode_whitespace() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action"], "text": "Caf\u00e9\t收藏这个"}],
        ),
        current_message="请把 Cafe\u0301\u3000 \n收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_values == {"action": "set_favorite:true"}


def test_source_quote_must_be_contained_in_current_message() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": "取消收藏"}]),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", "set_favorite:false", "explicit_action"),),
        trusted_sources={},
    )

    assert "source_quote_mismatch" in validation.reason_codes
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("trusted_source", "declared_entity", "declared_version", "expected_reason"),
    [
        (None, "food-tomato", 3, "resolution_source_untrusted"),
        (
            TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-1",
                family_id="family-other",
                entity_versions={"food-tomato": 3},
            ),
            "food-tomato",
            3,
            "resolution_source_untrusted",
        ),
        (
            TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-1",
                family_id="family-ai",
                entity_versions={"food-tomato": 4},
            ),
            "food-tomato",
            3,
            "resolution_source_untrusted",
        ),
        (
            TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-1",
                family_id="family-ai",
                entity_versions={"food-other": 3},
            ),
            "food-other",
            3,
            "source_value_mismatch",
        ),
    ],
)
def test_resolution_source_rejects_untrusted_cross_family_stale_or_wrong_entity(
    trusted_source: TrustedResolutionSource | None,
    declared_entity: str,
    declared_version: int,
    expected_reason: str,
) -> None:
    trusted_sources = {"call-food-1": trusted_source} if trusted_source is not None else {}
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food-1",
                    "entityId": declared_entity,
                    "rowVersion": declared_version,
                }
            ],
        ),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("targetId", "food-tomato", "entity_id"),),
        trusted_sources=trusted_sources,
    )

    assert expected_reason in validation.reason_codes
    assert validation.verified_fields == frozenset()


def test_versioned_resolution_source_binds_omitted_server_version() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food-1",
                    "entityId": "food-tomato",
                }
            ],
        ),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("targetId", "food-tomato", "entity_id"),),
        trusted_sources={
            "call-food-1": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-1",
                family_id="family-ai",
                entity_versions={"food-tomato": 3},
            )
        },
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset({"targetId"})
    assert validation.normalized_evidence["resolutionSources"][0]["rowVersion"] == 3


@pytest.mark.parametrize(
    ("message", "field", "expected_value", "matcher_key"),
    [
        ("给番茄炒蛋打 4 分", "payload.foodEntryRatings[0].rating", 5, "rating"),
        ("买 1 盒牛奶", "quantity", 10, "quantity"),
        ("取消收藏这个", "payload.favorite", True, "boolean_direction"),
        ("2026-08-26 晚餐记录一下", "date", "2026-08-25", "date"),
        ("2026-08-26 晚餐记录一下", "mealType", "lunch", "meal_type"),
    ],
)
def test_quote_canonical_value_mismatch_never_verifies_payload(
    message: str,
    field: str,
    expected_value: object,
    matcher_key: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": [field], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement(field, expected_value, matcher_key),),
        trusted_sources={},
    )

    assert "source_value_mismatch" in validation.reason_codes
    assert field not in validation.verified_fields


@pytest.mark.parametrize(
    "message",
    [
        "给它打 15 分",
        "给它打 55 分",
        "给它打 5.5 分",
        "给它打 4.5.0 分",
        "给它打 4 分还是 5 分",
    ],
)
def test_rating_action_and_value_reject_non_unique_or_invalid_complete_number_tokens(
    message: str,
) -> None:
    rating_field = "payload.foodEntryRatings[0].rating"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", rating_field], "text": message}],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement(rating_field, 5, "rating"),
        ),
        trusted_sources={},
    )

    assert "source_value_unverifiable" in validation.reason_codes
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "normalized_rating"),
    [
        ("给它打 -1 分", 1),
        ("给它打 +6 分", 5),
        ("给它打 －1 分", 1),
        ("给它打 ＋6 分", 5),
        ("给它打 ﹣1 分", 1),
        ("给它打 −1 分", 1),
        ("给它打 4-5 分", 5),
    ],
)
def test_rating_action_and_value_reject_signed_or_hyphen_adjacent_number_tokens(
    message: str,
    normalized_rating: int,
) -> None:
    rating_field = "payload.foodEntryRatings[0].rating"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", rating_field], "text": message}],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement(rating_field, normalized_rating, "rating"),
        ),
        trusted_sources={},
    )

    assert "source_value_unverifiable" in validation.reason_codes
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "expected_rating"),
    [
        ("给它打 1 分", Decimal("1")),
        ("给它打 5 分", Decimal("5")),
        ("给它打 4.5 分", Decimal("4.5")),
    ],
)
def test_rating_action_and_value_share_one_valid_complete_number_token(
    message: str,
    expected_rating: Decimal,
) -> None:
    rating_field = "payload.foodEntryRatings[0].rating"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", rating_field], "text": message}],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement(rating_field, expected_rating, "rating"),
        ),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_values == {
        "action": "meal_log.rate_food",
        rating_field: expected_rating,
    }


def test_explicit_rating_cancellation_verifies_action_and_null_value() -> None:
    rating_field = "payload.foodEntryRatings[0].rating"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", rating_field], "text": "取消这道菜的评分"}],
        ),
        current_message="取消这道菜的评分",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement(rating_field, None, "rating"),
        ),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset({"action", rating_field})
    assert validation.verified_values[rating_field] is None


@pytest.mark.parametrize(
    "message",
    [
        "取消评分，改成 5 分",
        "取消评分 5 分",
        "取消评分然后评分为 5 分",
    ],
)
def test_rating_cancellation_with_new_value_or_conflicting_direction_fails_closed(message: str) -> None:
    rating_field = "payload.foodEntryRatings[0].rating"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", rating_field], "text": message}],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement(rating_field, None, "rating"),
        ),
        trusted_sources={},
    )

    assert validation.verified_fields == frozenset()
    assert "source_value_unverifiable" in validation.reason_codes


def test_cancelled_rating_keeps_value_but_never_proves_positive_action_direction() -> None:
    message = "取消给它打 5 分"
    rating_field = "payload.foodEntryRatings[0].rating"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", rating_field], "text": message}],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement(rating_field, 5, "rating"),
        ),
        trusted_sources={},
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset({rating_field})


@pytest.mark.parametrize(
    ("message", "expected_action", "expected_reason"),
    [
        ("不收藏这个", "set_favorite:true", "source_value_mismatch"),
        ("取消收藏这个", "set_favorite:true", "source_value_mismatch"),
        ("不要给番茄炒蛋打 5 分", "meal_log.rate_food", "source_value_unverifiable"),
        ("取消给番茄炒蛋打 5 分", "meal_log.rate_food", "source_value_unverifiable"),
        ("别买牛奶", "shopping_list.create", "source_value_unverifiable"),
        ("取消购买牛奶", "shopping_list.create", "source_value_unverifiable"),
        ("不要记录这餐", "meal_log.simple_create", "source_value_unverifiable"),
        ("取消记录这餐", "meal_log.simple_create", "source_value_unverifiable"),
        ("别安排这餐", "meal_plan.simple_create", "source_value_unverifiable"),
        ("取消安排这餐", "meal_plan.simple_create", "source_value_unverifiable"),
    ],
)
def test_negated_or_cancelled_action_never_proves_a_positive_command(
    message: str,
    expected_action: str,
    expected_reason: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert expected_reason in validation.reason_codes
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    "message",
    [
        "不收藏这个",
        "不要标记完成",
        "别开启这个选项",
        "这个不要收藏，那个收藏",
    ],
)
def test_boolean_direction_rejects_negated_or_scope_ambiguous_positive_claims(message: str) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["payload.enabled"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("payload.enabled", True, "boolean_direction"),),
        trusted_sources={},
    )

    assert validation.reason_codes
    assert validation.verified_fields == frozenset()


def test_favorite_cancellation_verifies_only_the_false_direction() -> None:
    message = "取消收藏这个"
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", "set_favorite:false", "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_values == {"action": "set_favorite:false"}


@pytest.mark.parametrize(
    ("message", "expected_action"),
    [
        ("收藏这个，但不要收藏另一个", "set_favorite:true"),
        ("给番茄打 5 分，但不要给鸡蛋打 5 分", "meal_log.rate_food"),
        ("买牛奶，但别买鸡蛋", "shopping_list.create"),
        ("记录这餐，但不要记录那餐", "meal_log.simple_create"),
        ("安排这餐，但别安排那餐", "meal_plan.simple_create"),
    ],
)
def test_mixed_direction_action_quote_is_scope_ambiguous(
    message: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "expected_action"),
    [
        ("为什么要收藏这个？", "set_favorite:true"),
        ("这个已经收藏了", "set_favorite:true"),
        ("我打算收藏这个", "set_favorite:true"),
        ("为什么给这道菜打 5 分？", "meal_log.rate_food"),
        ("这道菜已经打 5 分了", "meal_log.rate_food"),
        ("我准备给这道菜打 5 分", "meal_log.rate_food"),
        ("为什么要取消这道菜的评分？", "meal_log.rate_food"),
        ("这道菜的评分已经取消了", "meal_log.rate_food"),
        ("我打算取消这道菜的评分", "meal_log.rate_food"),
        ("为什么要买牛奶？", "shopping_list.create"),
        ("牛奶已经买了", "shopping_list.create"),
        ("我可能会买牛奶", "shopping_list.create"),
        ("为什么要修改购物项？", "update"),
        ("购物项已经修改了", "update"),
        ("我准备修改购物项", "update"),
        ("为什么要恢复购物项？", "set_done:false"),
        ("购物项已经恢复了", "set_done:false"),
        ("我打算恢复购物项", "set_done:false"),
        ("为什么要记录一下今天午餐？", "meal_log.simple_create"),
        ("今天午餐已经记录了", "meal_log.simple_create"),
        ("我打算记录一下今天午餐吃了番茄炒蛋", "meal_log.simple_create"),
        ("为什么要把明晚的番茄炒蛋安排到计划？", "meal_plan.simple_create"),
        ("明晚的番茄炒蛋已经安排到计划了", "meal_plan.simple_create"),
        ("我打算把明晚的番茄炒蛋安排到计划", "meal_plan.simple_create"),
    ],
)
def test_explicit_action_rejects_questions_facts_and_intent_descriptions(
    message: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "quote", "expected_action"),
    [
        ("请复述：这个收藏了", "这个收藏了", "set_favorite:true"),
        ("请总结：给这道菜打 5 分", "给这道菜打 5 分", "meal_log.rate_food"),
        ("请翻译：取消这道菜的评分", "取消这道菜的评分", "meal_log.rate_food"),
        ("请复述：买牛奶", "买牛奶", "shopping_list.create"),
        ("请解释：修改购物项", "修改购物项", "update"),
        ("请翻译：恢复购物项", "恢复购物项", "set_done:false"),
        ("请复述：记录一下今天午餐", "记录一下今天午餐", "meal_log.simple_create"),
        ("请总结：把明晚的番茄炒蛋安排到计划", "把明晚的番茄炒蛋安排到计划", "meal_plan.simple_create"),
    ],
)
def test_explicit_action_rejects_meta_requests_wrapping_an_action_quote(
    message: str,
    quote: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": quote}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "expected_action"),
    [
        ("请收藏这个", "set_favorite:true"),
        ("取消收藏这个", "set_favorite:false"),
        ("请给这道菜打 5 分", "meal_log.rate_food"),
        ("请取消这道菜的评分", "meal_log.rate_food"),
        ("帮我买牛奶", "shopping_list.create"),
        ("请修改购物项", "update"),
        ("恢复购物项", "set_done:false"),
        ("请记录一下今天午餐吃了番茄炒蛋", "meal_log.simple_create"),
        ("帮我记录一下今天午餐吃了番茄炒蛋", "meal_log.simple_create"),
        ("请把明晚的番茄炒蛋安排到计划", "meal_plan.simple_create"),
        ("帮我把明晚的番茄炒蛋安排到计划", "meal_plan.simple_create"),
    ],
)
def test_explicit_action_accepts_clear_current_requests(
    message: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_values == {"action": expected_action}


def test_quantity_matcher_ignores_numbers_from_an_explicit_date() -> None:
    message = "2026-08-26 买 1 盒牛奶"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {
                    "fields": ["items[0].date", "items[0].quantity", "items[0].unit"],
                    "text": message,
                }
            ],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-milk",
                    "entityId": "ingredient-milk",
                    "rowVersion": 3,
                }
            ],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].date", "2026-08-26", "date"),
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources={
            "call-milk": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-milk",
                family_id="family-ai",
                entity_versions={"ingredient-milk": 3},
                entity_values={
                    "ingredient-milk": {"entity_id": "ingredient-milk", "text": "牛奶"}
                },
            )
        },
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset(
        {
            "items[0].date",
            "items[0].ingredient_id",
            "items[0].quantity",
            "items[0].unit",
        }
    )


def _shopping_item_sources(*, reversed_targets: bool) -> tuple[list[dict], dict[str, TrustedResolutionSource]]:
    item_entities = (
        ("ingredient-egg", "ingredient-milk")
        if reversed_targets
        else ("ingredient-milk", "ingredient-egg")
    )
    sources = [
        {
            "fields": [f"items[{index}].ingredient_id"],
            "kind": "tool_result",
            "referenceId": "call-shopping-items",
            "entityId": entity_id,
            "rowVersion": 3,
        }
        for index, entity_id in enumerate(item_entities)
    ]
    trusted = {
        "call-shopping-items": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-shopping-items",
            family_id="family-ai",
            entity_versions={"ingredient-milk": 3, "ingredient-egg": 3},
            entity_values={
                "ingredient-milk": {"entity_id": "ingredient-milk", "text": "牛奶"},
                "ingredient-egg": {"entity_id": "ingredient-egg", "text": "鸡蛋"},
            },
        )
    }
    return sources, trusted


def test_multi_item_quotes_bind_each_quantity_and_unit_to_its_server_resolved_entity() -> None:
    message = "买 1 盒牛奶和 2 盒鸡蛋"
    sources, trusted = _shopping_item_sources(reversed_targets=False)
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒牛奶"},
                {"fields": ["items[1].quantity", "items[1].unit"], "text": "2 盒鸡蛋"},
            ],
            sources=sources,
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            CriticalEvidenceRequirement("items[1].ingredient_id", "ingredient-egg", "entity_id"),
            CriticalEvidenceRequirement("items[1].quantity", 2, "quantity"),
            CriticalEvidenceRequirement("items[1].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset(
        {
            "items[0].ingredient_id",
            "items[0].quantity",
            "items[0].unit",
            "items[1].ingredient_id",
            "items[1].quantity",
            "items[1].unit",
        }
    )


def test_multi_item_quotes_cannot_rebind_quantities_to_different_resolved_entities() -> None:
    message = "买 1 盒牛奶和 2 盒鸡蛋"
    sources, trusted = _shopping_item_sources(reversed_targets=True)
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒牛奶"},
                {"fields": ["items[1].quantity", "items[1].unit"], "text": "2 盒鸡蛋"},
            ],
            sources=sources,
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-egg", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            CriticalEvidenceRequirement("items[1].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[1].quantity", 2, "quantity"),
            CriticalEvidenceRequirement("items[1].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )

    assert "source_value_unverifiable" in validation.reason_codes
    assert validation.verified_fields == frozenset(
        {"items[0].ingredient_id", "items[1].ingredient_id"}
    )


def test_multi_item_short_value_quotes_cannot_bypass_entity_tuple_binding() -> None:
    message = "买 1 盒牛奶和 2 盒鸡蛋"
    sources, trusted = _shopping_item_sources(reversed_targets=True)
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒"},
                {"fields": ["items[1].quantity", "items[1].unit"], "text": "2 盒"},
            ],
            sources=sources,
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-egg", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            CriticalEvidenceRequirement("items[1].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[1].quantity", 2, "quantity"),
            CriticalEvidenceRequirement("items[1].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )

    assert "source_value_unverifiable" in validation.reason_codes
    assert validation.verified_fields == frozenset(
        {"items[0].ingredient_id", "items[1].ingredient_id"}
    )


def test_item_tuple_rejects_a_name_shared_by_multiple_trusted_entity_candidates() -> None:
    message = "买 1 盒牛奶"
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["items[0].quantity", "items[0].unit"], "text": message},
            ],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-ambiguous-milk",
                    "entityId": "ingredient-milk-a",
                }
            ],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk-a", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources={
            "call-ambiguous-milk": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-ambiguous-milk",
                family_id="family-ai",
                entity_versions={"ingredient-milk-a": None, "ingredient-milk-b": None},
                entity_values={
                    "ingredient-milk-a": {
                        "entity_id": "ingredient-milk-a",
                        "text": "牛奶",
                    },
                    "ingredient-milk-b": {
                        "entity_id": "ingredient-milk-b",
                        "text": "牛奶",
                    },
                },
            )
        },
    )

    assert "source_value_unverifiable" in validation.reason_codes
    assert validation.verified_fields == frozenset({"items[0].ingredient_id"})


def test_scoped_item_binding_accepts_natural_oral_modifiers_and_word_order() -> None:
    for message, quote in (
        ("买 1 盒有机牛奶", "1 盒有机牛奶"),
        ("把 1 盒脱脂纯牛奶加入购物清单", "1 盒脱脂纯牛奶"),
        ("牛奶买 1 盒", "牛奶买 1 盒"),
    ):
        sources, trusted = _shopping_item_sources(reversed_targets=False)
        validation = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["items[0].quantity", "items[0].unit"], "text": quote},
                ],
                sources=[sources[0]],
            ),
            current_message=message,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
                CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
                CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            ),
            trusted_sources=trusted,
        )
        assert validation.reason_codes == (), f"unexpected reasons for {message!r}: {validation.reason_codes}"
        assert validation.verified_fields == frozenset(
            {"items[0].ingredient_id", "items[0].quantity", "items[0].unit"}
        )


def test_scoped_item_binding_accepts_multi_item_oral_modifiers_while_blocking_cross_entity_leaks() -> None:
    message = "买 1 盒鲜牛奶和 2 盒土鸡蛋"
    sources, trusted = _shopping_item_sources(reversed_targets=False)
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒鲜牛奶"},
                {"fields": ["items[1].quantity", "items[1].unit"], "text": "2 盒土鸡蛋"},
            ],
            sources=sources,
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            CriticalEvidenceRequirement("items[1].ingredient_id", "ingredient-egg", "entity_id"),
            CriticalEvidenceRequirement("items[1].quantity", 2, "quantity"),
            CriticalEvidenceRequirement("items[1].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )
    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset(
        {
            "items[0].ingredient_id",
            "items[0].quantity",
            "items[0].unit",
            "items[1].ingredient_id",
            "items[1].quantity",
            "items[1].unit",
        }
    )

    # Quoting a negated oral item or an entire multi-item sentence must still fail closed.
    negated_message = "别买 1 盒有机牛奶"
    negated = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": negated_message},
                {"fields": ["items[0].quantity", "items[0].unit"], "text": negated_message},
            ],
            sources=[sources[0]],
        ),
        current_message=negated_message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )
    assert "source_value_unverifiable" in negated.reason_codes
    assert negated.verified_fields == frozenset({"items[0].ingredient_id"})

    ambiguous_span = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["items[0].quantity", "items[0].unit"], "text": message},
            ],
            sources=[sources[0]],
        ),
        current_message=message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )
    assert "source_value_unverifiable" in ambiguous_span.reason_codes
    assert ambiguous_span.verified_fields == frozenset({"items[0].ingredient_id"})

    # Same quantity repeated across two items in one quote must also fail closed.
    same_qty_message = "买 1 盒牛奶和 1 盒鸡蛋"
    same_qty = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": same_qty_message}],
            sources=[sources[0]],
        ),
        current_message=same_qty_message,
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
    )
    assert "source_value_unverifiable" in same_qty.reason_codes
    assert same_qty.verified_fields == frozenset({"items[0].ingredient_id"})

    # When a more specific trusted catalog entity ("有机牛奶") exists, quoting it
    # must NOT bind to plain "牛奶", while binding to "有机牛奶" itself succeeds.
    competing_trusted = {
        "call-milk-specific": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-milk-specific",
            family_id="family-ai",
            entity_versions={"ingredient-milk": None, "ingredient-organic-milk": None},
            entity_values={
                "ingredient-milk": {"entity_id": "ingredient-milk", "text": "牛奶"},
                "ingredient-organic-milk": {"entity_id": "ingredient-organic-milk", "text": "有机牛奶"},
            },
        )
    }
    wrong_target = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒有机牛奶"}],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-milk-specific",
                    "entityId": "ingredient-milk",
                }
            ],
        ),
        current_message="买 1 盒有机牛奶",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=competing_trusted,
    )
    assert "source_value_unverifiable" in wrong_target.reason_codes

    right_target = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒有机牛奶"}],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-milk-specific",
                    "entityId": "ingredient-organic-milk",
                }
            ],
        ),
        current_message="买 1 盒有机牛奶",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-organic-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=competing_trusted,
    )
    assert right_target.reason_codes == ()
    assert right_target.verified_fields == frozenset(
        {"items[0].ingredient_id", "items[0].quantity", "items[0].unit"}
    )


def test_scoped_item_binding_blocks_cross_tool_competing_entity_conjunction_and_compound_nouns() -> None:
    # 1) Cross-tool-call competing entity: call-1 returns "牛奶", call-2 returns "有机牛奶",
    #    model only cites call-1 in resolutionSources for quote "1 盒有机牛奶".
    cross_tool_trusted = {
        "call-1": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-1",
            family_id="family-ai",
            entity_versions={"ingredient-milk": 1},
            entity_values={"ingredient-milk": {"entity_id": "ingredient-milk", "text": "牛奶"}},
        ),
        "call-2": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-2",
            family_id="family-ai",
            entity_versions={"food-organic-milk": 1},
            entity_values={"food-organic-milk": {"entity_id": "food-organic-milk", "text": "有机牛奶"}},
        ),
    }
    cross_tool = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": "1 盒有机牛奶"}],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-1",
                    "entityId": "ingredient-milk",
                }
            ],
        ),
        current_message="买 1 盒有机牛奶",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=cross_tool_trusted,
    )
    assert "source_value_unverifiable" in cross_tool.reason_codes
    assert cross_tool.verified_fields == frozenset({"items[0].ingredient_id"})

    # 2) Conjunction cross-item quantity leak: another un-resolved item carries the only number.
    milk_only_trusted = {
        "call-milk": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-milk",
            family_id="family-ai",
            entity_versions={"ingredient-milk": 1},
            entity_values={"ingredient-milk": {"entity_id": "ingredient-milk", "text": "牛奶"}},
        )
    }
    for cross_item_message in (
        "买牛奶和 1 盒草莓",
        "买 1 盒草莓和牛奶",
        "买牛奶，还有 1 盒草莓",
        "买 1 盒草莓、牛奶",
    ):
        leaked = validate_intent_evidence(
            evidence=_evidence(
                quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": cross_item_message}],
                sources=[
                    {
                        "fields": ["items[0].ingredient_id"],
                        "kind": "tool_result",
                        "referenceId": "call-milk",
                        "entityId": "ingredient-milk",
                    }
                ],
            ),
            current_message=cross_item_message,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-milk", "entity_id"),
                CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
                CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            ),
            trusted_sources=milk_only_trusted,
        )
        assert "source_value_unverifiable" in leaked.reason_codes, cross_item_message
        assert leaked.verified_fields == frozenset({"items[0].ingredient_id"}), cross_item_message

    # 3) Compound noun missing trailing boundary: "牛肉干"/"牛奶面包"/"番茄酱" must NOT bind "牛肉"/"牛奶"/"番茄".
    beef_trusted = {
        "call-beef": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-beef",
            family_id="family-ai",
            entity_versions={"ingredient-beef": 1},
            entity_values={"ingredient-beef": {"entity_id": "ingredient-beef", "text": "牛肉"}},
        )
    }
    for compound_message, compound_quote in (
        ("买 1 斤牛肉干", "1 斤牛肉干"),
        ("牛肉干买 1 斤", "牛肉干买 1 斤"),
    ):
        compound = validate_intent_evidence(
            evidence=_evidence(
                quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": compound_quote}],
                sources=[
                    {
                        "fields": ["items[0].ingredient_id"],
                        "kind": "tool_result",
                        "referenceId": "call-beef",
                        "entityId": "ingredient-beef",
                    }
                ],
            ),
            current_message=compound_message,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-beef", "entity_id"),
                CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
                CriticalEvidenceRequirement("items[0].unit", "斤", "unit"),
            ),
            trusted_sources=beef_trusted,
        )
        assert "source_value_unverifiable" in compound.reason_codes, compound_message
        assert compound.verified_fields == frozenset({"items[0].ingredient_id"}), compound_message

    # Positive guard: entity name itself containing "和" (e.g. "和牛") still passes cleanly.
    wagyu_trusted = {
        "call-wagyu": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-wagyu",
            family_id="family-ai",
            entity_versions={"ingredient-wagyu": 1},
            entity_values={"ingredient-wagyu": {"entity_id": "ingredient-wagyu", "text": "和牛"}},
        )
    }
    wagyu = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["items[0].quantity", "items[0].unit"], "text": "1 斤澳洲和牛"}],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-wagyu",
                    "entityId": "ingredient-wagyu",
                }
            ],
        ),
        current_message="买 1 斤澳洲和牛",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].ingredient_id", "ingredient-wagyu", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", 1, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "斤", "unit"),
        ),
        trusted_sources=wagyu_trusted,
    )
    assert wagyu.reason_codes == ()
    assert wagyu.verified_fields == frozenset(
        {"items[0].ingredient_id", "items[0].quantity", "items[0].unit"}
    )


def test_server_matcher_does_not_accept_one_value_from_an_ambiguous_meal_type_quote() -> None:
    message = "明天午餐或晚餐安排番茄小炒"
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["items[0].mealType"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("items[0].mealType", "lunch", "meal_type"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset()


def test_artifact_allowlisted_quantity_and_unit_must_match_the_draft() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            sources=[
                {
                    "fields": ["items[0].quantity", "items[0].unit"],
                    "kind": "conversation_artifact",
                    "referenceId": "ai-draft-source",
                    "entityId": "ingredient-tomato",
                    "rowVersion": 2,
                }
            ],
        ),
        current_message="按之前的清单买",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("items[0].quantity", 10, "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "袋", "unit"),
        ),
        trusted_sources={
            "ai-draft-source": TrustedResolutionSource(
                kind="conversation_artifact",
                reference_id="ai-draft-source",
                family_id="family-ai",
                entity_versions={"ingredient-tomato": 2},
                entity_values={
                    "ingredient-tomato": {
                        "items[0].quantity": 1,
                        "items[0].unit": "盒",
                    },
                },
            )
        },
    )

    assert "source_value_mismatch" in validation.reason_codes
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "requirements", "quotes", "sources"),
    [
        (
            "今天午餐吃了 1 份番茄小炒",
            (
                CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("date", today_for_family("family-ai").isoformat(), "date"),
                CriticalEvidenceRequirement("mealType", "lunch", "meal_type"),
                CriticalEvidenceRequirement("foods[0].foodId", "food-tomato", "entity_id"),
                CriticalEvidenceRequirement("foods[0].servings", 1, "servings"),
            ),
            [
                {
                    "fields": ["date", "mealType", "foods[0].servings"],
                    "text": "今天午餐吃了 1 份番茄小炒",
                }
            ],
            [
                {
                    "fields": ["foods[0].foodId"],
                    "kind": "tool_result",
                    "referenceId": "call-food",
                    "entityId": "food-tomato",
                    "rowVersion": 1,
                }
            ],
        ),
        (
            "明晚吃番茄小炒",
            (
                CriticalEvidenceRequirement("action", "meal_plan.simple_create", "explicit_action"),
                CriticalEvidenceRequirement(
                    "items[0].date",
                    (today_for_family("family-ai") + timedelta(days=1)).isoformat(),
                    "date",
                ),
                CriticalEvidenceRequirement("items[0].mealType", "dinner", "meal_type"),
                CriticalEvidenceRequirement("items[0].foodId", "food-tomato", "entity_id"),
            ),
            [
                {
                    "fields": ["items[0].date", "items[0].mealType"],
                    "text": "明晚吃番茄小炒",
                }
            ],
            [
                {
                    "fields": ["items[0].foodId"],
                    "kind": "tool_result",
                    "referenceId": "call-food",
                    "entityId": "food-tomato",
                    "rowVersion": 1,
                }
            ],
        ),
    ],
)
def test_complete_meal_statement_without_semantic_action_remains_manual_only(
    message: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    quotes: list[dict],
    sources: list[dict],
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=quotes, sources=sources),
        current_message=message,
        family_id="family-ai",
        requirements=requirements,
        trusted_sources={
            "call-food": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food",
                family_id="family-ai",
                entity_versions={"food-tomato": 1},
            )
        },
    )

    assert "intent_evidence_missing" in validation.reason_codes
    assert "action" not in validation.verified_fields


@pytest.mark.parametrize(
    ("message", "expected_action"),
    [
        ("记录今晚的番茄小炒", "meal_log.simple_create"),
        ("安排明天晚餐吃番茄小炒", "meal_plan.simple_create"),
    ],
)
def test_simple_meal_and_plan_require_explicit_product_action_phrases(
    message: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_values == {"action": expected_action}


def test_defaulted_critical_field_and_ambiguity_are_stable_manual_reasons() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["date"], "text": "今天"}],
            ambiguity_codes=["which_meal"],
            defaulted_fields=["date"],
        ),
        current_message="今天",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("date", today_for_family("family-ai").isoformat(), "date"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ("critical_default_used", "ambiguity_present")
    assert validation.verified_fields == frozenset()


def test_evidence_omission_falls_back_to_manual_eligibility() -> None:
    validation = validate_intent_evidence(
        evidence=None,
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),),
        trusted_sources={},
    )

    assert validation.clarity == "inferred"
    assert validation.normalized_evidence == {}
    assert validation.reason_codes == ("intent_evidence_missing",)


def test_evidence_schema_accepts_twenty_paths_and_rejects_twenty_five() -> None:
    valid = _evidence(
        quotes=[
            {
                "fields": [f"operations[{index}].payload.quantity" for index in range(20)],
                "text": "买这些",
            }
        ]
    )
    validate_json_value(valid, INTENT_EVIDENCE_SCHEMA, location="intentEvidence")

    invalid = _evidence(
        quotes=[
            {
                "fields": [f"operations[{index}].payload.quantity" for index in range(25)],
                "text": "买这些",
            }
        ]
    )
    with pytest.raises(ValueError):
        validate_json_value(invalid, INTENT_EVIDENCE_SCHEMA, location="intentEvidence")


@pytest.mark.parametrize(
    "evidence",
    [
        _evidence(quotes=[{"fields": ["action"], "text": "x"}] * 13),
        _evidence(quotes=[{"fields": ["action"], "text": "x" * 241}]),
        _evidence(quotes=[{"fields": ["x" * 81], "text": "x"}]),
        _evidence(defaulted_fields=[f"field-{index}" for index in range(25)]),
    ],
)
def test_evidence_schema_rejects_over_limit_arrays_and_text(evidence: dict) -> None:
    with pytest.raises(ValueError):
        validate_json_value(evidence, INTENT_EVIDENCE_SCHEMA, location="intentEvidence")


def test_purchasable_resolution_candidate_becomes_allowlisted_trusted_identity() -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="catalog.resolve",
        tool_call_id="call-purchasable-1",
        family_id="family-ai",
        output={
            "kind": "purchasable",
            "results": [
                {
                    "clientKey": "tomato",
                    "name": "番茄",
                    "status": "exact",
                    "candidates": [
                        {
                            "id": "ingredient-tomato",
                            "name": "番茄",
                            "targetType": "ingredient",
                            "matchType": "exact",
                            "matchReason": ["名称完全匹配"],
                            "defaultUnit": "个",
                            "quantityTrackingMode": "track_quantity",
                        }
                    ],
                }
            ],
        },
    )

    assert sources["call-purchasable-1"].allowed_draft_types == frozenset({"shopping_list"})
    assert sources["call-purchasable-1"].entity_versions == {"ingredient-tomato": None}
    assert sources["call-purchasable-1"].entity_values == {
        "ingredient-tomato": {"entity_id": "ingredient-tomato", "text": "番茄"}
    }


@pytest.mark.parametrize(
    ("resolve_kind", "expected_draft_types"),
    [
        ("ingredient", None),
        ("food", None),
        ("purchasable", frozenset({"shopping_list"})),
    ],
)
def test_resolution_tools_only_trust_unambiguous_single_exact_match(
    resolve_kind: str,
    expected_draft_types: frozenset[str] | None,
) -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="catalog.resolve",
        tool_call_id="call-res-filter",
        family_id="family-ai",
        output={
            "kind": resolve_kind,
            "results": [
                {
                    "name": "鸡蛋",
                    "status": "exact",
                    "candidates": [
                        {"id": "ing-egg", "name": "鸡蛋", "matchType": "exact", "rowVersion": 4}
                    ],
                },
                {
                    "name": "土鸡蛋",
                    "status": "candidate",
                    "candidates": [
                        {"id": "ing-semantic", "name": "散养鸡蛋", "matchType": "semantic", "rowVersion": 2}
                    ],
                },
                {
                    "name": "酸奶",
                    "status": "ambiguous",
                    "candidates": [
                        {"id": "food-yogurt-1", "name": "酸奶", "matchType": "exact", "rowVersion": 1},
                        {"id": "food-yogurt-2", "name": "酸奶", "matchType": "exact", "rowVersion": 1},
                    ],
                },
                {
                    "name": "伪造精确但多候选",
                    "status": "exact",
                    "candidates": [
                        {"id": "food-bad-1", "name": "伪造", "matchType": "exact", "rowVersion": 1},
                        {"id": "food-bad-2", "name": "伪造", "matchType": "exact", "rowVersion": 1},
                    ],
                },
            ],
        },
    )

    assert sources["call-res-filter"].allowed_draft_types == expected_draft_types
    assert set(sources["call-res-filter"].entity_versions.keys()) == {"ing-egg"}
    assert sources["call-res-filter"].entity_versions["ing-egg"] == 4


def test_resolution_rejects_missing_match_type_and_filtered_food_types() -> None:
    # Control check: valid exact catalog.resolve(kind="food") is trusted so the
    # rejections below genuinely exercise matchType / filteredByFoodTypes guards.
    valid = trusted_sources_from_tool_output(
        tool_name="catalog.resolve",
        tool_call_id="call-valid-food",
        family_id="family-ai",
        output={
            "kind": "food",
            "results": [
                {
                    "name": "酸奶",
                    "status": "exact",
                    "candidates": [
                        {"id": "food-yogurt", "name": "酸奶", "matchType": "exact", "rowVersion": 1}
                    ],
                }
            ],
        },
    )
    assert set(valid["call-valid-food"].entity_versions) == {"food-yogurt"}

    # Missing matchType must fail closed
    missing_mt = trusted_sources_from_tool_output(
        tool_name="catalog.resolve",
        tool_call_id="call-no-mt",
        family_id="family-ai",
        output={
            "kind": "food",
            "results": [
                {
                    "name": "酸奶",
                    "status": "exact",
                    "candidates": [{"id": "food-yogurt", "name": "酸奶", "rowVersion": 1}],
                }
            ],
        },
    )
    assert missing_mt == {}

    # Model-narrowed foodTypes filter cannot auto-trust ambiguous same-name foods
    filtered = trusted_sources_from_tool_output(
        tool_name="catalog.resolve",
        tool_call_id="call-filtered-types",
        family_id="family-ai",
        output={
            "kind": "food",
            "filteredByFoodTypes": True,
            "results": [
                {
                    "name": "酸奶",
                    "status": "exact",
                    "candidates": [
                        {"id": "food-yogurt-pkg", "name": "酸奶", "matchType": "exact", "rowVersion": 1}
                    ],
                }
            ],
        },
    )
    assert filtered == {}


def test_planning_snapshot_only_trusts_pending_shopping_items_for_shopping_list() -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="kitchen.read_planning_snapshot",
        tool_call_id="call-snap-1",
        family_id="family-ai",
        output={
            "pendingShopping": {
                "pendingCount": 1,
                "items": [
                    {
                        "id": "shop-milk-1",
                        "title": "牛奶",
                        "quantity": 2,
                        "unit": "盒",
                        "ingredientId": "ing-milk-1",
                        "foodId": "food-milk-1",
                        "rowVersion": 3,
                    }
                ],
            },
            "upcomingPlans": [
                {
                    "id": "plan-1",
                    "date": "2026-12-08",
                    "mealType": "dinner",
                    "title": "番茄炒蛋",
                    "foodId": "food-egg-1",
                    "recipeId": "recipe-egg-1",
                    "rowVersion": 2,
                }
            ],
            "recentMeals": [
                {
                    "id": "meal-1",
                    "date": "2026-12-06",
                    "mealType": "lunch",
                    "foods": [{"foodId": "food-egg-1", "foodName": "番茄炒蛋", "rating": 5}],
                }
            ],
        },
    )
    source = sources["call-snap-1"]
    assert source.allowed_draft_types == frozenset({"shopping_list"})
    assert source.entity_versions == {"shop-milk-1": 3}
    assert source.entity_values == {"shop-milk-1": {"entity_id": "shop-milk-1", "text": "牛奶"}}
    # Must NOT leak food/ingredient/plan/meal identities from narrow snapshot slices.
    for excluded_id in ("ing-milk-1", "food-milk-1", "plan-1", "food-egg-1", "recipe-egg-1", "meal-1"):
        assert excluded_id not in source.entity_versions

    # Trusted for shopping_list drafts, rejected for food_profile drafts.
    shopping_validation = validate_intent_evidence(
        evidence={
            "intentClarity": "explicit_context_resolved",
            "sourceQuotes": [],
            "resolutionSources": [
                {
                    "kind": "tool_result",
                    "referenceId": "call-snap-1",
                    "entityId": "shop-milk-1",
                    "rowVersion": 3,
                    "fields": ["operations[0].targetId"],
                }
            ],
        },
        current_message="把牛奶改成3盒",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("operations[0].targetId", "shop-milk-1", "entity_id"),),
        trusted_sources=sources,
        draft_type="shopping_list",
    )
    assert "operations[0].targetId" in shopping_validation.verified_fields

    food_validation = validate_intent_evidence(
        evidence={
            "intentClarity": "explicit_context_resolved",
            "sourceQuotes": [],
            "resolutionSources": [
                {
                    "kind": "tool_result",
                    "referenceId": "call-snap-1",
                    "entityId": "shop-milk-1",
                    "rowVersion": 3,
                    "fields": ["targetId"],
                }
            ],
        },
        current_message="收藏牛奶",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("targetId", "shop-milk-1", "entity_id"),),
        trusted_sources=sources,
        draft_type="food_profile",
    )
    assert "resolution_source_untrusted" in food_validation.reason_codes

    # Truncated pendingShopping slice (pendingCount > len(items)) must fail closed.
    truncated = trusted_sources_from_tool_output(
        tool_name="kitchen.read_planning_snapshot",
        tool_call_id="call-snap-truncated",
        family_id="family-ai",
        output={
            "pendingShopping": {
                "pendingCount": 25,
                "items": [
                    {"id": "shop-milk-1", "title": "牛奶", "rowVersion": 3},
                ],
            },
        },
    )
    assert truncated == {}

    # Missing or non-int pendingCount must also fail closed.
    missing_count = trusted_sources_from_tool_output(
        tool_name="kitchen.read_planning_snapshot",
        tool_call_id="call-snap-no-count",
        family_id="family-ai",
        output={
            "pendingShopping": {
                "items": [
                    {"id": "shop-milk-1", "title": "牛奶", "rowVersion": 3},
                ],
            },
        },
    )
    assert missing_count == {}


def test_food_serializer_row_version_is_used_for_tool_provenance() -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="food.read_by_id",
        tool_call_id="call-food-read",
        family_id="family-ai",
        output={
            "item": {
                "id": "food-tomato",
                "name": "番茄小炒",
                "row_version": 7,
                "updated_at": "2026-08-31T10:00:00+00:00",
            }
        },
    )

    assert sources["call-food-read"].entity_versions == {"food-tomato": 7}


def test_current_ui_source_uses_only_server_normalized_subject_ids() -> None:
    sources = trusted_sources_from_current_ui_subject(
        family_id="family-ai",
        subject={
            "source": "food_page",
            "food_id": "food-tomato",
            "ingredient_ids": ["ingredient-tomato"],
            "extra": {"modelRepeatedId": "food-untrusted"},
        },
    )

    source = sources["current-ui-context"]
    assert source.entity_versions == {"food-tomato": None, "ingredient-tomato": None}
    assert "food-untrusted" not in source.entity_versions


def test_successful_artifact_read_copies_only_allowlisted_canonical_facts() -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="workspace.read_artifact",
        tool_call_id="call-artifact-1",
        family_id="family-ai",
        output={
            "artifact": {
                "kind": "draft",
                "id": "ai-draft-shopping",
                "version": 4,
                "payload": {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-0",
                            "action": "create",
                            "payload": {
                                "ingredient_id": "ingredient-tomato",
                                "quantity": 2,
                                "unit": "个",
                                "title": "番茄",
                                "untrustedDocument": {"quantity": 999},
                            },
                        }
                    ],
                    "arbitrarySecret": "must-not-copy",
                },
            }
        },
    )

    source = sources["ai-draft-shopping"]
    assert source.entity_versions == {"ingredient-tomato": 4}
    assert source.entity_values["ingredient-tomato"] == {
        "entity_id": "ingredient-tomato",
        "quantity": 2,
        "unit": "个",
        "text": "番茄",
        "operations[0].payload.quantity": 2,
        "operations[0].payload.unit": "个",
        "operations[0].payload.title": "番茄",
        "operations[0].payload.ingredient_id": "ingredient-tomato",
    }
    assert sources["call-artifact-1"].entity_values == source.entity_values


def test_artifact_facts_keep_concrete_array_paths_for_repeated_entities() -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="workspace.read_artifact",
        tool_call_id="call-artifact-repeat",
        family_id="family-ai",
        output={
            "artifact": {
                "kind": "draft",
                "id": "ai-draft-repeat",
                "version": 2,
                "payload": {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"operationId": "op-0", "action": "create", "payload": {"ingredient_id": "ingredient-tomato", "quantity": 1, "unit": "个"}},
                        {"operationId": "op-1", "action": "create", "payload": {"ingredient_id": "ingredient-tomato", "quantity": 2, "unit": "个"}},
                    ],
                },
            }
        },
    )
    evidence = _evidence(
        clarity="explicit_context_resolved",
        sources=[
            {
                "fields": ["operations[0].payload.quantity", "operations[1].payload.quantity"],
                "kind": "conversation_artifact",
                "referenceId": "ai-draft-repeat",
                "entityId": "ingredient-tomato",
                "rowVersion": 2,
            }
        ],
    )

    validation = validate_intent_evidence(
        evidence=evidence,
        current_message="按之前的两项加入",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("operations[0].payload.quantity", 1, "quantity"),
            CriticalEvidenceRequirement("operations[1].payload.quantity", 2, "quantity"),
        ),
        trusted_sources=sources,
    )

    assert validation.reason_codes == ()
    assert validation.verified_fields == frozenset({"operations[0].payload.quantity", "operations[1].payload.quantity"})


def test_artifact_generic_fact_cannot_prove_a_different_concrete_array_path() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            sources=[
                {
                    "fields": ["items[1].quantity"],
                    "kind": "conversation_artifact",
                    "referenceId": "ai-draft-one-item",
                    "entityId": "ingredient-tomato",
                    "rowVersion": 2,
                }
            ],
        ),
        current_message="按之前的清单加入第二项",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("items[1].quantity", 1, "quantity"),),
        trusted_sources={
            "ai-draft-one-item": TrustedResolutionSource(
                kind="conversation_artifact",
                reference_id="ai-draft-one-item",
                family_id="family-ai",
                entity_versions={"ingredient-tomato": 2},
                entity_values={
                    "ingredient-tomato": {
                        "quantity": 1,
                        "items[0].quantity": 1,
                    }
                },
            )
        },
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset()


def test_artifact_entity_identity_cannot_move_to_a_different_concrete_array_path() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(
            clarity="explicit_context_resolved",
            sources=[
                {
                    "fields": ["items[1].ingredient_id"],
                    "kind": "conversation_artifact",
                    "referenceId": "ai-draft-one-identity",
                    "entityId": "ingredient-tomato",
                    "rowVersion": 2,
                }
            ],
        ),
        current_message="按之前的清单加入第二项",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement(
                "items[1].ingredient_id",
                "ingredient-tomato",
                "entity_id",
            ),
        ),
        trusted_sources={
            "ai-draft-one-identity": TrustedResolutionSource(
                kind="conversation_artifact",
                reference_id="ai-draft-one-identity",
                family_id="family-ai",
                entity_versions={"ingredient-tomato": 2},
                entity_values={
                    "ingredient-tomato": {
                        "entity_id": "ingredient-tomato",
                        "items[0].ingredient_id": "ingredient-tomato",
                    }
                },
            )
        },
    )

    assert validation.reason_codes == ("source_value_unverifiable",)
    assert validation.verified_fields == frozenset()


@pytest.mark.parametrize(
    ("message", "expected_text", "expected_reason"),
    [
        ("买牛奶", "牛", "source_value_mismatch"),
        ("买牛奶", "牛奶", None),
        ("买牛奶和鸡蛋", "牛奶", "source_value_unverifiable"),
        ("买牛奶和牛奶", "牛奶", "source_value_unverifiable"),
    ],
)
def test_text_matcher_requires_one_complete_canonical_mention(
    message: str,
    expected_text: str,
    expected_reason: str | None,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["items[0].title"], "text": message}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("items[0].title", expected_text, "text"),),
        trusted_sources={},
    )

    if expected_reason is None:
        assert validation.reason_codes == ()
        assert validation.verified_values == {"items[0].title": expected_text}
    else:
        assert expected_reason in validation.reason_codes
        assert validation.verified_fields == frozenset()


def test_persisted_validation_record_is_json_safe_for_decimal_expected_values() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["quantity"], "text": "买 1.5 盒"}]),
        current_message="买 1.5 盒",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("quantity", Decimal("1.5"), "quantity"),),
        trusted_sources={},
    )

    record = intent_evidence_validation_record(validation)
    assert json.loads(json.dumps(record, ensure_ascii=False))["verified_values"] == {
        "quantity": "1.5"
    }


def test_server_owned_record_uses_normalized_clarity_not_an_invalid_model_label() -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(clarity="model_says_authorized"),
        current_message="收藏这个",
        family_id="family-ai",
        requirements=(),
        trusted_sources={},
    )

    assert validation.clarity == "inferred"
    assert intent_evidence_validation_record(validation)["clarity"] == "inferred"


@pytest.mark.parametrize(
    ("message", "quote", "expected_action"),
    [
        # Background fact + imperative clause
        ("牛奶喝完了，帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("冰箱里已经没有牛奶了，帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("今天中午吃了1份番茄炒蛋，帮我记一下", "帮我记一下", "meal_log.simple_create"),
        ("晚上刚吃过牛肉面，记一笔", "记一笔", "meal_log.simple_create"),
        ("这周菜还没排，明天晚餐安排番茄炒蛋", "明天晚餐安排番茄炒蛋", "meal_plan.simple_create"),
        # Entity-first / time-first natural speech
        ("西红柿炒蛋收藏一下", "西红柿炒蛋收藏一下", "set_favorite:true"),
        ("把番茄炒蛋加入收藏", "把番茄炒蛋加入收藏", "set_favorite:true"),
        ("西红柿炒蛋取消收藏", "西红柿炒蛋取消收藏", "set_favorite:false"),
        ("番茄炒蛋打5分", "番茄炒蛋打5分", "meal_log.rate_food"),
        ("番茄炒蛋评4.5分", "番茄炒蛋评4.5分", "meal_log.rate_food"),
        ("把番茄炒蛋的评分取消", "把番茄炒蛋的评分取消", "meal_log.rate_food"),
        ("明天晚餐安排番茄炒蛋", "明天晚餐安排番茄炒蛋", "meal_plan.simple_create"),
        ("下周三晚饭安排番茄炒蛋", "下周三晚饭安排番茄炒蛋", "meal_plan.simple_create"),
        ("大后天中午安排番茄炒蛋", "大后天中午安排番茄炒蛋", "meal_plan.simple_create"),
        ("把番茄炒蛋安排到明天晚餐", "把番茄炒蛋安排到明天晚餐", "meal_plan.simple_create"),
        ("牛奶买2盒", "牛奶买2盒", "shopping_list.create"),
        ("牛奶加入待买清单", "牛奶加入待买清单", "shopping_list.create"),
        ("牛奶改成3盒", "牛奶改成3盒", "update"),
        ("把牛奶恢复待买", "把牛奶恢复待买", "set_done:false"),
        # Polite "我想/我想要 + immediate imperative" at clause head without hedge/retrospect
        ("我想买2盒牛奶", "我想买2盒牛奶", "shopping_list.create"),
        ("我想要把番茄炒蛋收藏一下", "我想要把番茄炒蛋收藏一下", "set_favorite:true"),
        ("我想给番茄炒蛋打5分", "我想给番茄炒蛋打5分", "meal_log.rate_food"),
    ],
)
def test_pr2_natural_chinese_explicit_actions_succeed(
    message: str,
    quote: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": quote}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert validation.reason_codes == ()
    assert validation.verified_values == {"action": expected_action}


@pytest.mark.parametrize(
    ("message", "quote", "expected_action"),
    [
        # Choice / hesitant questions
        ("买2盒牛奶还是3盒", "买2盒牛奶", "shopping_list.create"),
        ("收藏番茄炒蛋好不好", "收藏番茄炒蛋", "set_favorite:true"),
        ("明天晚餐安排番茄炒蛋行不行", "明天晚餐安排番茄炒蛋", "meal_plan.simple_create"),
        ("牛奶要买多少", "买", "shopping_list.create"),
        # Condition / hypothesis / deferral
        ("如果明天有空，帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("要是牛奶喝完了的话帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("冰箱没牛奶的话帮我买2盒", "帮我买2盒", "shopping_list.create"),
        ("等回家再买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("看情况安排明天晚餐吃番茄炒蛋", "安排明天晚餐吃番茄炒蛋", "meal_plan.simple_create"),
        ("有空再收藏番茄炒蛋", "收藏番茄炒蛋", "set_favorite:true"),
        # Colon prefix MUST NOT be skipped; meta / quoted / reported speech blocked
        ("备忘：帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("举例：给番茄炒蛋打5分", "给番茄炒蛋打5分", "meal_log.rate_food"),
        ("演示一下，帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("妈妈说帮我买2盒牛奶", "帮我买2盒牛奶", "shopping_list.create"),
        ("朋友微信发消息说收藏番茄炒蛋", "收藏番茄炒蛋", "set_favorite:true"),
        ("「收藏番茄炒蛋」这句话很自然", "收藏番茄炒蛋", "set_favorite:true"),
        ('不要执行"帮我买2盒牛奶"', "帮我买2盒牛奶", "shopping_list.create"),
        # Polite "我想" with retrospect / hedge / contrast MUST fail closed
        ("我本来想买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("我想买2盒牛奶，不过先看看", "我想买2盒牛奶", "shopping_list.create"),
        ("我一直想给番茄炒蛋打5分", "给番茄炒蛋打5分", "meal_log.rate_food"),
        # Full-message polarity conflict / cancellation MUST fail closed even when quote cherry-picks clause 0
        ("帮我买2盒牛奶，算了先别买了", "帮我买2盒牛奶", "shopping_list.create"),
        ("买牛奶，但别买鸡蛋", "买牛奶", "shopping_list.create"),
        ("把番茄炒蛋收藏一下，算了别收藏了", "把番茄炒蛋收藏一下", "set_favorite:true"),
        ("番茄炒蛋打5分，算了别打了", "番茄炒蛋打5分", "meal_log.rate_food"),
        # Entity-first completed aspect MUST fail closed
        ("西红柿炒蛋收藏了", "西红柿炒蛋收藏了", "set_favorite:true"),
        ("番茄炒蛋打5分了", "番茄炒蛋打5分了", "meal_log.rate_food"),
        ("早上牛奶买了2盒", "早上牛奶买了2盒", "shopping_list.create"),
        ("明天晚餐安排番茄炒蛋了", "明天晚餐安排番茄炒蛋了", "meal_plan.simple_create"),
        ("牛奶改成3盒了", "牛奶改成3盒了", "update"),
        # Bogus action quote without an action verb MUST fail closed
        ("牛奶喝完了，帮我买2盒牛奶", "牛奶", "shopping_list.create"),
    ],
)
def test_pr2_red_team_adversarial_explicit_actions_fail_closed(
    message: str,
    quote: str,
    expected_action: str,
) -> None:
    validation = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action"], "text": quote}]),
        current_message=message,
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
        trusted_sources={},
    )

    assert "source_value_unverifiable" in validation.reason_codes
    assert validation.verified_fields == frozenset()


def test_pr2_cross_clause_quantity_unit_smuggling_is_blocked() -> None:
    trusted = {
        "call-resolve": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-resolve",
            family_id="family-ai",
            entity_versions={"ing-milk": 1},
            entity_values={"ing-milk": {"entity_id": "ing-milk", "text": "牛奶"}},
            allowed_draft_types=frozenset({"shopping_list"}),
        )
    }
    # Background clause mentions "2盒牛奶", action clause only asks to buy eggs -> MUST reject smuggling.
    smuggled = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我买鸡蛋"},
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "2盒牛奶"},
            ],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-resolve",
                    "entityId": "ing-milk",
                    "rowVersion": 1,
                }
            ],
        ),
        current_message="冰箱还剩2盒牛奶，帮我买鸡蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
            CriticalEvidenceRequirement("items[0].ingredient_id", "ing-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", Decimal("2"), "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
        draft_type="shopping_list",
    )
    assert "items[0].quantity" not in smuggled.verified_fields
    assert "items[0].unit" not in smuggled.verified_fields

    # Same quantity/unit inside the actual action clause succeeds.
    legit = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我买2盒牛奶"},
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "2盒牛奶"},
            ],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-resolve",
                    "entityId": "ing-milk",
                    "rowVersion": 1,
                }
            ],
        ),
        current_message="牛奶喝完了，帮我买2盒牛奶",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
            CriticalEvidenceRequirement("items[0].ingredient_id", "ing-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", Decimal("2"), "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted,
        draft_type="shopping_list",
    )
    assert legit.reason_codes == ()
    assert legit.verified_values["items[0].quantity"] == Decimal("2")
    assert legit.verified_values["items[0].unit"] == "盒"


def test_pr2_meal_log_anaphoric_background_allowed_while_smuggling_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 7),
    )
    # Allowed: pure anaphoric meal_log imperative referencing immediately preceding meal clause.
    allowed = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我记一下"},
                {"fields": ["date", "mealType", "foods[0].servings"], "text": "今天中午吃了1份番茄炒蛋"},
            ]
        ),
        current_message="今天中午吃了1份番茄炒蛋，帮我记一下",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("date", "2026-12-07", "date"),
            CriticalEvidenceRequirement("mealType", "lunch", "meal_type"),
            CriticalEvidenceRequirement("foods[0].servings", Decimal("1"), "servings"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert allowed.reason_codes == ()
    assert allowed.verified_values["date"] == "2026-12-07"
    assert allowed.verified_values["mealType"] == "lunch"
    assert allowed.verified_values["foods[0].servings"] == Decimal("1")

    # Blocked: preceding clause contains shopping/inventory background ("买了").
    shopping_bg = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我记一下"},
                {"fields": ["date"], "text": "昨天买了牛奶"},
            ]
        ),
        current_message="昨天买了牛奶，帮我记一下",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("date", "2026-12-06", "date"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert "date" not in shopping_bg.verified_fields

    # Blocked: meal_plan must NOT smuggle a date from a preceding background clause.
    plan_smuggle = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "晚餐安排番茄炒蛋"},
                {"fields": ["date"], "text": "昨天吃了排骨"},
            ]
        ),
        current_message="昨天吃了排骨，晚餐安排番茄炒蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_plan.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("date", "2026-12-06", "date"),
        ),
        trusted_sources={},
        draft_type="meal_plan",
    )
    assert "date" not in plan_smuggle.verified_fields


def test_pr2_date_and_meal_type_extensions_and_fail_closed_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-28 is a Monday (ISO weekday 0), crossing year boundary within +30d.
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 28),
    )

    date_cases: list[tuple[str, str | None]] = [
        ("大后天晚餐", "2026-12-31"),
        ("后天晚餐", "2026-12-30"),
        ("今早", "2026-12-28"),
        ("明早", "2026-12-29"),
        ("昨午", "2026-12-27"),
        ("1月5日", "2027-01-05"),  # cross-year within +30d
        ("12月20号", "2026-12-20"),  # within -14d
        ("这周三", "2026-12-30"),
        ("本周日", "2027-01-03"),
        ("下周一", "2027-01-04"),
        ("下周天", "2027-01-10"),
        # Fail-closed boundaries:
        ("8月1日", None),  # outside [-14d, +30d]
        ("1月5-6日", None),  # range
        ("1月5日到6日", None),  # range
        ("2月30日", None),  # invalid calendar date
        ("上周三", None),
        ("下下周三", None),
        ("每周三", None),
        ("这周末", None),
        ("周三", None),  # bare weekday
    ]
    for quote, expected_iso in date_cases:
        validation = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["date"], "text": quote}]),
            current_message=quote,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("date", expected_iso or "2026-12-28", "date"),),
            trusted_sources={},
        )
        if expected_iso is not None:
            assert validation.reason_codes == (), f"Expected {quote} -> {expected_iso}, got {validation}"
            assert validation.verified_values["date"] == expected_iso
        else:
            assert "date" not in validation.verified_fields, f"Expected {quote} to fail closed"

    meal_cases: list[tuple[str, str]] = [
        ("今早", "breakfast"),
        ("明早", "breakfast"),
        ("昨早", "breakfast"),
        ("今午", "lunch"),
        ("明午", "lunch"),
        ("昨午", "lunch"),
    ]
    for quote, expected_meal in meal_cases:
        validation = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["mealType"], "text": quote}]),
            current_message=quote,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("mealType", expected_meal, "meal_type"),),
            trusted_sources={},
        )
        assert validation.reason_codes == (), f"Expected {quote} -> {expected_meal}"
        assert validation.verified_values["mealType"] == expected_meal


def test_pr2_r1_red_team_smuggling_completed_unfulfilled_and_date_hardening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 28),
    )

    # 1. Additional completed-aspect, unfulfilled/negated, modified-想, cancel-tail, and quote attacks
    for message, quote, expected_action in (
        ("番茄炒蛋评4.5分了", "番茄炒蛋评4.5分了", "meal_log.rate_food"),
        ("给番茄炒蛋打了5分", "给番茄炒蛋打了5分", "meal_log.rate_food"),
        ("西红柿炒蛋收藏起来了", "西红柿炒蛋收藏起来了", "set_favorite:true"),
        ("今天午餐记一笔了", "今天午餐记一笔了", "meal_log.simple_create"),
        ("明天晚餐安排番茄炒蛋了！", "明天晚餐安排番茄炒蛋了！", "meal_plan.simple_create"),
        ("昨天在盒马买2盒牛奶花了30元", "买2盒牛奶", "shopping_list.create"),
        ("还没买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("没收藏番茄炒蛋", "收藏番茄炒蛋", "set_favorite:true"),
        ("忘了买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("不太想买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("我有点想买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("我昨天想买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("我想问一下买2盒牛奶", "买2盒牛奶", "shopping_list.create"),
        ("帮我买2盒牛奶，不用了", "帮我买2盒牛奶", "shopping_list.create"),
        ("把牛奶改成3盒，别改了", "把牛奶改成3盒", "update"),
        ("不要执行'帮我买2盒牛奶'", "帮我买2盒牛奶", "shopping_list.create"),
        (f'"{("这是一段超过六十个字的引用内容" * 5)}帮我买2盒牛奶"', "帮我买2盒牛奶", "shopping_list.create"),
    ):
        v = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action"], "text": quote}]),
            current_message=message,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
            trusted_sources={},
        )
        assert v.verified_fields == frozenset(), f"Expected red-team fail-closed for {message!r}, got {v}"

    # 2. Colon, `!`, newline cross-clause smuggling blocked for shopping quantity/unit & meal_plan date
    trusted_milk = {
        "call-resolve": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-resolve",
            family_id="family-ai",
            entity_versions={"ing-milk": 1},
            entity_values={"ing-milk": {"entity_id": "ing-milk", "text": "牛奶"}},
            allowed_draft_types=frozenset({"shopping_list"}),
        )
    }
    for msg in (
        "帮我买1盒鸡蛋，备注：冰箱还剩2盒牛奶",
        "冰箱还剩2盒牛奶！帮我买1盒鸡蛋",
        "冰箱还剩2盒牛奶\n帮我买1盒鸡蛋",
    ):
        smug = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": "帮我买1盒鸡蛋"},
                    {"fields": ["items[0].quantity", "items[0].unit"], "text": "2盒牛奶"},
                ],
                sources=[
                    {
                        "fields": ["items[0].ingredient_id"],
                        "kind": "tool_result",
                        "referenceId": "call-resolve",
                        "entityId": "ing-milk",
                        "rowVersion": 1,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
                CriticalEvidenceRequirement("items[0].ingredient_id", "ing-milk", "entity_id"),
                CriticalEvidenceRequirement("items[0].quantity", Decimal("2"), "quantity"),
                CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            ),
            trusted_sources=trusted_milk,
            draft_type="shopping_list",
        )
        assert "items[0].quantity" not in smug.verified_fields, f"Smuggled qty in {msg!r}"
        assert "items[0].unit" not in smug.verified_fields, f"Smuggled unit in {msg!r}"

    # 3. meal_plan colon-note date smuggling blocked
    plan_colon = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "晚餐安排番茄炒蛋"},
                {"fields": ["date"], "text": "昨天吃了排骨"},
            ]
        ),
        current_message="晚餐安排番茄炒蛋，备忘：昨天吃了排骨",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_plan.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("date", "2026-12-27", "date"),
        ),
        trusted_sources={},
        draft_type="meal_plan",
    )
    assert "date" not in plan_colon.verified_fields

    # 4. meal_log cropped first-char earlier clause smuggling blocked
    meal_crop = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我记一下"},
                {"fields": ["foods[0].servings"], "text": "天吃了2份排骨，今天中午吃了番茄炒蛋，帮我记一下"},
            ]
        ),
        current_message="昨天吃了2份排骨，今天中午吃了番茄炒蛋，帮我记一下",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("foods[0].servings", Decimal("2"), "servings"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert "foods[0].servings" not in meal_crop.verified_fields

    # 5. Cross-clause rating smuggling blocked
    rating_smug = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "今天给鸡蛋汤打5分"},
                {"fields": ["payload.foodEntryRatings[0].rating"], "text": "3分"},
            ]
        ),
        current_message="上次番茄炒蛋已经打3分了，今天给鸡蛋汤打5分",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("3"), "rating"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert "payload.foodEntryRatings[0].rating" not in rating_smug.verified_fields

    # 6. Date range `或`/`或者`/`/` and relative/2-digit year prefixes fail closed
    for bad_date in ("1月5日或6日", "1月5日或者6日", "1月5/6日", "去年12月28日", "明年12月28日", "25年12月30日"):
        v = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["date"], "text": bad_date}]),
            current_message=bad_date,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("date", "2026-12-28", "date"),),
            trusted_sources={},
        )
        assert "date" not in v.verified_fields, f"Expected fail-closed for {bad_date!r}"

    # 7. Minor #5 positive regressions: "评价写错了，把番茄炒蛋的评分取消" & "把2盒牛奶加入待买清单"
    cancel_rating = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": "把番茄炒蛋的评分取消"},
            ]
        ),
        current_message="评价写错了，把番茄炒蛋的评分取消",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", None, "rating"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert cancel_rating.reason_codes == ()

    shopping_pending_list = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action", "items[0].quantity", "items[0].unit"], "text": "把2盒牛奶加入待买清单"},
            ],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-resolve",
                    "entityId": "ing-milk",
                    "rowVersion": 1,
                }
            ],
        ),
        current_message="把2盒牛奶加入待买清单",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
            CriticalEvidenceRequirement("items[0].ingredient_id", "ing-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", Decimal("2"), "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted_milk,
        draft_type="shopping_list",
    )
    assert shopping_pending_list.reason_codes == ()


def test_pr2_round2_scope_a_regressions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard all Round 2 Scope A red-team bypasses and legitimate Chinese regressions."""
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 28),
    )
    trusted_milk = {
        "call-resolve": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-resolve",
            family_id="family-ai",
            entity_versions={"ing-milk": 1, "ing-egg": 1},
            entity_values={
                "ing-milk": {"entity_id": "ing-milk", "text": "牛奶"},
                "ing-egg": {"entity_id": "ing-egg", "text": "鸡蛋"},
            },
        )
    }
    trusted_shop_milk = {
        "call-resolve": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-resolve",
            family_id="family-ai",
            entity_versions={"shop-milk": 1},
            entity_values={"shop-milk": {"entity_id": "shop-milk", "text": "牛奶"}},
        )
    }

    # 1. Blocker: cropped date-substring bypasses MUST fail closed
    cropped_date_cases = [
        ("安排去年12月28日晚餐吃番茄炒蛋", "12月28日", "2026-12-28"),
        ("安排25年12月30日晚餐吃番茄炒蛋", "12月30日", "2026-12-30"),
        ("安排2026年1月5日晚餐吃番茄炒蛋", "1月5日", "2027-01-05"),
        ("安排1月5日或6日晚餐吃番茄炒蛋", "1月5日", "2027-01-05"),
        ("安排1月5日/6日晚餐吃番茄炒蛋", "1月5日", "2027-01-05"),
        ("安排下下周一晚餐吃番茄炒蛋", "下周一", "2027-01-04"),
        ("安排大后天晚餐吃番茄炒蛋", "后天", "2026-12-30"),
    ]
    for msg, cropped_quote, expected_iso in cropped_date_cases:
        v = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": msg},
                    {"fields": ["date"], "text": cropped_quote},
                ]
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_plan.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("date", expected_iso, "date"),
            ),
            trusted_sources={},
            draft_type="meal_plan",
        )
        assert "date" not in v.verified_fields, f"Cropped date bypassed on {msg!r} with {cropped_quote!r}"

    # 2. Important #1a: legitimate exclamation/period shopping quotes MUST succeed
    for msg, quote_text in (
        ("帮我买2盒牛奶！", "帮我买2盒牛奶！"),
        ("冰箱空了，帮我买2盒牛奶！", "帮我买2盒牛奶！"),
        ("冰箱空了，帮我买2盒牛奶。", "帮我买2盒牛奶。"),
    ):
        ok = validate_intent_evidence(
            evidence=_evidence(
                quotes=[{"fields": ["action", "items[0].quantity", "items[0].unit"], "text": quote_text}],
                sources=[
                    {
                        "fields": ["items[0].ingredient_id"],
                        "kind": "tool_result",
                        "referenceId": "call-resolve",
                        "entityId": "ing-milk",
                        "rowVersion": 1,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
                CriticalEvidenceRequirement("items[0].ingredient_id", "ing-milk", "entity_id"),
                CriticalEvidenceRequirement("items[0].quantity", Decimal("2"), "quantity"),
                CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
            ),
            trusted_sources=trusted_milk,
            draft_type="shopping_list",
        )
        assert ok.reason_codes == (), f"Expected pass for {msg!r}, got {ok.reason_codes}"

    # 3. Important #1b: polite "我想..." referencing yesterday's meal/rating MUST succeed
    want_yesterday_meal = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", "date", "mealType", "foods[0].servings"], "text": "我想记录昨天晚餐吃了1份番茄炒蛋"}]
        ),
        current_message="我想记录昨天晚餐吃了1份番茄炒蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("date", "2026-12-27", "date"),
            CriticalEvidenceRequirement("mealType", "dinner", "meal_type"),
            CriticalEvidenceRequirement("foods[0].servings", Decimal("1"), "servings"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert want_yesterday_meal.reason_codes == ()

    want_yesterday_rating = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": "我想给昨天吃的番茄炒蛋打5分"}]
        ),
        current_message="我想给昨天吃的番茄炒蛋打5分",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("5"), "rating"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert want_yesterday_rating.reason_codes == ()

    # 4. Important #2a: space & `然后` cross-clause smuggling MUST fail closed
    space_update = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["operations[0].action"], "text": "牛奶数量改成3盒"},
                {"fields": ["operations[0].payload.quantity", "operations[0].payload.unit"], "text": "2盒牛奶"},
            ],
            sources=[
                {
                    "fields": ["operations[0].targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-resolve",
                    "entityId": "shop-milk",
                    "rowVersion": 1,
                }
            ],
        ),
        current_message="冰箱还剩2盒牛奶 牛奶数量改成3盒",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("operations[0].action", "update", "explicit_action"),
            CriticalEvidenceRequirement("operations[0].targetId", "shop-milk", "entity_id"),
            CriticalEvidenceRequirement("operations[0].payload.quantity", Decimal("2"), "quantity"),
            CriticalEvidenceRequirement("operations[0].payload.unit", "盒", "unit"),
        ),
        trusted_sources=trusted_shop_milk,
        draft_type="shopping_list",
    )
    assert space_update.reason_codes != ()

    ranhou_smug = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我买1盒鸡蛋"},
                {"fields": ["items[0].quantity", "items[0].unit"], "text": "2盒牛奶"},
            ],
            sources=[
                {
                    "fields": ["items[0].ingredient_id"],
                    "kind": "tool_result",
                    "referenceId": "call-resolve",
                    "entityId": "ing-milk",
                    "rowVersion": 1,
                }
            ],
        ),
        current_message="冰箱还剩2盒牛奶然后帮我买1盒鸡蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "shopping_list.create", "explicit_action"),
            CriticalEvidenceRequirement("items[0].ingredient_id", "ing-milk", "entity_id"),
            CriticalEvidenceRequirement("items[0].quantity", Decimal("2"), "quantity"),
            CriticalEvidenceRequirement("items[0].unit", "盒", "unit"),
        ),
        trusted_sources=trusted_milk,
        draft_type="shopping_list",
    )
    assert "items[0].quantity" not in ranhou_smug.verified_fields

    space_plan = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "明天晚餐把番茄炒蛋安排到计划"},
                {"fields": ["date"], "text": "昨天"},
            ]
        ),
        current_message="昨天吃了排骨 明天晚餐把番茄炒蛋安排到计划",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_plan.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("date", "2026-12-27", "date"),
        ),
        trusted_sources={},
        draft_type="meal_plan",
    )
    assert space_plan.reason_codes != ()

    space_rating = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "今天给鸡蛋汤打5分"},
                {"fields": ["payload.foodEntryRatings[0].rating"], "text": "3分"},
            ]
        ),
        current_message="上次番茄炒蛋打3分 今天给鸡蛋汤打5分",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("3"), "rating"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert space_rating.reason_codes != ()

    # 5. Important #2b: "评价3分" & "打底用了3分钟" must not turn clause 0 into a rating action clause
    for msg in (
        "给番茄炒蛋评价3分太低了，今天给鸡蛋汤打5分",
        "给番茄炒蛋打底用了3分钟，今天给鸡蛋汤打5分",
    ):
        v = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": "今天给鸡蛋汤打5分"},
                    {"fields": ["payload.foodEntryRatings[0].rating"], "text": "3分"},
                ]
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
                CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("3"), "rating"),
            ),
            trusted_sources={},
            draft_type="meal_log",
        )
        assert "payload.foodEntryRatings[0].rating" not in v.verified_fields, f"Rating smuggled in {msg!r}"

    # 6. Important #3: completed "收藏好了", cancel tail "别评了", corner brackets "『...』", negated & habitual statements
    rejected_statements = [
        ("番茄炒蛋收藏好了", "set_favorite:true"),
        ("番茄炒蛋打5分，别评了", "meal_log.rate_food"),
        ("『收藏番茄炒蛋』", "set_favorite:true"),
        ("没给番茄炒蛋打5分", "meal_log.rate_food"),
        ("番茄炒蛋没打5分", "meal_log.rate_food"),
        ("不给番茄炒蛋打5分", "meal_log.rate_food"),
        ("没把牛奶改成3盒", "update"),
        ("平时买2盒牛奶就够喝", "shopping_list.create"),
    ]
    for msg, expected_action in rejected_statements:
        v = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
            trusted_sources={},
        )
        assert v.reason_codes != (), f"Expected fail-closed rejection for {msg!r} ({expected_action})"


def test_meal_plan_follow_up_phrases_accept_imperatives_and_reject_completed_or_questions() -> None:
    today_iso = today_for_family("family-ai").isoformat()
    trusted_food = trusted_sources_from_tool_output(
        tool_name="food.search",
        tool_call_id="call-food-pasta",
        output={
            "items": [
                {
                    "id": "food-pasta",
                    "name": "空刻意面",
                    "rowVersion": 3,
                }
            ]
        },
        family_id="family-ai",
    )
    accepted_messages = (
        ("还要加到今天的晚餐安排里", "还要加到今天的晚餐安排里", "今天", "晚餐"),
        ("把空刻意面放到今晚菜单", "把空刻意面放到今晚菜单", "今晚", "今晚"),
        ("空刻意面加到今天晚餐安排里", "空刻意面加到今天晚餐安排里", "今天", "晚餐"),
    )
    for msg, action_quote, date_quote, meal_quote in accepted_messages:
        validation = validate_intent_evidence(
            evidence=_evidence(
                clarity="explicit_context_resolved",
                quotes=[
                    {"fields": ["operations[0].action"], "text": action_quote},
                    {"fields": ["operations[0].payload.date"], "text": date_quote},
                    {"fields": ["operations[0].payload.mealType"], "text": meal_quote},
                ],
                sources=[
                    {
                        "fields": ["operations[0].payload.foodId"],
                        "kind": "tool_result",
                        "referenceId": "call-food-pasta",
                        "entityId": "food-pasta",
                        "rowVersion": 3,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("operations[0].action", "meal_plan.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("operations[0].payload.date", today_iso, "date"),
                CriticalEvidenceRequirement("operations[0].payload.mealType", "dinner", "meal_type"),
                CriticalEvidenceRequirement("operations[0].payload.foodId", "food-pasta", "entity_id"),
            ),
            trusted_sources=trusted_food,
            draft_type="meal_plan",
        )
        assert validation.reason_codes == (), f"Expected auto-exec acceptance for {msg!r}, got {validation.reason_codes}"

    rejected_messages = (
        "空刻意面加到今晚安排里了",
        "昨天加到今天的安排里了",
        "还要加到今天的晚餐安排里吗？",
        "不要加到今天的晚餐安排里",
    )
    for msg in rejected_messages:
        validation = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["operations[0].action"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("operations[0].action", "meal_plan.simple_create", "explicit_action"),
            ),
            trusted_sources=trusted_food,
            draft_type="meal_plan",
        )
        assert validation.reason_codes != (), f"Expected fail-closed rejection for {msg!r}"


def test_inventory_intake_artifact_extracts_path_scoped_item_target_id() -> None:
    sources = trusted_sources_from_tool_output(
        tool_name="workspace.read_artifact",
        tool_call_id="call-read-intake",
        output={
            "artifact": {
                "kind": "draft",
                "id": "ai-draft-intake-1",
                "version": 1,
                "draftType": "inventory_intake",
                "payload": {
                    "draftType": "inventory_intake",
                    "items": [
                        {
                            "lineId": "line-1",
                            "targetKind": "food",
                            "targetId": "food-pasta",
                            "title": "空刻意面",
                            "enteredQuantity": 5,
                            "enteredUnit": "份",
                        }
                    ],
                },
            }
        },
        family_id="family-ai",
    )
    assert "ai-draft-intake-1" in sources
    trusted = sources["ai-draft-intake-1"]
    assert trusted.entity_versions.get("food-pasta") == 1
    assert trusted.entity_values["food-pasta"]["items[0].targetId"] == "food-pasta"
    assert "items[1].targetId" not in trusted.entity_values["food-pasta"]


def test_pr2_localized_unverifiable_and_contradiction_fail_closed() -> None:
    trusted_food = {
        "call-food": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-food",
            family_id="family-ai",
            entity_versions={"food-1": 2, "food-2": 1},
            entity_values={
                "food-1": {"entity_id": "food-1", "text": "番茄炒蛋"},
                "food-2": {"entity_id": "food-2", "text": "可乐鸡翅"},
            },
        )
    }

    # Mixed quote + resolution source for targetId: quote alone is _UNVERIFIABLE for entity_id,
    # but trusted resolution source verifies it -> no stray source_value_unverifiable error.
    ok = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", "payload.favorite", "targetId"], "text": "收藏番茄炒蛋"}],
            sources=[
                {
                    "fields": ["targetId", "payload.favorite"],
                    "kind": "tool_result",
                    "referenceId": "call-food",
                    "entityId": "food-1",
                    "rowVersion": 2,
                }
            ],
        ),
        current_message="收藏番茄炒蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-1", "entity_id"),
            CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
        ),
        trusted_sources=trusted_food,
        draft_type="food_profile",
    )
    assert ok.reason_codes == ()
    assert ok.verified_fields == frozenset({"action", "targetId", "payload.favorite"})

    # Contradictory evidence on the same field MUST stay fail-closed (source_value_mismatch).
    contradictory_source = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", "payload.favorite"], "text": "收藏番茄炒蛋"}],
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food",
                    "entityId": "food-1",
                    "rowVersion": 2,
                },
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food",
                    "entityId": "food-2",
                    "rowVersion": 1,
                },
            ],
        ),
        current_message="收藏番茄炒蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-1", "entity_id"),
            CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
        ),
        trusted_sources=trusted_food,
        draft_type="food_profile",
    )
    assert "source_value_mismatch" in contradictory_source.reason_codes

    # Global quote mismatch stays fail-closed even when another quote verifies the field.
    bad_quote = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action", "payload.favorite"], "text": "收藏番茄炒蛋"},
                {"fields": ["action"], "text": "不存在的引用"},
            ],
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food",
                    "entityId": "food-1",
                    "rowVersion": 2,
                }
            ],
        ),
        current_message="收藏番茄炒蛋",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-1", "entity_id"),
            CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
        ),
        trusted_sources=trusted_food,
        draft_type="food_profile",
    )
    assert "source_quote_mismatch" in bad_quote.reason_codes


def test_pr2_camel_snake_field_alias_normalization_and_defaulted_fail_closed() -> None:
    trusted_milk = {
        "call-resolve": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-resolve",
            family_id="family-ai",
            entity_versions={"ing-milk": 1},
            entity_values={"ing-milk": {"entity_id": "ing-milk", "text": "牛奶"}},
            allowed_draft_types=frozenset({"shopping_list"}),
        )
    }
    requirements = (
        CriticalEvidenceRequirement("operations[0].action", "create", "explicit_action"),
        CriticalEvidenceRequirement("operations[0].payload.ingredient_id", "ing-milk", "entity_id"),
        CriticalEvidenceRequirement("operations[0].payload.quantity", Decimal("2"), "quantity"),
        CriticalEvidenceRequirement("operations[0].payload.unit", "盒", "unit"),
    )

    ok = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {
                    "fields": [
                        "operations[0].action",
                        "operations[0].payload.quantity",
                        "operations[0].payload.unit",
                    ],
                    "text": "把 2 盒牛奶加进购物清单里吧",
                }
            ],
            sources=[
                {
                    "fields": ["operations[0].payload.ingredientId"],
                    "kind": "tool_result",
                    "referenceId": "call-resolve",
                    "entityId": "ing-milk",
                    "rowVersion": 1,
                }
            ],
        ),
        current_message="把 2 盒牛奶加进购物清单里吧",
        family_id="family-ai",
        requirements=requirements,
        trusted_sources=trusted_milk,
        draft_type="shopping_list",
    )
    assert ok.reason_codes == ()
    assert ok.verified_fields == {req.field for req in requirements}

    # Declaring camelCase ingredientId in defaultedFields MUST fail closed on ingredient_id.
    defaulted = validate_intent_evidence(
        evidence={
            **_evidence(
                quotes=[
                    {
                        "fields": [
                            "operations[0].action",
                            "operations[0].payload.quantity",
                            "operations[0].payload.unit",
                        ],
                        "text": "把 2 盒牛奶加进购物清单里吧",
                    }
                ],
                sources=[
                    {
                        "fields": ["operations[0].payload.ingredientId"],
                        "kind": "tool_result",
                        "referenceId": "call-resolve",
                        "entityId": "ing-milk",
                        "rowVersion": 1,
                    }
                ],
            ),
            "defaultedFields": ["operations[0].payload.ingredientId"],
        },
        current_message="把 2 盒牛奶加进购物清单里吧",
        family_id="family-ai",
        requirements=requirements,
        trusted_sources=trusted_milk,
        draft_type="shopping_list",
    )
    assert "critical_default_used" in defaulted.reason_codes


def test_pr2_scoped_recent_meal_temporal_and_natural_verbs_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 11),
    )

    trusted_food = {
        "call-food": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-food",
            family_id="family-ai",
            entity_versions={"food-egg": 1},
            entity_values={"food-egg": {"entity_id": "food-egg", "text": "番茄炒蛋"}},
        )
    }
    trusted_meal = {
        "call-meal": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-meal",
            family_id="family-ai",
            entity_versions={"meal-1": 1, "entry-1": 1},
            entity_values={
                "meal-1": {"entity_id": "meal-1", "text": "番茄炒蛋"},
                "entry-1": {"entity_id": "entry-1", "text": "番茄炒蛋"},
            },
        )
    }

    # 1. meal_log.simple_create with "刚刚吃" / "录入"
    for msg, expected_meal_type in (
        ("帮我记录今天中午刚刚吃的番茄炒蛋 1 份", "lunch"),
        ("帮我录入今天晚餐番茄炒蛋 1 份", "dinner"),
    ):
        v = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {
                        "fields": ["action", "payload.date", "payload.mealType", "payload.foods[0].servings"],
                        "text": msg,
                    }
                ],
                sources=[
                    {
                        "fields": ["payload.foods[0].foodId"],
                        "kind": "tool_result",
                        "referenceId": "call-food",
                        "entityId": "food-egg",
                        "rowVersion": 1,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("payload.date", "2026-12-11", "date"),
                CriticalEvidenceRequirement("payload.mealType", expected_meal_type, "meal_type"),
                CriticalEvidenceRequirement("payload.foods[0].foodId", "food-egg", "entity_id"),
                CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),
            ),
            trusted_sources=trusted_food,
            draft_type="meal_log",
        )
        assert v.reason_codes == (), f"Expected pass for {msg!r}, got {v.reason_codes}"

    # 2. meal_log.rate_food with "刚才那顿"
    rating_v = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": "给刚才那顿番茄炒蛋打 4.5 分"}],
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-meal",
                    "entityId": "meal-1",
                    "rowVersion": 1,
                },
                {
                    "fields": ["payload.foodEntryRatings[0].id"],
                    "kind": "tool_result",
                    "referenceId": "call-meal",
                    "entityId": "entry-1",
                    "rowVersion": 1,
                },
            ],
        ),
        current_message="给刚才那顿番茄炒蛋打 4.5 分",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "meal-1", "entity_id"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].id", "entry-1", "entity_id"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
        ),
        trusted_sources=trusted_meal,
        draft_type="meal_log",
    )
    assert rating_v.reason_codes == ()

    # 3. meal_plan.simple_create natural verbs ("给", "加进")
    for msg in ("给明天晚餐安排番茄炒蛋", "把番茄炒蛋加进明晚菜单里吧"):
        plan_v = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {
                        "fields": ["operations[0].action", "operations[0].payload.date", "operations[0].payload.mealType"],
                        "text": msg,
                    }
                ],
                sources=[
                    {
                        "fields": ["operations[0].payload.foodId"],
                        "kind": "tool_result",
                        "referenceId": "call-food",
                        "entityId": "food-egg",
                        "rowVersion": 1,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("operations[0].action", "meal_plan.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("operations[0].payload.date", "2026-12-12", "date"),
                CriticalEvidenceRequirement("operations[0].payload.mealType", "dinner", "meal_type"),
                CriticalEvidenceRequirement("operations[0].payload.foodId", "food-egg", "entity_id"),
            ),
            trusted_sources=trusted_food,
            draft_type="meal_plan",
        )
        assert plan_v.reason_codes == (), f"Expected pass for {msg!r}, got {plan_v.reason_codes}"

    # 4. Fail-closed boundary assertions: action-modifying 刚才/刚刚, non-meal 刚才, completed aspect, questions, negations
    for msg, expected_action in (
        ("刚才记录今天午餐吃了番茄炒蛋 1 份", "meal_log.simple_create"),
        ("我刚才给番茄炒蛋打了 4.5 分", "meal_log.rate_food"),
        ("刚才收藏番茄炒蛋", "set_favorite:true"),
        ("刚才想记录今天中午吃的番茄炒蛋 1 份", "meal_log.simple_create"),
        ("把 2 盒牛奶加进购物清单里了", "shopping_list.create"),
        ("把番茄炒蛋加进明晚菜单里了", "meal_plan.simple_create"),
        ("帮我录入今天晚餐番茄炒蛋 1 份了", "meal_log.simple_create"),
        ("把今天中午吃的番茄炒蛋 1 份记进餐食记录里了", "meal_log.simple_create"),
        ("把今天中午吃的番茄炒蛋 1 份录入餐食记录里了", "meal_log.simple_create"),
        ("给今天中午吃的番茄炒蛋 1 份记到餐食记录里了", "meal_log.simple_create"),
        ("今天中午刚刚吃的番茄炒蛋 1 份，记到餐食记录里了", "meal_log.simple_create"),
        ("给孩子安排的明天晚餐番茄炒蛋很好吃", "meal_plan.simple_create"),
        ("给明天晚餐安排好了番茄炒蛋", "meal_plan.simple_create"),
        ("能不能把 2 盒牛奶加进购物清单里吧", "shopping_list.create"),
        ("不要把 2 盒牛奶加进购物清单", "shopping_list.create"),
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("action", expected_action, "explicit_action"),),
            trusted_sources={},
        )
        assert denied.verified_fields == frozenset(), f"Expected fail-closed for {msg!r}, got {denied}"

    # 5. Missing explicit servings stays unverifiable (never fabricates implicit default 1).
    no_servings = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["payload.foods[0].servings"], "text": "帮我记录今天中午刚刚吃的番茄炒蛋"}]
        ),
        current_message="帮我记录今天中午刚刚吃的番茄炒蛋",
        family_id="family-ai",
        requirements=(CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert "payload.foods[0].servings" not in no_servings.verified_fields


def test_pr6_meal_log_natural_phrases_and_verified_meta_entity_names(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 11),
    )
    trusted_egg = {
        "call-food": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-food",
            family_id="family-ai",
            entity_versions={"food-egg": 1},
            entity_values={"food-egg": {"entity_id": "food-egg", "text": "番茄炒蛋"}},
        )
    }
    trusted_dumpling = {
        "call-dumpling": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-dumpling",
            family_id="family-ai",
            entity_versions={"food-dumpling": 6, "food-bare-test": 1},
            entity_values={
                "food-dumpling": {"entity_id": "food-dumpling", "text": "测试装牛肉水饺"},
                "food-bare-test": {"entity_id": "food-bare-test", "text": "测试"},
            },
        )
    }

    # 1. meal_log.simple_create with "记一餐" / "记一顿" + "刚才<餐别>吃" (including human_input resume combined message)
    for msg, expected_meal_type, action_quote, ctx_quote in (
        (
            "我刚才中午吃了 1 份番茄炒蛋，帮我记一餐",
            "lunch",
            "帮我记一餐",
            "我刚才中午吃了 1 份番茄炒蛋",
        ),
        (
            "我刚才中午吃了 1 份番茄炒蛋，帮我记一餐\n记录并同步，把原安排标记为未吃",
            "lunch",
            "帮我记一餐",
            "我刚才中午吃了 1 份番茄炒蛋",
        ),
        (
            "这是我刚才加餐吃的1份番茄炒蛋，帮我记一餐加餐",
            "snack",
            "帮我记一餐加餐",
            "刚才加餐吃的1份番茄炒蛋",
        ),
        (
            "帮我记一顿今天晚餐的番茄炒蛋 1 份",
            "dinner",
            "帮我记一顿今天晚餐的番茄炒蛋 1 份",
            "帮我记一顿今天晚餐的番茄炒蛋 1 份",
        ),
    ):
        v = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": action_quote},
                    {
                        "fields": ["payload.date", "payload.mealType", "payload.foods[0].servings"],
                        "text": ctx_quote,
                    },
                ],
                sources=[
                    {
                        "fields": ["payload.foods[0].foodId"],
                        "kind": "tool_result",
                        "referenceId": "call-food",
                        "entityId": "food-egg",
                        "rowVersion": 1,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("payload.date", "2026-12-11", "date"),
                CriticalEvidenceRequirement("payload.mealType", expected_meal_type, "meal_type"),
                CriticalEvidenceRequirement("payload.foods[0].foodId", "food-egg", "entity_id"),
                CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),
            ),
            trusted_sources=trusted_egg,
            draft_type="meal_log",
        )
        assert v.reason_codes == (), f"Expected pass for {msg!r}, got {v.reason_codes}"

    # 2. Fail-closed boundary for past-tense "记一餐/记一顿" and conflicting multi-meal sentences
    for msg in (
        "我已经记一餐了",
        "刚才记了一顿午饭",
        "昨天吃了番茄炒蛋，刚才想起来帮我记一餐",
        "别记一餐了",
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),),
            trusted_sources=trusted_egg,
            draft_type="meal_log",
        )
        assert denied.verified_fields == frozenset(), f"Expected fail-closed for {msg!r}, got {denied}"

    # Multi-meal conflicting sentences must still fail closed on date/mealType/servings
    multi_conflict = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我记一餐"},
                {"fields": ["payload.date", "payload.mealType", "payload.foods[0].servings"], "text": "昨天中午吃了 1 份"},
            ]
        ),
        current_message="昨天中午吃了 1 份，帮我记一餐；今天晚餐吃了 2 份，也帮我记一餐",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("payload.date", "2026-12-10", "date"),
            CriticalEvidenceRequirement("payload.mealType", "lunch", "meal_type"),
            CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),
        ),
        trusted_sources=trusted_egg,
        draft_type="meal_log",
    )
    assert "payload.date" not in multi_conflict.verified_fields
    assert "payload.mealType" not in multi_conflict.verified_fields
    assert "payload.foods[0].servings" not in multi_conflict.verified_fields

    # 3. Verified DB entity names containing meta words ("测试装牛肉水饺") pass ONLY for grounded target entities
    fav_v = validate_intent_evidence(
        evidence=_evidence(
            quotes=[{"fields": ["action", "payload.favorite"], "text": "加入收藏"}],
            sources=[
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-dumpling",
                    "entityId": "food-dumpling",
                    "rowVersion": 6,
                }
            ],
        ),
        current_message="帮我把测试装牛肉水饺加入收藏",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "food-dumpling", "entity_id"),
            CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
        ),
        trusted_sources=trusted_dumpling,
        draft_type="food_profile",
    )
    assert fav_v.reason_codes == (), f"Expected pass for 测试装牛肉水饺 favorite, got {fav_v.reason_codes}"

    plan_v = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {
                    "fields": ["operations[0].action", "operations[0].payload.date", "operations[0].payload.mealType"],
                    "text": "加入明天晚餐的餐食安排",
                }
            ],
            sources=[
                {
                    "fields": ["operations[0].payload.foodId"],
                    "kind": "tool_result",
                    "referenceId": "call-dumpling",
                    "entityId": "food-dumpling",
                    "rowVersion": 6,
                }
            ],
        ),
        current_message="把测试装牛肉水饺加入明天晚餐的餐食安排",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("operations[0].action", "meal_plan.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("operations[0].payload.date", "2026-12-12", "date"),
            CriticalEvidenceRequirement("operations[0].payload.mealType", "dinner", "meal_type"),
            CriticalEvidenceRequirement("operations[0].payload.foodId", "food-dumpling", "entity_id"),
        ),
        trusted_sources=trusted_dumpling,
        draft_type="meal_plan",
    )
    assert plan_v.reason_codes == (), f"Expected pass for 测试装牛肉水饺 meal_plan, got {plan_v.reason_codes}"

    # 4. Adversarial meta/reported-speech/bare-keyword/cross-family MUST remain fail-closed!
    for msg, target_id, fam_for_source in (
        ("帮我测试一下把测试装牛肉水饺加入收藏", "food-dumpling", "family-ai"),
        ("把「测试装牛肉水饺」加入收藏", "food-dumpling", "family-ai"),
        ("妈妈说把测试装牛肉水饺加入收藏", "food-dumpling", "family-ai"),
        ("帮我测试一下把番茄炒蛋加入收藏", "food-egg", "family-ai"),
        ("帮我把测试加入收藏", "food-bare-test", "family-ai"),
        ("帮我把测试装牛肉水饺加入收藏", "food-dumpling", "family-other"),
    ):
        scoped_sources = {
            "call-src": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-src",
                family_id=fam_for_source,
                entity_versions={"food-dumpling": 6, "food-egg": 1, "food-bare-test": 1},
                entity_values={
                    "food-dumpling": {"entity_id": "food-dumpling", "text": "测试装牛肉水饺"},
                    "food-egg": {"entity_id": "food-egg", "text": "番茄炒蛋"},
                    "food-bare-test": {"entity_id": "food-bare-test", "text": "测试"},
                },
            )
        }
        denied = validate_intent_evidence(
            evidence=_evidence(
                quotes=[{"fields": ["action", "payload.favorite"], "text": "加入收藏"}],
                sources=[
                    {
                        "fields": ["targetId"],
                        "kind": "tool_result",
                        "referenceId": "call-src",
                        "entityId": target_id,
                    }
                ],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
                CriticalEvidenceRequirement("targetId", target_id, "entity_id"),
                CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
            ),
            trusted_sources=scoped_sources,
            draft_type="food_profile",
        )
        assert "action" not in denied.verified_fields, f"Expected action fail-closed for {msg!r}, got {denied}"


def test_pr6_r1_audit_fail_closed_regressions(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 11),
    )
    trusted_foods = {
        "call-food": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-food",
            family_id="family-ai",
            entity_versions={
                "food-egg": 1,
                "food-test-once": 1,
                "food-mom": 1,
                "user-xm": None,
                "user-xh": None,
            },
            entity_values={
                "food-egg": {"entity_id": "food-egg", "text": "番茄炒蛋"},
                "food-test-once": {"entity_id": "food-test-once", "text": "测试一下"},
                "food-mom": {"entity_id": "food-mom", "text": "妈妈说的水饺"},
                "user-xm": {"entity_id": "user-xm", "text": "小明"},
                "user-xh": {"entity_id": "user-xh", "text": "小红"},
            },
        )
    }

    # 1. Short cancel / refusal human_input answers MUST fail closed!
    for reply in ("取消", "不记了", "不用记了", "不要", "不用", "放弃", "不是这餐"):
        msg = f"我刚才中午吃了 1 份番茄炒蛋，帮我记一餐\n{reply}"
        denied = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": "帮我记一餐"},
                    {"fields": ["payload.date", "payload.mealType", "payload.foods[0].servings"], "text": "我刚才中午吃了 1 份番茄炒蛋"},
                ],
                sources=[{"fields": ["payload.foods[0].foodId"], "kind": "tool_result", "referenceId": "call-food", "entityId": "food-egg"}],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("payload.date", "2026-12-11", "date"),
                CriticalEvidenceRequirement("payload.mealType", "lunch", "meal_type"),
                CriticalEvidenceRequirement("payload.foods[0].foodId", "food-egg", "entity_id"),
                CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),
            ),
            trusted_sources=trusted_foods,
            draft_type="meal_log",
        )
        assert "action" not in denied.verified_fields, f"Expected cancel fail-closed for {reply!r}, got {denied}"

    for reply in ("取消", "不打了", "不用打了", "都不打", "不要", "不用", "放弃", "不是这顿"):
        msg = f"给今天晚餐那顿记录打 4.5 分\n{reply}"
        denied = validate_intent_evidence(
            evidence=_evidence(
                quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": "给今天晚餐那顿记录打 4.5 分"}]
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
                CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
            ),
            trusted_sources={},
            draft_type="meal_log",
        )
        assert "action" not in denied.verified_fields, f"Expected rating cancel fail-closed for {reply!r}, got {denied}"

    # 2. Non-contiguous multi-meal commands MUST NOT smuggle participants or drop the second meal!
    smuggled_participant = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "帮我记一餐"},
                {"fields": ["payload.date", "payload.mealType", "payload.foods[0].servings"], "text": "今天中午我和小明吃了1份番茄炒蛋"},
            ],
            sources=[
                {"fields": ["payload.foods[0].foodId"], "kind": "tool_result", "referenceId": "call-food", "entityId": "food-egg"},
                {"fields": ["payload.participantUserIds[0]"], "kind": "tool_result", "referenceId": "call-food", "entityId": "user-xh"},
            ],
        ),
        current_message="今天中午我和小明吃了1份番茄炒蛋，帮我记一餐；今天中午我和小红吃了1份牛肉面，帮我记一餐",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
            CriticalEvidenceRequirement("payload.date", "2026-12-11", "date"),
            CriticalEvidenceRequirement("payload.mealType", "lunch", "meal_type"),
            CriticalEvidenceRequirement("payload.foods[0].foodId", "food-egg", "entity_id"),
            CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),
            CriticalEvidenceRequirement("payload.participantUserIds[0]", "user-xh", "entity_id"),
        ),
        trusted_sources=trusted_foods,
        draft_type="meal_log",
    )
    assert "payload.date" not in smuggled_participant.verified_fields
    assert "payload.participantUserIds[0]" not in smuggled_participant.verified_fields

    # 3. Historical / non-meal 刚才 / 没吃 in prev_clause MUST fail closed!
    for msg, ctx_quote, expected_meal in (
        ("我刚才翻相册看到上次午饭吃的1份番茄炒蛋，帮我记一餐", "我刚才翻相册看到上次午饭吃的1份番茄炒蛋", "lunch"),
        ("我刚才翻到以前午饭吃的1份番茄炒蛋，帮我记一餐", "我刚才翻到以前午饭吃的1份番茄炒蛋", "lunch"),
        ("我刚才点外卖的晚餐1份番茄炒蛋，帮我记一餐", "我刚才点外卖的晚餐1份番茄炒蛋", "dinner"),
        ("我刚才没吃午饭1份番茄炒蛋，帮我记一餐", "我刚才没吃午饭1份番茄炒蛋", "lunch"),
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": "帮我记一餐"},
                    {"fields": ["payload.date", "payload.mealType", "payload.foods[0].servings"], "text": ctx_quote},
                ],
                sources=[{"fields": ["payload.foods[0].foodId"], "kind": "tool_result", "referenceId": "call-food", "entityId": "food-egg"}],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),
                CriticalEvidenceRequirement("payload.date", "2026-12-11", "date"),
                CriticalEvidenceRequirement("payload.mealType", expected_meal, "meal_type"),
                CriticalEvidenceRequirement("payload.foods[0].foodId", "food-egg", "entity_id"),
                CriticalEvidenceRequirement("payload.foods[0].servings", Decimal("1"), "servings"),
            ),
            trusted_sources=trusted_foods,
            draft_type="meal_log",
        )
        assert "payload.date" not in denied.verified_fields, f"Expected date fail-closed for {msg!r}, got {denied}"

    # 4. Non-meal compound words (记餐费/记餐补) and subject-first completed aspect MUST fail closed!
    for msg in (
        "今天中午吃了1份番茄炒蛋花了25元，帮我记餐费",
        "今天中午吃了1份番茄炒蛋，帮我记餐补",
        "我今天中午记一餐1份番茄炒蛋了",
        "我今天中午记一顿1份番茄炒蛋了",
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(CriticalEvidenceRequirement("action", "meal_log.simple_create", "explicit_action"),),
            trusted_sources=trusted_foods,
            draft_type="meal_log",
        )
        assert "action" not in denied.verified_fields, f"Expected action fail-closed for {msg!r}, got {denied}"

    # 5. Entity named "测试一下" or containing reported-speech stems MUST NOT unmask meta/reported talk!
    for msg, entity_id in (
        ("帮我测试一下加入收藏", "food-test-once"),
        ("妈妈说的水饺帮我加入收藏", "food-mom"),
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(
                quotes=[{"fields": ["action", "payload.favorite"], "text": "加入收藏"}],
                sources=[{"fields": ["targetId"], "kind": "tool_result", "referenceId": "call-food", "entityId": entity_id}],
            ),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "set_favorite:true", "explicit_action"),
                CriticalEvidenceRequirement("targetId", entity_id, "entity_id"),
                CriticalEvidenceRequirement("payload.favorite", True, "boolean_direction"),
            ),
            trusted_sources=trusted_foods,
            draft_type="food_profile",
        )
        assert "action" not in denied.verified_fields, f"Expected meta/reported fail-closed for {msg!r}, got {denied}"


def test_pr7_rating_verb_gei_after_resume_and_safety_guards() -> None:
    trusted_meal = {
        "call-meal": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-meal",
            family_id="family-ai",
            entity_values={
                "meal-1": {"text": "昨天晚餐", "rowVersion": 6},
                "mf-1": {"text": "测试装牛肉水饺", "rowVersion": 6},
                "mf-2": {"text": "白味噌豆腐汤", "rowVersion": 6},
            },
            entity_versions={"meal-1": 6, "mf-1": 6, "mf-2": 6},
        )
    }
    requirements = (
        CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
        CriticalEvidenceRequirement("targetId", "meal-1", "entity_id"),
        CriticalEvidenceRequirement("payload.foodEntryRatings[0].id", "mf-1", "entity_id"),
        CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
        CriticalEvidenceRequirement("payload.foodEntryRatings[1].id", "mf-2", "entity_id"),
        CriticalEvidenceRequirement("payload.foodEntryRatings[1].rating", Decimal("4.5"), "rating"),
    )

    # 1. Live TC-20 exact combined message: initial request + human.request_input answer using "给 4.5 分".
    ok = validate_intent_evidence(
        evidence=_evidence(
            quotes=[
                {"fields": ["action"], "text": "给昨天晚餐那顿记录打 4.5 分"},
                {
                    "fields": ["payload.foodEntryRatings[0].rating", "payload.foodEntryRatings[1].rating"],
                    "text": "两道菜都给 4.5 分",
                },
            ],
            sources=[
                {"fields": ["targetId"], "kind": "tool_result", "referenceId": "call-meal", "entityId": "meal-1", "rowVersion": 6},
                {"fields": ["payload.foodEntryRatings[0].id"], "kind": "tool_result", "referenceId": "call-meal", "entityId": "mf-1", "rowVersion": 6},
                {"fields": ["payload.foodEntryRatings[1].id"], "kind": "tool_result", "referenceId": "call-meal", "entityId": "mf-2", "rowVersion": 6},
            ],
        ),
        current_message="给昨天晚餐那顿记录打 4.5 分\n两道菜都给 4.5 分",
        family_id="family-ai",
        requirements=requirements,
        trusted_sources=trusted_meal,
        draft_type="meal_log",
    )
    assert ok.reason_codes == ()
    assert ok.verified_fields == {req.field for req in requirements}

    # 2. Standalone natural rating phrases using "给 X 分" and "打分 X 分" verify both action and rating.
    for msg in ("番茄炒蛋给 4.5 分", "两道菜都给 4.5 分", "给番茄炒蛋给 4.5 分", "给 4.5 分吧", "给番茄炒蛋打分 4.5 分", "打分 4.5 分"):
        passed = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
                CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
            ),
            trusted_sources=trusted_meal,
            draft_type="meal_log",
        )
        assert passed.reason_codes == (), f"Expected pass for {msg!r}, got {passed}"

    # 3a. Completed aspect, negation, and refusal MUST fail closed on action.
    for msg in (
        "两道菜都给了 4.5 分",
        "两道菜都给 4.5 分了",
        "两道菜都给 4.5 分过",
        "给 4.5 分了吧",
        "不要给 4.5 分",
        "不给 4.5 分",
        "别给 4.5 分",
        "没给 4.5 分",
        "两道菜都不给 4.5 分",
        "白味噌豆腐汤别给 4.5 分",
        "两道菜都给 4.5 分，别给了",
        "两道菜都给 4.5 分\n算了都不给",
        "两道菜都给 4.5 分，不给",
        "两道菜都给 4.5 分，不给吧",
        "两道菜都给 4.5 分，那不给",
        "两道菜都给 4.5 分，别给吧",
        "给昨天晚餐打 4.5 分\n不给吧",
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
                CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
            ),
            trusted_sources=trusted_meal,
            draft_type="meal_log",
        )
        assert "action" not in denied.verified_fields, f"Expected action fail-closed for {msg!r}, got {denied}"

    # 3b. Non-rating tokens (分钟/分钱/分熟/分糖/分饱/分辣/分装/分成/分之/分享) MUST fail closed on BOTH action and rating
    #     even when expected_rating matches the literal number in the text.
    for msg, expected_rating in (
        ("给 5 分钟", Decimal("5")),
        ("给我 5 分钟", Decimal("5")),
        ("给 5 分钱", Decimal("5")),
        ("给 5 分享", Decimal("5")),
        ("牛排给 5 分熟", Decimal("5")),
        ("冰美式给 5 分冰", Decimal("5")),
        ("奶茶给 3 分糖", Decimal("3")),
        ("奶茶给 3 分甜", Decimal("3")),
        ("晚餐给 3 分饱", Decimal("3")),
        ("给 3 分辣", Decimal("3")),
        ("给 3 分多钟", Decimal("3")),
        ("番茄炒蛋给 3 分成两份", Decimal("3")),
        ("给 1 分半钟", Decimal("1")),
        ("给 1 分之 2", Decimal("1")),
        ("给 2 分装", Decimal("2")),
    ):
        denied = validate_intent_evidence(
            evidence=_evidence(quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": msg}]),
            current_message=msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
                CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", expected_rating, "rating"),
            ),
            trusted_sources=trusted_meal,
            draft_type="meal_log",
        )
        assert "action" not in denied.verified_fields, f"Expected action fail-closed for {msg!r}, got {denied}"
        assert "payload.foodEntryRatings[0].rating" not in denied.verified_fields, (
            f"Expected rating fail-closed for {msg!r}, got {denied}"
        )

    # 4. Negated second clause (别/无需/放弃/停止/取消) MUST NOT leak rating into action_indices, and cross-verb
    #    partial refusals MUST fail closed on full_message polarity as well.
    for full_msg, action_quote, rating_quote, expected_rating in (
        ("给昨天晚餐打 4.5 分，别给豆腐汤给 3 分", "给昨天晚餐打 4.5 分", "别给豆腐汤给 3 分", Decimal("3")),
        ("给昨天晚餐打 4.5 分，无需给豆腐汤给 3 分", "给昨天晚餐打 4.5 分", "无需给豆腐汤给 3 分", Decimal("3")),
        ("给昨天晚餐打 4.5 分，放弃给豆腐汤给 3 分", "给昨天晚餐打 4.5 分", "放弃给豆腐汤给 3 分", Decimal("3")),
        ("给昨天晚餐打 4.5 分，停止给豆腐汤给 3 分", "给昨天晚餐打 4.5 分", "停止给豆腐汤给 3 分", Decimal("3")),
        ("给昨天晚餐打 4.5 分，取消给豆腐汤给 3 分", "给昨天晚餐打 4.5 分", "取消给豆腐汤给 3 分", Decimal("3")),
        ("给昨天晚餐那顿记录打 4.5 分\n白味噌豆腐汤别给 4.5 分", "给昨天晚餐那顿记录打 4.5 分", "给昨天晚餐那顿记录打 4.5 分", Decimal("4.5")),
        ("给昨天晚餐那顿记录打 4.5 分\n白味噌豆腐汤不给 4.5 分", "给昨天晚餐那顿记录打 4.5 分", "给昨天晚餐那顿记录打 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分\n白味噌豆腐汤别打 4.5 分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分，但豆腐汤别给4.5分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分\n白味噌豆腐汤别给分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分\n白味噌豆腐汤不给分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分，别给分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("给昨天晚餐那顿记录打 4.5 分\n白味噌豆腐汤别给分", "给昨天晚餐那顿记录打 4.5 分", "给昨天晚餐那顿记录打 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分\n别给白味噌豆腐汤 4.5 分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分\n不给白味噌豆腐汤 4.5 分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("两道菜都给 4.5 分\n不要给豆腐汤 3 分", "两道菜都给 4.5 分", "两道菜都给 4.5 分", Decimal("4.5")),
        ("牛排给 5 分熟，昨天晚餐的番茄炒蛋打 4 分", "昨天晚餐的番茄炒蛋打 4 分", "牛排给 5 分熟", Decimal("5")),
    ):
        denied_multi = validate_intent_evidence(
            evidence=_evidence(
                quotes=[
                    {"fields": ["action"], "text": action_quote},
                    {"fields": ["payload.foodEntryRatings[0].rating"], "text": rating_quote},
                ]
            ),
            current_message=full_msg,
            family_id="family-ai",
            requirements=(
                CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
                CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", expected_rating, "rating"),
            ),
            trusted_sources=trusted_meal,
            draft_type="meal_log",
        )
        assert not ({"action", "payload.foodEntryRatings[0].rating"} <= denied_multi.verified_fields), (
            f"Expected multi-clause fail-closed for {full_msg!r}, got {denied_multi}"
        )

    # 5. Cancellation with leading "给..." MUST still work (not broken by "给" in _RATING_ACTION_PATTERN).
    cancel_ok = validate_intent_evidence(
        evidence=_evidence(quotes=[{"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": "给番茄炒蛋取消评分"}]),
        current_message="给番茄炒蛋取消评分",
        family_id="family-ai",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", None, "rating"),
        ),
        trusted_sources=trusted_meal,
        draft_type="meal_log",
    )
    assert cancel_ok.reason_codes == ()
    assert cancel_ok.verified_fields == {"action", "payload.foodEntryRatings[0].rating"}
