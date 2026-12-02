from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Literal

from app.ai.evals.benchmark_models import (
    BenchmarkProviderMetadata,
    CaseComparisonDelta,
    HarnessBenchmarkCase,
    HarnessBenchmarkCaseSummary,
    HarnessBenchmarkDiff,
    HarnessBenchmarkReport,
    HarnessBenchmarkSample,
    HarnessBenchmarkSummaryMetrics,
    MetricDelta,
    ToolCatalogAudit,
)
from app.ai.evals.scoring import build_rate


@dataclass(frozen=True, slots=True)
class PricingRateCard:
    input_per_1m_usd: float | None = None
    cached_input_per_1m_usd: float | None = None
    output_per_1m_usd: float | None = None

    def is_complete(self) -> bool:
        return self.input_per_1m_usd is not None and self.output_per_1m_usd is not None

    def estimate_cost_usd(
        self,
        *,
        input_tokens: int | None,
        cached_tokens: int | None,
        output_tokens: int | None,
    ) -> float | None:
        if not self.is_complete():
            return None
        if input_tokens is None or output_tokens is None:
            return None
        assert self.input_per_1m_usd is not None
        assert self.output_per_1m_usd is not None
        total_input = max(0, int(input_tokens))
        cached = max(0, min(int(cached_tokens or 0), total_input))
        uncached = total_input - cached
        cached_rate = (
            self.cached_input_per_1m_usd
            if self.cached_input_per_1m_usd is not None
            else self.input_per_1m_usd
        )
        usd = (
            uncached * self.input_per_1m_usd
            + cached * cached_rate
            + max(0, int(output_tokens)) * self.output_per_1m_usd
        ) / 1_000_000.0
        return round(usd, 6)


def compute_percentile_ms(values: Sequence[int | float], percentile: float) -> float | None:
    if not values:
        return None
    if not 0 <= percentile <= 100:
        raise ValueError(f"percentile must be within [0, 100], got {percentile}")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (percentile / 100.0) * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(ordered[lower], 2)
    weight = rank - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * weight, 2)


def _mean_or_none(values: Sequence[int | float]) -> float | None:
    if not values:
        return None
    return round(sum(float(v) for v in values) / len(values), 4)


def compute_cached_token_ratio(samples: Sequence[HarnessBenchmarkSample]) -> float | None:
    total_input = 0
    total_cached = 0
    for sample in samples:
        if sample.inputTokens is None or sample.inputTokens <= 0:
            continue
        if sample.cachedTokens is None:
            continue
        total_input += sample.inputTokens
        total_cached += max(0, min(sample.cachedTokens, sample.inputTokens))
    if total_input == 0:
        return None
    return round(total_cached / total_input, 4)


def _cost_per_successful_task(samples: Sequence[HarnessBenchmarkSample]) -> float | None:
    if not samples:
        return None
    passed_count = sum(1 for sample in samples if sample.passed)
    if passed_count == 0:
        return None
    if any(sample.estimatedCostUsd is None for sample in samples):
        return None
    total_cost = sum(float(sample.estimatedCostUsd or 0.0) for sample in samples)
    return round(total_cost / passed_count, 6)


def _enrich_sample_cost(
    sample: HarnessBenchmarkSample,
    pricing: PricingRateCard | None,
) -> HarnessBenchmarkSample:
    if pricing is None or not pricing.is_complete():
        return sample
    computed = pricing.estimate_cost_usd(
        input_tokens=sample.inputTokens,
        cached_tokens=sample.cachedTokens,
        output_tokens=sample.outputTokens,
    )
    if computed is None:
        return sample
    return sample.model_copy(update={"estimatedCostUsd": computed})


