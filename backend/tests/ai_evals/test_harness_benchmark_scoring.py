from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.ai.evals.benchmark_loader import collect_tool_catalog_audit, load_benchmark_cases
from app.ai.evals.benchmark_models import (
    BenchmarkProviderMetadata,
    HarnessBenchmarkSample,
)
from app.ai.evals.benchmark_scoring import (
    PricingRateCard,
    aggregate_benchmark_report,
    compare_benchmark_reports,
    compute_cached_token_ratio,
    compute_percentile_ms,
    render_diff_markdown,
    render_report_markdown,
)


def _sample(
    case_id: str,
    sample_index: int,
    *,
    passed: bool = True,
    model_rounds: int = 3,
    tool_call_count: int = 2,
    first_useful_ms: int | None = 1200,
    total_ms: int = 3000,
    input_tokens: int | None = 4000,
    cached_tokens: int | None = 1000,
    output_tokens: int | None = 300,
    estimated_cost_usd: float | None = None,
    manual_approvals: int = 0,
    invalid_writes: int = 0,
) -> HarnessBenchmarkSample:
    ratio = None
    if input_tokens and cached_tokens is not None:
        ratio = round(cached_tokens / input_tokens, 4)
    return HarnessBenchmarkSample(
        caseId=case_id,
        sampleIndex=sample_index,
        passed=passed,
        failures=[] if passed else ["assertion failed"],
        runIds=[f"run-{case_id}-{sample_index}"],
        terminalStatuses=["completed" if passed else "failed"],
        modelRounds=model_rounds,
        toolCallCount=tool_call_count,
        toolBreakdown={"meal_plan.recommend_today": tool_call_count} if tool_call_count else {},
        firstUsefulEventMs=first_useful_ms,
        totalDurationMs=total_ms,
        inputTokens=input_tokens,
        cachedTokens=cached_tokens,
        outputTokens=output_tokens,
        totalTokens=(input_tokens + output_tokens) if (input_tokens is not None and output_tokens is not None) else None,
        cachedTokenRatio=ratio,
        estimatedCostUsd=estimated_cost_usd,
        manualApprovalCount=manual_approvals,
        invalidIdentityWriteCount=invalid_writes,
    )


def _provider(wave_label: str = "wave0-v1", model: str = "qwen3-max") -> BenchmarkProviderMetadata:
    return BenchmarkProviderMetadata(
        mode="dry_run",
        adapterKind="openai_compatible_http",
        protocol="chat",
        model=model,
        endpointHost="dashscope.aliyuncs.com",
        promptCacheEnabled=True,
        waveLabel=wave_label,
    )


def test_percentile_and_cache_ratio_handle_empty_and_edge_cases() -> None:
    assert compute_percentile_ms([], 95) is None
    assert compute_percentile_ms([800], 95) == 800.0
    assert compute_percentile_ms([100, 200, 300, 400, 500], 50) == 300.0
    assert compute_percentile_ms([100, 200, 300, 400, 500], 95) == 480.0

    # Empty denominator when cachedTokens is not reported -> None (never 0.0).
    unreported = [_sample("baseline.tonight_recommendation", 0, input_tokens=2000, cached_tokens=None)]
    assert compute_cached_token_ratio(unreported) is None

    reported = [
        _sample("baseline.tonight_recommendation", 0, input_tokens=4000, cached_tokens=3000),
        _sample("baseline.tonight_recommendation", 1, input_tokens=6000, cached_tokens=4500),
    ]
    assert compute_cached_token_ratio(reported) == 0.75


def test_pricing_rate_card_computes_cached_and_uncached_token_cost() -> None:
    rate_card = PricingRateCard(
        input_per_1m_usd=2.0,
        cached_input_per_1m_usd=0.5,
        output_per_1m_usd=8.0,
    )
    # Uncached = 1000 * 2.0/1e6 = 0.002; Cached = 3000 * 0.5/1e6 = 0.0015; Output = 500 * 8.0/1e6 = 0.004
    cost = rate_card.estimate_cost_usd(input_tokens=4000, cached_tokens=3000, output_tokens=500)
    assert cost == pytest.approx(0.0075, abs=1e-9)

    # Missing output price -> None (never fabricated as 0.0).
    incomplete = PricingRateCard(input_per_1m_usd=2.0, cached_input_per_1m_usd=0.5, output_per_1m_usd=None)
    assert incomplete.estimate_cost_usd(input_tokens=4000, cached_tokens=3000, output_tokens=500) is None


