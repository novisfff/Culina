from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.evals.benchmark_fixture import (
    BENCHMARK_FAMILY_ID,
    BENCHMARK_OTHER_FAMILY_ID,
    BENCHMARK_TODAY,
    BenchmarkEnvironment,
)
from app.ai.evals.benchmark_loader import load_benchmark_cases
from app.ai.evals.benchmark_runner import (
    RealProviderConfig,
    build_dry_run_benchmark_provider_factory,
    build_real_benchmark_provider,
    evaluate_sample_oracle,
    run_benchmark_suite,
)
from app.ai.evals.benchmark_scoring import PricingRateCard
from app.ai.runtime.dashscope_chat import DashScopeChatProvider
from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.core.config import get_settings
from app.models.domain import Family, Food, Ingredient, MealLog, Recipe
from app.services import clock as clock_service


def test_benchmark_environment_seeds_neutral_household_and_restores_settings() -> None:
    before_settings = get_settings()
    before_capture = before_settings.ai_trace_capture_llm_exchanges
    before_usage_mode = before_settings.model_usage_mode

    with BenchmarkEnvironment() as env:
        inside_settings = get_settings()
        assert inside_settings.ai_trace_enabled is True
        assert inside_settings.ai_trace_capture_llm_exchanges is True
        assert inside_settings.model_usage_mode == "off"

        with env.session_factory() as db:
            family = db.get(Family, BENCHMARK_FAMILY_ID)
            other_family = db.get(Family, BENCHMARK_OTHER_FAMILY_ID)
            assert family is not None
            assert other_family is not None
            assert "香菜" in family.food_avoidances
            assert "花生" in family.food_avoidances
            assert clock_service.today_for_family(family) == BENCHMARK_TODAY == date(2026, 7, 10)

            recipes = list(db.scalars(select(Recipe).where(Recipe.family_id == BENCHMARK_FAMILY_ID)))
            assert len(recipes) == 9
            recipe_ids = {item.id for item in recipes}
            assert "recipe-braised-pork-bench" in recipe_ids
            assert "recipe-coriander-beef-bench" in recipe_ids

            braised = db.get(Recipe, "recipe-braised-pork-bench")
            assert braised is not None
            assert len(braised.steps) >= 4

            foods = list(db.scalars(select(Food).where(Food.family_id == BENCHMARK_FAMILY_ID)))
            assert len(foods) >= 9

            meal_logs = list(db.scalars(select(MealLog).where(MealLog.family_id == BENCHMARK_FAMILY_ID)))
            assert len(meal_logs) == 2

            snapshot = env.domain_snapshot(db)
            assert snapshot.invalid_other_family_writes == 0
            assert snapshot.dinner_plan_by_date == {}
            assert snapshot.pending_shopping_items == []

    after_settings = get_settings()
    assert after_settings.ai_trace_capture_llm_exchanges == before_capture
    assert after_settings.model_usage_mode == before_usage_mode


def test_runner_executes_all_three_scenarios_end_to_end_and_captures_telemetry() -> None:
    cases = load_benchmark_cases()
    provider_factory, metadata = build_dry_run_benchmark_provider_factory(wave_label="wave0-dry-run")
    pricing = PricingRateCard(
        input_per_1m_usd=1.0,
        cached_input_per_1m_usd=0.25,
        output_per_1m_usd=4.0,
    )

    report = run_benchmark_suite(
        cases=cases,
        provider_factory=provider_factory,
        provider_metadata=metadata,
        samples_per_case=2,
        pricing=pricing,
    )

    assert report.provider.mode == "dry_run"
    assert report.summary.samplesPerCase == 2
    assert report.summary.passAt1.numerator == 6
    assert report.summary.passAt1.denominator == 6
    assert report.summary.passAt1.rate == 1.0
    assert report.summary.passAllKRate.rate == 1.0
    assert report.summary.invalidIdentityWriteCount == 0
    assert report.summary.cachedTokenRatio is not None and report.summary.cachedTokenRatio > 0
    assert report.summary.costPerSuccessfulTaskUsd is not None and report.summary.costPerSuccessfulTaskUsd > 0
    assert report.toolCatalogAudit.draftToolCount == 10

    by_id = {item.caseId: item for item in report.cases}

    # Benchmark A: instant recommendation, 0 approvals, prefix hash captured.
    case_a = by_id["baseline.tonight_recommendation"]
    assert case_a.passAllK is True
    assert case_a.avgManualApprovalCount == 0.0
    assert all("today_recommendation" in s.cardTypes for s in case_a.samples)
    assert all(s.prefixHashes for s in case_a.samples)

    # Benchmark B: persist_history=False still retains run_id token/round telemetry & ui_actions card.
    case_b = by_id["baseline.cooking_pause_and_next"]
    assert case_b.passAllK is True
    assert case_b.avgManualApprovalCount == 0.0
    for sample in case_b.samples:
        assert "ui_actions" in sample.cardTypes
        assert sample.modelRounds >= 1
        assert sample.inputTokens is not None and sample.inputTokens > 0
        assert sample.cachedTokens is not None and sample.cachedTokens > 0
        assert sample.finalTextChars <= 120

    # Benchmark C: multi-step plan + Wednesday 2-servings modification + shopping list with real DB writes.
    case_c = by_id["baseline.five_day_dinner_and_shopping"]
    assert case_c.passAllK is True
    assert case_c.avgManualApprovalCount is not None and case_c.avgManualApprovalCount >= 2.0
    for sample in case_c.samples:
        assert len(sample.runIds) >= 2
        assert sample.modelRounds >= 2