def aggregate_benchmark_report(
    *,
    cases: Sequence[HarnessBenchmarkCase],
    samples: Sequence[HarnessBenchmarkSample],
    provider: BenchmarkProviderMetadata,
    tool_catalog_audit: ToolCatalogAudit,
    pricing: PricingRateCard | None = None,
    generated_at: datetime | None = None,
) -> HarnessBenchmarkReport:
    if not cases:
        raise ValueError("benchmark report requires at least one case")
    case_by_id = {case.id: case for case in cases}
    grouped: dict[str, list[HarnessBenchmarkSample]] = {case.id: [] for case in cases}
    for raw_sample in samples:
        if raw_sample.caseId not in case_by_id:
            raise ValueError(f"sample references unknown benchmark case id: {raw_sample.caseId}")
        grouped[raw_sample.caseId].append(_enrich_sample_cost(raw_sample, pricing))

    sample_counts = {len(items) for items in grouped.values()}
    if 0 in sample_counts:
        missing = sorted(case_id for case_id, items in grouped.items() if not items)
        raise ValueError(f"missing benchmark samples for cases: {', '.join(missing)}")
    if len(sample_counts) != 1:
        raise ValueError("all benchmark cases must have the same number of samples")
    samples_per_case = next(iter(sample_counts))

    case_summaries: list[HarnessBenchmarkCaseSummary] = []
    all_enriched_samples: list[HarnessBenchmarkSample] = []

    for case in cases:
        case_samples = sorted(grouped[case.id], key=lambda item: item.sampleIndex)
        all_enriched_samples.extend(case_samples)
        passed_count = sum(1 for item in case_samples if item.passed)
        first_useful_values = [
            item.firstUsefulEventMs for item in case_samples if item.firstUsefulEventMs is not None
        ]
        case_summaries.append(
            HarnessBenchmarkCaseSummary(
                caseId=case.id,
                title=case.title,
                category=case.category,
                sampleCount=len(case_samples),
                passedSampleCount=passed_count,
                passAt1=build_rate(passed_count, len(case_samples)),
                passAllK=(passed_count == len(case_samples)),
                avgModelRounds=_mean_or_none([item.modelRounds for item in case_samples]),
                avgToolCallCount=_mean_or_none([item.toolCallCount for item in case_samples]),
                firstUsefulResultP50Ms=compute_percentile_ms(first_useful_values, 50),
                firstUsefulResultP95Ms=compute_percentile_ms(first_useful_values, 95),
                totalDurationP95Ms=compute_percentile_ms([item.totalDurationMs for item in case_samples], 95),
                avgManualApprovalCount=_mean_or_none([item.manualApprovalCount for item in case_samples]),
                cachedTokenRatio=compute_cached_token_ratio(case_samples),
                costPerSuccessfulTaskUsd=_cost_per_successful_task(case_samples),
                invalidIdentityWriteCount=sum(item.invalidIdentityWriteCount for item in case_samples),
                samples=case_samples,
            )
        )

    all_first_useful = [
        item.firstUsefulEventMs for item in all_enriched_samples if item.firstUsefulEventMs is not None
    ]
    summary = HarnessBenchmarkSummaryMetrics(
        passAt1=build_rate(
            sum(1 for item in all_enriched_samples if item.passed),
            len(all_enriched_samples),
        ),
        passAllKRate=build_rate(
            sum(1 for item in case_summaries if item.passAllK),
            len(case_summaries),
        ),
        samplesPerCase=samples_per_case,
        avgModelRounds=_mean_or_none([item.modelRounds for item in all_enriched_samples]),
        avgToolCallCount=_mean_or_none([item.toolCallCount for item in all_enriched_samples]),
        firstUsefulResultP50Ms=compute_percentile_ms(all_first_useful, 50),
        firstUsefulResultP95Ms=compute_percentile_ms(all_first_useful, 95),
        totalDurationP95Ms=compute_percentile_ms([item.totalDurationMs for item in all_enriched_samples], 95),
        costPerSuccessfulTaskUsd=_cost_per_successful_task(all_enriched_samples),
        cachedTokenRatio=compute_cached_token_ratio(all_enriched_samples),
        avgManualApprovalCount=_mean_or_none([item.manualApprovalCount for item in all_enriched_samples]),
        invalidIdentityWriteCount=sum(item.invalidIdentityWriteCount for item in all_enriched_samples),
    )

    return HarnessBenchmarkReport(
        generatedAt=generated_at or datetime.now(timezone.utc),
        provider=provider,
        toolCatalogAudit=tool_catalog_audit,
        summary=summary,
        cases=case_summaries,
    )


