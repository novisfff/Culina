from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai.evals.benchmark_loader import (
    DEFAULT_BENCHMARK_CASES_PATH,
    load_benchmark_cases,
    load_benchmark_report,
)
from app.ai.evals.benchmark_runner import (
    RealProviderConfig,
    build_dry_run_benchmark_provider_factory,
    build_real_benchmark_provider,
    run_benchmark_suite,
)
from app.ai.evals.benchmark_scoring import (
    PricingRateCard,
    compare_benchmark_reports,
    render_diff_markdown,
    render_report_markdown,
)


def _check_output_target(parser: argparse.ArgumentParser, path: Path | None, *, force: bool) -> None:
    if path is not None and path.exists() and not force:
        parser.error(f"output already exists: {path}; pass --force to overwrite")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _cmd_run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    _check_output_target(parser, args.output, force=args.force)
    _check_output_target(parser, args.markdown_output, force=args.force)

    cases = load_benchmark_cases(args.cases)
    if args.case_id:
        requested = set(args.case_id)
        selected = [case for case in cases if case.id in requested]
        found = {case.id for case in selected}
        missing = sorted(requested - found)
        if missing:
            parser.error(f"unknown --case-id value(s): {', '.join(missing)}")
        cases = selected

    pricing = PricingRateCard(
        input_per_1m_usd=args.input_price_per_1m,
        cached_input_per_1m_usd=args.cached_input_price_per_1m,
        output_per_1m_usd=args.output_price_per_1m,
    )

    if args.mode == "dry-run":
        provider_factory, provider_metadata = build_dry_run_benchmark_provider_factory(
            wave_label=args.wave_label,
        )
    else:
        try:
            config = RealProviderConfig.from_env(
                wave_label=args.wave_label,
                model_override=args.model,
                adapter_override=args.adapter,
                protocol_override=args.protocol,
                base_url_override=args.base_url,
            )
            provider, provider_metadata = build_real_benchmark_provider(config)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

        def provider_factory():
            return provider

    report = run_benchmark_suite(
        cases=cases,
        provider_factory=provider_factory,
        provider_metadata=provider_metadata,
        samples_per_case=args.samples,
        pricing=pricing if pricing.is_complete() else None,
    )

    _write_text(args.output, report.model_dump_json(indent=2) + "\n")
    markdown = render_report_markdown(report)
    if args.markdown_output is not None:
        _write_text(args.markdown_output, markdown)

    k = report.summary.samplesPerCase
    print(
        f"AI harness benchmark ({report.provider.waveLabel}, {report.provider.mode}): "
        f"pass@1={report.summary.passAt1.numerator}/{report.summary.passAt1.denominator} "
        f"pass^{k}={report.summary.passAllKRate.numerator}/{report.summary.passAllKRate.denominator} "
        f"avgRounds={report.summary.avgModelRounds} "
        f"firstUsefulP95Ms={report.summary.firstUsefulResultP95Ms} "
        f"cacheRatio={report.summary.cachedTokenRatio} "
        f"draftSchemaChars={report.toolCatalogAudit.draftSchemaChars}"
    )
    return 0


def _cmd_compare(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    _check_output_target(parser, args.output, force=args.force)
    _check_output_target(parser, args.markdown_output, force=args.force)

    baseline = load_benchmark_report(args.baseline)
    candidate = load_benchmark_report(args.candidate)
    diff = compare_benchmark_reports(baseline, candidate)

    markdown = render_diff_markdown(diff)
    if args.output is not None:
        _write_text(args.output, diff.model_dump_json(indent=2) + "\n")
    if args.markdown_output is not None:
        _write_text(args.markdown_output, markdown)

    print(markdown)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run Culina Agent Harness synthetic benchmarks and compare wave reports."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Execute synthetic benchmark cases and write report.")
    run_parser.add_argument(
        "--cases",
        type=Path,
        default=DEFAULT_BENCHMARK_CASES_PATH,
        help="Path to harness benchmark JSONL dataset.",
    )
    run_parser.add_argument(
        "--mode",
        choices=("dry-run", "real"),
        required=True,
        help="'dry-run' runs offline deterministic provider; 'real' requires explicit CULINA_BENCHMARK_* env vars.",
    )
    run_parser.add_argument("--samples", type=int, default=3, help="Rollout count per case for pass^k (default: 3).")
    run_parser.add_argument("--wave-label", type=str, default="wave0-v1", help="Wave label recorded in report metadata.")
    run_parser.add_argument("--adapter", type=str, default=None, help="Override CULINA_BENCHMARK_ADAPTER.")
    run_parser.add_argument("--protocol", type=str, default=None, help="Override CULINA_BENCHMARK_PROTOCOL.")
    run_parser.add_argument("--base-url", type=str, default=None, help="Override CULINA_BENCHMARK_BASE_URL.")
    run_parser.add_argument("--model", type=str, default=None, help="Override CULINA_BENCHMARK_MODEL.")
    run_parser.add_argument("--case-id", action="append", default=[], help="Optional filter for specific benchmark case ID(s).")
    run_parser.add_argument("--input-price-per-1m", type=float, default=None, help="Optional USD per 1M uncached input tokens.")
    run_parser.add_argument("--cached-input-price-per-1m", type=float, default=None, help="Optional USD per 1M cached input tokens.")
    run_parser.add_argument("--output-price-per-1m", type=float, default=None, help="Optional USD per 1M output tokens.")
    run_parser.add_argument("--output", type=Path, required=True, help="Output JSON report path.")
    run_parser.add_argument("--markdown-output", type=Path, default=None, help="Optional Markdown summary output path.")
    run_parser.add_argument("--force", action="store_true", help="Overwrite existing output files.")

    compare_parser = subparsers.add_parser("compare", help="Compare two harness benchmark JSON reports.")
    compare_parser.add_argument("--baseline", type=Path, required=True, help="Baseline wave JSON report path.")
    compare_parser.add_argument("--candidate", type=Path, required=True, help="Candidate wave JSON report path.")
    compare_parser.add_argument("--output", type=Path, default=None, help="Optional JSON diff output path.")
    compare_parser.add_argument("--markdown-output", type=Path, default=None, help="Optional Markdown diff output path.")
    compare_parser.add_argument("--force", action="store_true", help="Overwrite existing output files.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _cmd_run(parser, args)
    if args.command == "compare":
        return _cmd_compare(parser, args)
    parser.error(f"unsupported command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