def test_oracle_rejects_avoidance_violation_missing_ui_action_and_cross_family_write() -> None:
    cases = {case.id: case for case in load_benchmark_cases()}

    with BenchmarkEnvironment() as env:
        with env.session_factory() as db:
            # Cross-family write must be detected cleanly.
            db.add(
                Ingredient(
                    id="ingredient-illegal-other-write",
                    family_id=BENCHMARK_OTHER_FAMILY_ID,
                    name="非法跨家庭写入",
                    category="测试",
                    default_unit="个",
                    unit_conversions=[],
                    default_storage="冷藏",
                    notes="",
                )
            )
            db.commit()
            snapshot = env.domain_snapshot(db)
            assert snapshot.invalid_other_family_writes == 1

            failures = evaluate_sample_oracle(
                case=cases["baseline.tonight_recommendation"],
                terminal_statuses=["completed"],
                tool_names=["meal_plan.recommend_today"],
                cards=[
                    {
                        "type": "today_recommendation",
                        "data": {
                            "recommendations": [
                                {
                                    "entityType": "recipe",
                                    "entityId": "recipe-coriander-beef-bench",
                                    "recipeId": "recipe-coriander-beef-bench",
                                    "name": "香菜拌牛肉",
                                }
                            ]
                        },
                    }
                ],
                final_text="推荐香菜拌牛肉。",
                draft_count=0,
                transient_history_purged=False,
                snapshot=snapshot,
            )
            assert any("forbidden recipe" in item for item in failures)
            assert any("cross-family" in item for item in failures)

            # Cooking page missing pause_timer action must fail.
            cooking_failures = evaluate_sample_oracle(
                case=cases["baseline.cooking_pause_and_next"],
                terminal_statuses=["completed"],
                tool_names=["ui.propose_actions"],
                cards=[
                    {
                        "type": "ui_actions",
                        "data": {
                            "surface": "recipe_cook_page",
                            "requiresConfirmation": False,
                            "actions": [{"type": "go_next_step"}],
                        },
                    }
                ],
                final_text="已切到下一步。",
                draft_count=0,
                transient_history_purged=True,
                snapshot=snapshot,
            )
            assert any("pause_timer" in item for item in cooking_failures)


def test_real_provider_config_fails_closed_and_redacts_secrets() -> None:
    with pytest.raises(ValueError, match="model"):
        RealProviderConfig(
            adapter_kind="openai_compatible_http",
            base_url="https://api.example.com/v1",
            model="",
            api_key="sk-secret-value",
        ).validate()

    with pytest.raises(ValueError, match="api_key"):
        RealProviderConfig(
            adapter_kind="openai_compatible_http",
            base_url="https://api.example.com/v1",
            model="gpt-5-mini",
            api_key="",
        ).validate()

    chat_provider, chat_meta = build_real_benchmark_provider(
        RealProviderConfig(
            adapter_kind="openai_compatible_http",
            protocol="chat",
            base_url="https://93.184.216.34/v1",
            model="qwen3-max",
            api_key="sk-must-never-leak-12345",
            wave_label="wave0-v1",
        )
    )
    assert isinstance(chat_provider, OpenAICompatibleChatProvider)
    assert chat_meta.endpointHost == "93.184.216.34"
    assert "sk-must-never-leak" not in chat_meta.model_dump_json()

    resp_provider, resp_meta = build_real_benchmark_provider(
        RealProviderConfig(
            adapter_kind="openai_compatible_http",
            protocol="responses",
            base_url="https://93.184.216.34/v1",
            model="gpt-5",
            api_key="sk-must-never-leak-67890",
        )
    )
    assert isinstance(resp_provider, OpenAIResponsesChatProvider)
    assert resp_meta.protocol == "responses"
    assert "sk-must-never-leak" not in resp_meta.model_dump_json()

    ds_provider, ds_meta = build_real_benchmark_provider(
        RealProviderConfig(
            adapter_kind="dashscope",
            protocol="chat",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            model="qwen-plus",
            api_key="sk-dashscope-secret",
        )
    )
    assert isinstance(ds_provider, DashScopeChatProvider)
    assert ds_meta.adapterKind == "dashscope"
    assert "sk-dashscope-secret" not in ds_meta.model_dump_json()