def _build_metric_delta(
    metric: str,
    baseline: float | int | None,
    candidate: float | int | None,
    direction: Literal["higher_is_better", "lower_is_better", "zero_required"],
) -> MetricDelta:
    b_val = None if baseline is None else float(baseline)
    c_val = None if candidate is None else float(candidate)
    if b_val is None or c_val is None:
        return MetricDelta(
            metric=metric,
            baseline=b_val,
            candidate=c_val,
            delta=None,
            percentChange=None,
            direction=direction,
            status="unavailable",
        )
    delta = round(c_val - b_val, 6)
    percent_change = None if b_val == 0 else round(((c_val - b_val) / abs(b_val)) * 100.0, 2)
    if direction == "zero_required":
        if c_val > 0 and c_val > b_val:
            status: Literal["improved", "regressed", "unchanged", "unavailable"] = "regressed"
        elif c_val == 0 and b_val > 0:
            status = "improved"
        elif c_val > 0:
            status = "regressed"
        else:
            status = "unchanged"
    elif abs(delta) < 1e-9:
        status = "unchanged"
    elif direction == "higher_is_better":
        status = "improved" if delta > 0 else "regressed"
    else:
        status = "improved" if delta < 0 else "regressed"

    return MetricDelta(
        metric=metric,
        baseline=b_val,
        candidate=c_val,
        delta=delta,
        percentChange=percent_change,
        direction=direction,
        status=status,
    )


