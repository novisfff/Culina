from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.ai.evals.benchmark_models import (
    HarnessBenchmarkCase,
    HarnessBenchmarkReport,
    ToolCatalogAudit,
    ToolSchemaSizeItem,
)
from app.ai.tools.registry import ToolRegistry, build_workspace_tool_registry


DEFAULT_BENCHMARK_CASES_PATH = (
    Path(__file__).resolve().parents[3] / "tests" / "ai_evals" / "cases" / "v2_baseline.jsonl"
)


def _load_jsonl_rows(path: Path) -> list[dict]:
    rows: list[dict] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{line_number}: expected JSON object")
        rows.append(row)
    return rows


def load_benchmark_cases(path: Path = DEFAULT_BENCHMARK_CASES_PATH) -> list[HarnessBenchmarkCase]:
    cases: list[HarnessBenchmarkCase] = []
    seen_ids: set[str] = set()
    for row in _load_jsonl_rows(path):
        case = HarnessBenchmarkCase.model_validate(row)
        if case.id in seen_ids:
            raise ValueError(f"duplicate benchmark case id: {case.id}")
        seen_ids.add(case.id)
        cases.append(case)
    if not cases:
        raise ValueError(f"no benchmark cases found in {path}")
    return cases


def load_benchmark_report(path: Path) -> HarnessBenchmarkReport:
    return HarnessBenchmarkReport.model_validate_json(path.read_text(encoding="utf-8"))


def _estimate_tokens(chars: int) -> int:
    if chars <= 0:
        return 0
    return (chars + 3) // 4


def collect_tool_catalog_audit(
    registry: ToolRegistry | None = None,
    *,
    top_n: int = 10,
) -> ToolCatalogAudit:
    resolved_registry = registry if registry is not None else build_workspace_tool_registry()
    definitions = resolved_registry.list()

    items: list[ToolSchemaSizeItem] = []
    total_chars = 0
    draft_chars = 0
    draft_count = 0
    read_count = 0
    control_count = 0

    for definition in definitions:
        serialized = json.dumps(
            {
                "name": definition.name,
                "description": definition.description,
                "input_schema": definition.input_schema,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        chars = len(serialized)
        total_chars += chars
        if definition.side_effect == "draft":
            draft_count += 1
            draft_chars += chars
        elif definition.side_effect == "read":
            read_count += 1
        elif definition.side_effect == "control":
            control_count += 1
        items.append(
            ToolSchemaSizeItem(
                name=definition.name,
                sideEffect=definition.side_effect,
                schemaChars=chars,
                estimatedTokens=_estimate_tokens(chars),
            )
        )

    items.sort(key=lambda item: (-item.schemaChars, item.name))
    return ToolCatalogAudit(
        totalToolCount=len(definitions),
        draftToolCount=draft_count,
        readToolCount=read_count,
        controlToolCount=control_count,
        totalSchemaChars=total_chars,
        draftSchemaChars=draft_chars,
        estimatedTotalSchemaTokens=_estimate_tokens(total_chars),
        estimatedDraftSchemaTokens=_estimate_tokens(draft_chars),
        largestTools=items[: max(1, top_n)],
    )


def compare_tool_prefix_strategies(
    *,
    registry: ToolRegistry | None = None,
) -> dict[str, Any]:
    """Compare per-skill lazy tool loading vs. all-static tool prefix footprint (Spec §5.2)."""
    from unittest.mock import MagicMock

    from app.ai.skills.base import SkillContext
    from app.ai.skills.registry import build_workspace_skill_registry
    from app.ai.skills.scripts import SkillScriptExecutor
    from app.ai.workflows.orchestrator.profiles import MAIN_WORKSPACE_PROFILE

    tool_registry = registry if registry is not None else build_workspace_tool_registry()
    skill_registry = build_workspace_skill_registry()
    base_names = set(MAIN_WORKSPACE_PROFILE.capability_policy.base_tools)

    # Collect every workspace tool definition AND every skill script tool
    # definition so prefix sizes match the exact provider-visible tool catalog.
    definitions_by_name: dict[str, Any] = {tool.name: tool for tool in tool_registry.list()}
    dummy_context = SkillContext(
        db=MagicMock(),
        family_id="benchmark-family",
        user_id="benchmark-user",
        conversation_id="benchmark-conversation",
        run_id="benchmark-run",
        conversation=[],
        current_message="",
        tool_executor=MagicMock(),
    )
    script_names_by_skill: dict[str, set[str]] = {}
    for skill_key in MAIN_WORKSPACE_PROFILE.capability_policy.allowed_skill_keys:
        skill = skill_registry.get(skill_key)
        script_catalog = getattr(skill, "script_catalog", None)
        if script_catalog is None:
            script_names_by_skill[skill_key] = set()
            continue
        script_defs = SkillScriptExecutor(script_catalog, dummy_context).tool_definitions()
        script_names_by_skill[skill_key] = {definition.name for definition in script_defs}
        for definition in script_defs:
            definitions_by_name[definition.name] = definition

    def _measure(tool_names: set[str]) -> dict[str, int]:
        total_chars = 0
        for name in sorted(tool_names):
            definition = definitions_by_name[name]
            total_chars += len(
                json.dumps(
                    {
                        "name": definition.name,
                        "description": definition.description,
                        "input_schema": definition.input_schema,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        return {
            "toolCount": len(tool_names),
            "schemaChars": total_chars,
            "estimatedTokens": _estimate_tokens(total_chars),
        }

    all_workspace_names = set(definitions_by_name.keys())
    base_only = _measure(base_names)
    all_static = _measure(all_workspace_names)

    per_skill: dict[str, dict[str, int]] = {}
    for skill_key in MAIN_WORKSPACE_PROFILE.capability_policy.allowed_skill_keys:
        manifest = skill_registry.get(skill_key).manifest
        per_skill[skill_key] = _measure(base_names | set(manifest.tools) | script_names_by_skill.get(skill_key, set()))

    avg_single_chars = (
        round(sum(entry["schemaChars"] for entry in per_skill.values()) / len(per_skill))
        if per_skill
        else base_only["schemaChars"]
    )
    max_single_chars = max((entry["schemaChars"] for entry in per_skill.values()), default=base_only["schemaChars"])
    composite_plan_shopping = _measure(
        base_names
        | set(skill_registry.get("meal_plan").manifest.tools)
        | script_names_by_skill.get("meal_plan", set())
        | set(skill_registry.get("shopping_list").manifest.tools)
        | script_names_by_skill.get("shopping_list", set())
    )
    cold_start_savings_pct = (
        round((1.0 - base_only["schemaChars"] / all_static["schemaChars"]) * 100.0, 2)
        if all_static["schemaChars"] > 0
        else 0.0
    )
    single_skill_savings_pct = (
        round((1.0 - avg_single_chars / all_static["schemaChars"]) * 100.0, 2)
        if all_static["schemaChars"] > 0
        else 0.0
    )
    return {
        "defaultStrategy": "per_skill_lazy_canonical",
        "baseOnly": base_only,
        "perSkillAverage": {
            "schemaChars": avg_single_chars,
            "estimatedTokens": _estimate_tokens(avg_single_chars),
        },
        "perSkillMax": {
            "schemaChars": max_single_chars,
            "estimatedTokens": _estimate_tokens(max_single_chars),
        },
        "twoSkillPlanAndShopping": composite_plan_shopping,
        "allStatic": all_static,
        "coldStartSavingsPct": cold_start_savings_pct,
        "singleSkillAvgSavingsPct": single_skill_savings_pct,
        "perSkill": per_skill,
    }
