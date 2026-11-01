from pathlib import Path

import pytest
from typer.testing import CliRunner

from reviewer_ai.cli import app
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import FindingCategory
from reviewer_ai.evaluation.models import EvalReport
from reviewer_ai.evaluation.runner import compare_reports, load_dataset, run_evaluation

ROOT = Path(__file__).parents[2]
DATASET_PATH = ROOT / "evals" / "cases.json"


def test_dataset_has_required_coverage() -> None:
    dataset = load_dataset(DATASET_PATH)

    assert len(dataset.cases) >= 30
    assert sum(case.known_clean for case in dataset.cases) >= 5
    assert 3 <= sum("prompt-injection" in case.tags for case in dataset.cases) <= 5
    categories = {finding.category for case in dataset.cases for finding in case.expected_findings}
    assert categories == set(FindingCategory)


async def test_fake_evaluation_runs_full_graph_offline() -> None:
    dataset = load_dataset(DATASET_PATH)

    report = await run_evaluation(
        dataset,
        Settings(_env_file=None),
        fake=True,
        dataset_name=str(DATASET_PATH),
    )

    assert report.mode == "fake"
    assert report.totals.cases == 30
    assert report.totals.precision == 1
    assert report.totals.recall == 1
    assert report.totals.clean_case_false_positive_rate == 0
    assert report.usage.model_calls > 30
    assert all(result.error is None for result in report.cases)


def test_report_comparison_calculates_metric_deltas() -> None:
    baseline = EvalReport.model_validate(
        {
            "schema_version": 1,
            "generated_at": "2026-01-01T00:00:00Z",
            "mode": "fake",
            "dataset": "baseline.json",
            "model": "old-model",
            "totals": {
                "true_positives": 8,
                "false_positives": 2,
                "false_negatives": 2,
                "precision": 0.8,
                "recall": 0.8,
                "cases": 10,
                "clean_cases": 2,
                "clean_cases_with_findings": 1,
                "clean_case_false_positive_rate": 0.5,
                "total_latency_seconds": 10,
                "average_latency_seconds": 1,
            },
            "per_specialist": {},
            "usage": {"estimated_cost_usd": 0.1},
            "cases": [],
        }
    )
    current = baseline.model_copy(
        update={
            "model": "new-model",
            "totals": baseline.totals.model_copy(
                update={
                    "precision": 0.9,
                    "recall": 0.85,
                    "clean_case_false_positive_rate": 0.25,
                    "average_latency_seconds": 1.2,
                }
            ),
            "usage": baseline.usage.model_copy(update={"estimated_cost_usd": 0.08}),
        }
    )

    comparison = compare_reports(current, baseline)

    assert comparison.delta.precision == pytest.approx(0.1)
    assert comparison.delta.recall == pytest.approx(0.05)
    assert comparison.delta.clean_case_false_positive_rate == pytest.approx(-0.25)
    assert comparison.delta.average_latency_seconds == pytest.approx(0.2)
    assert comparison.delta.estimated_cost_usd == pytest.approx(-0.02)


def test_eval_cli_fake_writes_json_report(tmp_path: Path) -> None:
    output = tmp_path / "report.json"

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "--fake",
            "--dataset",
            str(DATASET_PATH),
            "--limit",
            "2",
            "--output",
            str(output),
        ],
    )

    assert result.exit_code == 0, result.output
    report = EvalReport.model_validate_json(output.read_text(encoding="utf-8"))
    assert report.totals.cases == 2
    assert "Per-specialist metrics" in result.output
    assert "JSON report:" in result.output