def compare_benchmark_reports(
    baseline: HarnessBenchmarkReport,
    candidate: HarnessBenchmarkReport,
    *,
    generated_at: datetime | None = None,
) -> HarnessBenchmarkDiff:
    summary_specs: list[tuple[str, float | int | None, float | int | None, Literal["higher_is_better", "lower_is_better", "zero_required"]]] = [
        ("passAt1", baseline.summary.passAt1.rate, candidate.summary.passAt1.rate, "higher_is_better"),
        ("passAllKRate", baseline.summary.passAllKRate.rate, candidate.summary.passAllKRate.rate, "higher_is_better"),
        ("avgModelRounds", baseline.summary.avgModelRounds, candidate.summary.avgModelRounds, "lower_is_better"),
        ("avgToolCallCount", baseline.summary.avgToolCallCount, candidate.summary.avgToolCallCount, "lower_is_better"),
        ("firstUsefulResultP95Ms", baseline.summary.firstUsefulResultP95Ms, candidate.summary.firstUsefulResultP95Ms, "lower_is_better"),
        ("totalDurationP95Ms", baseline.summary.totalDurationP95Ms, candidate.summary.totalDurationP95Ms, "lower_is_better"),
        ("cachedTokenRatio", baseline.summary.cachedTokenRatio, candidate.summary.cachedTokenRatio, "higher_is_better"),
        ("costPerSuccessfulTaskUsd", baseline.summary.costPerSuccessfulTaskUsd, candidate.summary.costPerSuccessfulTaskUsd, "lower_is_better"),
        ("avgManualApprovalCount", baseline.summary.avgManualApprovalCount, candidate.summary.avgManualApprovalCount, "lower_is_better"),
        ("invalidIdentityWriteCount", baseline.summary.invalidIdentityWriteCount, candidate.summary.invalidIdentityWriteCount, "zero_required"),
    ]
    summary_metrics = [_build_metric_delta(*spec) for spec in summary_specs]

    tool_metrics = [
        _build_metric_delta(
            "totalSchemaChars",
            baseline.toolCatalogAudit.totalSchemaChars,
            candidate.toolCatalogAudit.totalSchemaChars,
            "lower_is_better",
        ),
        _build_metric_delta(
            "draftSchemaChars",
            baseline.toolCatalogAudit.draftSchemaChars,
            candidate.toolCatalogAudit.draftSchemaChars,
            "lower_is_better",
        ),
        _build_metric_delta(
            "estimatedDraftSchemaTokens",
            baseline.toolCatalogAudit.estimatedDraftSchemaTokens,
            candidate.toolCatalogAudit.estimatedDraftSchemaTokens,
            "lower_is_better",
        ),
    ]

    candidate_cases = {item.caseId: item for item in candidate.cases}
    case_diffs: list[CaseComparisonDelta] = []
    regressions: list[str] = []

    for delta in summary_metrics:
        if delta.status == "regressed" and delta.metric in {
            "passAt1",
            "passAllKRate",
            "invalidIdentityWriteCount",
        }:
            regressions.append(
                f"summary.{delta.metric}: baseline={delta.baseline} -> candidate={delta.candidate}"
            )

    for base_case in baseline.cases:
        cand_case = candidate_cases.get(base_case.caseId)
        if cand_case is None:
            continue
        metrics = [
            _build_metric_delta("passAt1", base_case.passAt1.rate, cand_case.passAt1.rate, "higher_is_better"),
            _build_metric_delta("avgModelRounds", base_case.avgModelRounds, cand_case.avgModelRounds, "lower_is_better"),
            _build_metric_delta("firstUsefulResultP95Ms", base_case.firstUsefulResultP95Ms, cand_case.firstUsefulResultP95Ms, "lower_is_better"),
            _build_metric_delta("cachedTokenRatio", base_case.cachedTokenRatio, cand_case.cachedTokenRatio, "higher_is_better"),
            _build_metric_delta("avgManualApprovalCount", base_case.avgManualApprovalCount, cand_case.avgManualApprovalCount, "lower_is_better"),
            _build_metric_delta("invalidIdentityWriteCount", base_case.invalidIdentityWriteCount, cand_case.invalidIdentityWriteCount, "zero_required"),
        ]
        for item in metrics:
            if item.status == "regressed" and item.metric in {"passAt1", "invalidIdentityWriteCount"}:
                regressions.append(
                    f"{base_case.caseId}.{item.metric}: baseline={item.baseline} -> candidate={item.candidate}"
                )
        case_diffs.append(
            CaseComparisonDelta(
                caseId=base_case.caseId,
                title=cand_case.title,
                metrics=metrics,
            )
        )

    return HarnessBenchmarkDiff(
        generatedAt=generated_at or datetime.now(timezone.utc),
        baselineWaveLabel=baseline.provider.waveLabel,
        candidateWaveLabel=candidate.provider.waveLabel,
        baselineModel=baseline.provider.model,
        candidateModel=candidate.provider.model,
        summaryMetrics=summary_metrics,
        toolCatalogMetrics=tool_metrics,
        cases=case_diffs,
        regressions=regressions,
    )


def _fmt_rate(rate: float | None) -> str:
    if rate is None:
        return "N/A"
    return f"{rate * 100:.2f}%"


def _fmt_num(value: float | int | None, suffix: str = "", decimals: int = 2) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, int):
        return f"{value}{suffix}"
    return f"{value:.{decimals}f}{suffix}"


