from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.ai.evals.benchmark_loader import (
    DEFAULT_BENCHMARK_CASES_PATH,
    collect_tool_catalog_audit,
    load_benchmark_cases,
)
from app.ai.evals.benchmark_models import (
    BENCHMARK_CASE_IDS,
    HarnessBenchmarkCase,
)
from app.ai.evals.loader import load_eval_cases
from app.ai.tools.registry import build_workspace_tool_registry


CORE_CASES_PATH = Path(__file__).parent / "cases" / "core.jsonl"
V2_BASELINE_CASES_PATH = Path(__file__).parent / "cases" / "v2_baseline.jsonl"

FORBIDDEN_PRODUCTION_MARKERS = (
    "sk-",
    "api_key",
    "Bearer ",
    "mysql://",
    "http://",
    "https://",
)


def test_v2_baseline_dataset_covers_canonical_three_scenarios() -> None:
    cases = load_benchmark_cases(V2_BASELINE_CASES_PATH)
    assert [case.id for case in cases] == list(BENCHMARK_CASE_IDS)
    assert DEFAULT_BENCHMARK_CASES_PATH.resolve() == V2_BASELINE_CASES_PATH.resolve()

    by_id = {case.id: case for case in cases}

    tonight = by_id["baseline.tonight_recommendation"]
    assert tonight.quickTask == "today_recommendation"
    assert tonight.persistHistory is True
    assert len(tonight.steps) == 1
    assert "today_recommendation" in tonight.expectations.expectedCardTypes
    assert tonight.expectations.forbidDraftCreation is True
    assert "recipe-coriander-beef-bench" in tonight.expectations.forbiddenRecipeIds

    cooking = by_id["baseline.cooking_pause_and_next"]
    assert cooking.quickTask == "cooking_assistant"
    assert cooking.persistHistory is False
    assert cooking.subject.get("source") == "recipe_cook_page"
    assert cooking.subject.get("recipe_id") == "recipe-braised-pork-bench"
    extra = cooking.subject.get("extra")
    assert isinstance(extra, dict)
    assert extra.get("surface") == "recipe_cook_page"
    assert extra.get("cookSessionId") == "cook-session-bench-1"
    assert "ui_actions" in cooking.expectations.expectedCardTypes
    assert set(cooking.expectations.requiredUiActionTypes) == {"pause_timer", "go_next_step"}
    assert cooking.expectations.maxFinalTextChars == 120

    five_day = by_id["baseline.five_day_dinner_and_shopping"]
    assert five_day.persistHistory is True
    assert len(five_day.steps) == 3
    assert five_day.steps[0].kind == "user_message"
    assert five_day.steps[1].kind == "steer_or_followup"
    assert five_day.steps[2].kind == "user_message"
    assert five_day.expectations.requiredPlanDates == [
        "2026-07-13",
        "2026-07-14",
        "2026-07-15",
        "2026-07-16",
        "2026-07-17",
    ]
    assert five_day.expectations.requiredPlanMealType == "dinner"
    assert five_day.expectations.minPendingShoppingItems >= 1
    assert "2026-07-15" in five_day.expectations.requiredPlanNoteMatches
    assert "recipe-coriander-beef-bench" in five_day.expectations.forbiddenRecipeIds


def test_v2_baseline_dataset_is_family_neutral_and_secret_free() -> None:
    raw = V2_BASELINE_CASES_PATH.read_text(encoding="utf-8")
    for marker in FORBIDDEN_PRODUCTION_MARKERS:
        assert marker not in raw


def test_benchmark_loader_rejects_duplicate_ids_and_unknown_fields(tmp_path: Path) -> None:
    first_case = load_benchmark_cases(V2_BASELINE_CASES_PATH)[0]

    duplicate_path = tmp_path / "dup.jsonl"
    row = first_case.model_dump_json()
    duplicate_path.write_text(f"{row}\n{row}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate benchmark case id"):
        load_benchmark_cases(duplicate_path)

    payload = json.loads(row)
    payload["unexpectedExtraField"] = True
    with pytest.raises(ValidationError):
        HarnessBenchmarkCase.model_validate(payload)


def test_tool_catalog_audit_reports_live_tool_and_draft_schema_sizes() -> None:
    audit = collect_tool_catalog_audit()
    assert audit.totalToolCount >= 30
    assert audit.draftToolCount == 10
    assert audit.totalSchemaChars > audit.draftSchemaChars > 0
    # PR 3 expanded aggregate catalog budget (<= 56,000 across all 10 draft tools) after eliminating
    # opaque `payload -> {"type": "object"}` collapsing and adding Chinese descriptions across all fields.
    assert audit.draftSchemaChars <= 56000
    assert audit.estimatedTotalSchemaTokens >= audit.estimatedDraftSchemaTokens > 0
    assert len(audit.largestTools) >= 5
    assert all(item.schemaChars > 0 for item in audit.largestTools)
    # Largest tools must be sorted descending by serialized schema chars.
    sizes = [item.schemaChars for item in audit.largestTools]
    assert sizes == sorted(sizes, reverse=True)


def test_core_skill_eval_dataset_remains_unaffected() -> None:
    core_cases = load_eval_cases(CORE_CASES_PATH)
    benchmark_ids = {case.id for case in load_benchmark_cases(V2_BASELINE_CASES_PATH)}
    assert len(core_cases) >= 48
    assert not ({case.id for case in core_cases} & benchmark_ids)


def test_v2_baseline_referenced_tools_exist_in_live_registry() -> None:
    known_tools = {definition.name for definition in build_workspace_tool_registry().list()}
    for case in load_benchmark_cases(V2_BASELINE_CASES_PATH):
        exp = case.expectations
        referenced = set(exp.requiredToolsAny) | set(exp.requiredToolsAll) | set(exp.forbiddenTools)
        unknown = sorted(referenced - known_tools)
        assert not unknown, f"{case.id} references unknown tools: {unknown}"
