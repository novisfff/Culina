from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from app.ai.evals.benchmark_models import HarnessBenchmarkDiff, HarnessBenchmarkReport


BACKEND_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = BACKEND_ROOT / "scripts" / "run_ai_harness_benchmark.py"


def _run_cli(args: list[str], *, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND_ROOT)
    # Strip any inherited real benchmark keys so tests stay strictly isolated & offline.
    for key in list(env):
        if key.startswith("CULINA_BENCHMARK_"):
            env.pop(key, None)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_dry_run_generates_valid_report_and_markdown(tmp_path: Path) -> None:
    out_json = tmp_path / "wave0.json"
    out_md = tmp_path / "wave0.md"

    result = _run_cli(
        [
            "run",
            "--mode",
            "dry-run",
            "--samples",
            "1",
            "--wave-label",
            "wave0-cli-test",
            "--input-price-per-1m",
            "1.0",
            "--cached-input-price-per-1m",
            "0.25",
            "--output-price-per-1m",
            "4.0",
            "--output",
            str(out_json),
            "--markdown-output",
            str(out_md),
        ]
    )

    assert result.returncode == 0, result.stderr
    assert out_json.exists()
    assert out_md.exists()

    report = HarnessBenchmarkReport.model_validate_json(out_json.read_text(encoding="utf-8"))
    assert report.provider.mode == "dry_run"
    assert report.provider.waveLabel == "wave0-cli-test"
    assert report.summary.passAt1.rate == 1.0
    assert report.summary.passAllKRate.rate == 1.0
    assert report.summary.invalidIdentityWriteCount == 0
    assert report.summary.costPerSuccessfulTaskUsd is not None
    assert report.toolCatalogAudit.draftToolCount == 10

    md = out_md.read_text(encoding="utf-8")
    assert "wave0-cli-test" in md
    assert "baseline.tonight_recommendation" in md


def test_cli_refuses_overwrite_without_force(tmp_path: Path) -> None:
    out_json = tmp_path / "existing.json"
    out_json.write_text("keep-existing", encoding="utf-8")

    result = _run_cli(
        [
            "run",
            "--mode",
            "dry-run",
            "--samples",
            "1",
            "--case-id",
            "baseline.cooking_pause_and_next",
            "--output",
            str(out_json),
        ]
    )

    assert result.returncode != 0
    assert "pass --force to overwrite" in result.stderr
    assert out_json.read_text(encoding="utf-8") == "keep-existing"


def test_cli_real_mode_fails_closed_when_env_missing_and_never_leaks_secret(tmp_path: Path) -> None:
    out_json = tmp_path / "real.json"

    result = _run_cli(
        [
            "run",
            "--mode",
            "real",
            "--samples",
            "1",
            "--output",
            str(out_json),
        ],
        env_overrides={"CULINA_BENCHMARK_API_KEY": "sk-do-not-print-secret"},
    )

    assert result.returncode != 0
    assert not out_json.exists()
    assert "sk-do-not-print-secret" not in result.stdout
    assert "sk-do-not-print-secret" not in result.stderr


def test_cli_compare_outputs_structured_diff_json_and_markdown(tmp_path: Path) -> None:
    base_json = tmp_path / "wave0.json"
    cand_json = tmp_path / "wave1.json"
    diff_json = tmp_path / "diff.json"
    diff_md = tmp_path / "diff.md"

    r1 = _run_cli(
        [
            "run",
            "--mode",
            "dry-run",
            "--samples",
            "1",
            "--wave-label",
            "wave0-v1",
            "--output",
            str(base_json),
        ]
    )
    assert r1.returncode == 0, r1.stderr

    r2 = _run_cli(
        [
            "run",
            "--mode",
            "dry-run",
            "--samples",
            "1",
            "--wave-label",
            "wave1-v2",
            "--output",
            str(cand_json),
        ]
    )
    assert r2.returncode == 0, r2.stderr

    comp = _run_cli(
        [
            "compare",
            "--baseline",
            str(base_json),
            "--candidate",
            str(cand_json),
            "--output",
            str(diff_json),
            "--markdown-output",
            str(diff_md),
        ]
    )
    assert comp.returncode == 0, comp.stderr
    assert diff_json.exists()
    assert diff_md.exists()

    diff = HarnessBenchmarkDiff.model_validate_json(diff_json.read_text(encoding="utf-8"))
    assert diff.baselineWaveLabel == "wave0-v1"
    assert diff.candidateWaveLabel == "wave1-v2"
    assert diff.regressions == []
    assert "wave0-v1" in comp.stdout
    assert "wave1-v2" in comp.stdout
    assert json.loads(diff_json.read_text(encoding="utf-8"))["schemaVersion"] == "harness_benchmark_diff.v1"