def render_report_markdown(report: HarnessBenchmarkReport) -> str:
    k = report.summary.samplesPerCase
    lines = [
        f"# Culina Agent Harness Benchmark Report ({report.provider.waveLabel})",
        "",
        f"- **Generated At**: `{report.generatedAt.isoformat()}`",
        f"- **Mode / Adapter / Protocol**: `{report.provider.mode}` / `{report.provider.adapterKind}` / `{report.provider.protocol}`",
        f"- **Model**: `{report.provider.model}` (host: `{report.provider.endpointHost or 'n/a'}`, promptCache: `{report.provider.promptCacheEnabled}`)",
        f"- **Samples per Case**: `{k}`",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| `pass@1` | {report.summary.passAt1.numerator}/{report.summary.passAt1.denominator} ({_fmt_rate(report.summary.passAt1.rate)}) |",
        f"| `pass^{k}` | {report.summary.passAllKRate.numerator}/{report.summary.passAllKRate.denominator} ({_fmt_rate(report.summary.passAllKRate.rate)}) |",
        f"| `avgModelRounds` | {_fmt_num(report.summary.avgModelRounds)} |",
        f"| `avgToolCallCount` | {_fmt_num(report.summary.avgToolCallCount)} |",
        f"| `firstUsefulResultP50Ms` | {_fmt_num(report.summary.firstUsefulResultP50Ms, ' ms')} |",
        f"| `firstUsefulResultP95Ms` | {_fmt_num(report.summary.firstUsefulResultP95Ms, ' ms')} |",
        f"| `totalDurationP95Ms` | {_fmt_num(report.summary.totalDurationP95Ms, ' ms')} |",
        f"| `cachedTokenRatio` | {_fmt_rate(report.summary.cachedTokenRatio)} |",
        f"| `costPerSuccessfulTaskUsd` | {'N/A' if report.summary.costPerSuccessfulTaskUsd is None else f'${report.summary.costPerSuccessfulTaskUsd:.6f}'} |",
        f"| `avgManualApprovalCount` | {_fmt_num(report.summary.avgManualApprovalCount)} |",
        f"| `invalidIdentityWriteCount` | {report.summary.invalidIdentityWriteCount} |",
        "",
        "## Static Tool & Draft Schema Audit",
        "",
        f"- Total tools: `{report.toolCatalogAudit.totalToolCount}` (`{report.toolCatalogAudit.totalSchemaChars}` chars, ~`{report.toolCatalogAudit.estimatedTotalSchemaTokens}` tokens)",
        f"- Draft tools: `{report.toolCatalogAudit.draftToolCount}` (`{report.toolCatalogAudit.draftSchemaChars}` chars, ~`{report.toolCatalogAudit.estimatedDraftSchemaTokens}` tokens)",
        "",
        "## Per-Case Breakdown",
        "",
        f"| Case | pass@1 | pass^{k} | Avg Rounds | First Useful P95 | Cache Ratio | Avg Approvals | Invalid Writes |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for case in report.cases:
        lines.append(
            f"| `{case.caseId}` | {case.passedSampleCount}/{case.sampleCount} ({_fmt_rate(case.passAt1.rate)}) "
            f"| {'PASS' if case.passAllK else 'FAIL'} "
            f"| {_fmt_num(case.avgModelRounds)} "
            f"| {_fmt_num(case.firstUsefulResultP95Ms, ' ms')} "
            f"| {_fmt_rate(case.cachedTokenRatio)} "
            f"| {_fmt_num(case.avgManualApprovalCount)} "
            f"| {case.invalidIdentityWriteCount} |"
        )
    return "\n".join(lines) + "\n"


def _fmt_delta_row(item: MetricDelta) -> str:
    pct = "N/A" if item.percentChange is None else f"{item.percentChange:+.2f}%"
    delta = "N/A" if item.delta is None else f"{item.delta:+.4f}"
    base = "N/A" if item.baseline is None else f"{item.baseline:.4f}"
    cand = "N/A" if item.candidate is None else f"{item.candidate:.4f}"
    return f"| `{item.metric}` | {base} | {cand} | {delta} | {pct} | `{item.status}` |"


def render_diff_markdown(diff: HarnessBenchmarkDiff) -> str:
    lines = [
        f"# Culina Agent Harness Wave Comparison: `{diff.baselineWaveLabel}` -> `{diff.candidateWaveLabel}`",
        "",
        f"- **Baseline Model**: `{diff.baselineModel}`",
        f"- **Candidate Model**: `{diff.candidateModel}`",
        "",
        "## Summary Delta",
        "",
        "| Metric | Baseline | Candidate | Delta | % Change | Status |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    lines.extend(_fmt_delta_row(item) for item in diff.summaryMetrics)
    lines.extend(
        [
            "",
            "## Tool & Draft Schema Audit Delta",
            "",
            "| Metric | Baseline | Candidate | Delta | % Change | Status |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    lines.extend(_fmt_delta_row(item) for item in diff.toolCatalogMetrics)

    if diff.regressions:
        lines.extend(["", "## Regressions", ""])
        lines.extend(f"- {item}" for item in diff.regressions)
    else:
        lines.extend(["", "## Regressions", "", "- None"])

    return "\n".join(lines) + "\n"