def test_aggregate_report_computes_pass_at_1_pass_all_k_and_cost_per_success() -> None:
    cases = load_benchmark_cases()
    samples = [
        # Case A: 3/3 pass
        _sample(cases[0].id, 0, passed=True, model_rounds=4, first_useful_ms=1000, input_tokens=4000, cached_tokens=1000, output_tokens=200),
        _sample(cases[0].id, 1, passed=True, model_rounds=5, first_useful_ms=1400, input_tokens=4000, cached_tokens=2000, output_tokens=200),
        _sample(cases[0].id, 2, passed=True, model_rounds=3, first_useful_ms=1200, input_tokens=4000, cached_tokens=3000, output_tokens=200),
        # Case B: 3/3 pass
        _sample(cases[1].id, 0, passed=True, model_rounds=2, first_useful_ms=600, input_tokens=2000, cached_tokens=1000, output_tokens=100),
        _sample(cases[1].id, 1, passed=True, model_rounds=2, first_useful_ms=700, input_tokens=2000, cached_tokens=1500, output_tokens=100),
        _sample(cases[1].id, 2, passed=True, model_rounds=2, first_useful_ms=800, input_tokens=2000, cached_tokens=1500, output_tokens=100),
        # Case C: 2/3 pass -> passAllK is False
        _sample(cases[2].id, 0, passed=True, model_rounds=8, first_useful_ms=2500, input_tokens=10000, cached_tokens=2000, output_tokens=500, manual_approvals=3),
        _sample(cases[2].id, 1, passed=True, model_rounds=7, first_useful_ms=2200, input_tokens=10000, cached_tokens=3000, output_tokens=500, manual_approvals=2),
        _sample(cases[2].id, 2, passed=False, model_rounds=9, first_useful_ms=3000, input_tokens=10000, cached_tokens=1000, output_tokens=500, manual_approvals=4),
    ]
    rate_card = PricingRateCard(input_per_1m_usd=1.0, cached_input_per_1m_usd=0.25, output_per_1m_usd=4.0)
    report = aggregate_benchmark_report(
        cases=cases,
        samples=samples,
        provider=_provider("wave0-v1"),
        tool_catalog_audit=collect_tool_catalog_audit(),
        pricing=rate_card,
        generated_at=datetime(2026, 7, 10, 12, 0, tzinfo=timezone.utc),
    )

    assert report.summary.samplesPerCase == 3
    assert report.summary.passAt1.numerator == 8
    assert report.summary.passAt1.denominator == 9
    assert report.summary.passAt1.rate == 0.8889
    assert report.summary.passAllKRate.numerator == 2
    assert report.summary.passAllKRate.denominator == 3
    assert report.summary.passAllKRate.rate == 0.6667
    assert report.summary.avgModelRounds == pytest.approx((4 + 5 + 3 + 2 + 2 + 2 + 8 + 7 + 9) / 9, abs=1e-4)
    assert report.summary.cachedTokenRatio == pytest.approx(16000 / 48000, abs=1e-4)
    assert report.summary.costPerSuccessfulTaskUsd is not None
    assert report.summary.costPerSuccessfulTaskUsd > 0
    assert report.summary.avgManualApprovalCount == pytest.approx(9 / 9, abs=1e-4)
    assert report.summary.invalidIdentityWriteCount == 0

    markdown = render_report_markdown(report)
    assert "wave0-v1" in markdown
    assert "pass@1" in markdown
    assert "pass^3" in markdown
    assert "Draft Schema" in markdown


def test_compare_reports_highlights_improvements_and_regressions() -> None:
    cases = load_benchmark_cases()
    audit = collect_tool_catalog_audit()
    rate_card = PricingRateCard(input_per_1m_usd=1.0, cached_input_per_1m_usd=0.25, output_per_1m_usd=4.0)

    baseline = aggregate_benchmark_report(
        cases=cases,
        samples=[
            _sample(cases[0].id, 0, passed=True, model_rounds=6, first_useful_ms=2400, input_tokens=6000, cached_tokens=1200, output_tokens=200),
            _sample(cases[1].id, 0, passed=True, model_rounds=2, first_useful_ms=900, input_tokens=2000, cached_tokens=400, output_tokens=100),
            _sample(cases[2].id, 0, passed=True, model_rounds=9, first_useful_ms=3500, input_tokens=12000, cached_tokens=2400, output_tokens=600, manual_approvals=3),
        ],
        provider=_provider("wave0-v1"),
        tool_catalog_audit=audit,
        pricing=rate_card,
    )
    candidate = aggregate_benchmark_report(
        cases=cases,
        samples=[
            _sample(cases[0].id, 0, passed=True, model_rounds=2, first_useful_ms=1100, input_tokens=5000, cached_tokens=4000, output_tokens=200),
            _sample(cases[1].id, 0, passed=True, model_rounds=1, first_useful_ms=500, input_tokens=1800, cached_tokens=1400, output_tokens=80),
            _sample(cases[2].id, 0, passed=False, model_rounds=5, first_useful_ms=1800, input_tokens=8000, cached_tokens=6400, output_tokens=400, manual_approvals=1, invalid_writes=1),
        ],
        provider=_provider("wave1-v2"),
        tool_catalog_audit=audit,
        pricing=rate_card,
    )

    diff = compare_benchmark_reports(baseline, candidate)
    summary_by_name = {item.metric: item for item in diff.summaryMetrics}
    assert summary_by_name["avgModelRounds"].status == "improved"
    assert summary_by_name["cachedTokenRatio"].status == "improved"
    assert summary_by_name["passAt1"].status == "regressed"
    assert summary_by_name["invalidIdentityWriteCount"].status == "regressed"
    assert any("invalidIdentityWriteCount" in item for item in diff.regressions)
    assert any("passAt1" in item for item in diff.regressions)

    md = render_diff_markdown(diff)
    assert "wave0-v1" in md
    assert "wave1-v2" in md
    assert "Regressions" in md
