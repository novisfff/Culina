from __future__ import annotations

import json
from pathlib import Path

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
