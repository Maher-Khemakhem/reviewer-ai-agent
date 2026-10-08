import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from reviewer_ai.config import Settings, get_settings
from reviewer_ai.domain.models import Finding, PullRequestRef
from reviewer_ai.evaluation.models import EvalComparison, EvalReport

app = typer.Typer(no_args_is_help=True, help="Precision-first AI pull request reviewer.")
console = Console()


@dataclass(frozen=True)
class ReviewCommandResult:
    findings: list[Finding]
    posting_warning: str | None = None


async def _run_review(settings: Settings, pr: PullRequestRef) -> ReviewCommandResult:
    # Keep heavyweight provider imports out of root help and command discovery.
    from reviewer_ai.github.reviews import (
        GitHubPostingError,
        GitHubReviewClient,
        post_review_results,
    )
    from reviewer_ai.service import review_pull_request_result

    post_token = settings.require_post_token() if settings.post_comments else None
    result = await review_pull_request_result(settings, pr)
    if post_token is None:
        return ReviewCommandResult(findings=result.findings)

    client = GitHubReviewClient(
        token=post_token,
        timeout=settings.tool_timeout_seconds,
        api_url=settings.github_api_url,
    )
    try:
        await post_review_results(client, pr, result.findings, result.changed_files)
    except GitHubPostingError as exc:
        return ReviewCommandResult(
            findings=result.findings,
            posting_warning=f"Could not post the GitHub review: {exc}. JSON output follows.",
        )
    return ReviewCommandResult(findings=result.findings)


@app.callback()
def main() -> None:
    """Run Reviewer AI commands."""


def _render(findings: list[Finding]) -> None:
    if not findings:
        console.print("[green]No high-confidence findings.[/green]")
        return
    table = Table(title=f"{len(findings)} high-confidence finding(s)")
    table.add_column("Severity")
    table.add_column("Category")
    table.add_column("Location")
    table.add_column("Confidence", justify="right")
    table.add_column("Finding")
    for finding in findings:
        generated_code = ""
        if finding.code_edit is not None:
            edit = finding.code_edit
            generated_code = (
                f"\nGenerated code ({edit.file}:{edit.start_line}-{edit.end_line}):"
                f"\n{edit.replacement}"
            )
        table.add_row(
            finding.severity.value,
            finding.category.value,
            f"{finding.file}:{finding.line}",
            f"{finding.confidence:.0%}",
            f"{finding.title}\n{finding.rationale}\nFix: {finding.suggested_fix}{generated_code}",
        )
    console.print(table)


def _render_eval_report(report: EvalReport) -> None:
    totals = report.totals
    summary = Table(title=f"Evaluation: {report.dataset} ({report.mode})")
    summary.add_column("Cases", justify="right")
    summary.add_column("Precision", justify="right")
    summary.add_column("Recall", justify="right")
    summary.add_column("Clean FP rate", justify="right")
    summary.add_column("Avg latency", justify="right")
    summary.add_column("Est. cost", justify="right")
    summary.add_row(
        str(totals.cases),
        f"{totals.precision:.1%}",
        f"{totals.recall:.1%}",
        f"{totals.clean_case_false_positive_rate:.1%}",
        f"{totals.average_latency_seconds:.3f}s",
        f"${report.usage.estimated_cost_usd:.6f}",
    )
    console.print(summary)

    specialists = Table(title="Per-specialist metrics")
    specialists.add_column("Specialist")
    specialists.add_column("TP", justify="right")
    specialists.add_column("FP", justify="right")
    specialists.add_column("FN", justify="right")
    specialists.add_column("Precision", justify="right")
    specialists.add_column("Recall", justify="right")
    for category, metrics in report.per_specialist.items():
        specialists.add_row(
            category.value,
            str(metrics.true_positives),
            str(metrics.false_positives),
            str(metrics.false_negatives),
            f"{metrics.precision:.1%}",
            f"{metrics.recall:.1%}",
        )
    console.print(specialists)


def _render_comparison(comparison: EvalComparison) -> None:
    table = Table(title="Comparison with baseline")
    table.add_column("Metric")
    table.add_column("Delta", justify="right")
    table.add_row("Precision", f"{comparison.delta.precision:+.1%}")
    table.add_row("Recall", f"{comparison.delta.recall:+.1%}")
    table.add_row(
        "Clean false-positive rate",
        f"{comparison.delta.clean_case_false_positive_rate:+.1%}",
    )
    table.add_row("Average latency", f"{comparison.delta.average_latency_seconds:+.3f}s")
    table.add_row("Estimated cost", f"${comparison.delta.estimated_cost_usd:+.6f}")
    console.print(table)


@app.command()
def review(
    repository: Annotated[str, typer.Argument(help="GitHub repository as owner/repo")],
    pr_number: Annotated[int, typer.Argument(min=1, help="Pull request number")],
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable JSON."),
    ] = False,
) -> None:
    """Review one GitHub pull request and optionally post inline comments."""

    try:
        pr = PullRequestRef.parse(repository, pr_number)
        result = asyncio.run(_run_review(get_settings(), pr))
    except (ValueError, RuntimeError, TimeoutError) as exc:
        console.print(f"[red]Review failed:[/red] {exc}", stderr=True)
        raise typer.Exit(code=1) from exc
    if result.posting_warning:
        console.print(f"[yellow]{result.posting_warning}[/yellow]", stderr=True)
    if json_output:
        console.print(
            json.dumps([item.model_dump(mode="json") for item in result.findings], indent=2)
        )
    else:
        _render(result.findings)


@app.command("eval")
def evaluate(
    dataset: Annotated[
        Path,
        typer.Option("--dataset", help="JSON evaluation dataset."),
    ] = Path("evals/cases.json"),
    output: Annotated[
        Path,
        typer.Option("--output", help="Destination for the JSON report."),
    ] = Path("eval-report.json"),
    fake: Annotated[
        bool,
        typer.Option("--fake", help="Use deterministic offline analyzers."),
    ] = False,
    compare: Annotated[
        Path | None,
        typer.Option("--compare", help="Previous JSON report to compare."),
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option("--limit", min=1, help="Evaluate only the first N cases."),
    ] = None,
) -> None:
    """Evaluate reviewer quality against a labeled pull-request dataset."""

    from reviewer_ai.evaluation.runner import (
        compare_reports,
        load_dataset,
        load_report,
        run_evaluation,
        write_report,
    )

    try:
        loaded_dataset = load_dataset(dataset)
        report = asyncio.run(
            run_evaluation(
                loaded_dataset,
                get_settings(),
                fake=fake,
                dataset_name=str(dataset),
                limit=limit,
            )
        )
        write_report(output, report)
        comparison = compare_reports(report, load_report(compare)) if compare else None
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        console.print(f"[red]Evaluation failed:[/red] {exc}", stderr=True)
        raise typer.Exit(code=1) from exc

    _render_eval_report(report)
    if comparison is not None:
        _render_comparison(comparison)
    console.print(f"JSON report: {output}")


if __name__ == "__main__":
    app()
