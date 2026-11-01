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
from reviewer_ai.local import LocalAgent

app = typer.Typer(no_args_is_help=True, help="Review local code folders or GitHub pull requests.")
console = Console()
error_console = Console(stderr=True)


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
        error_console.print(f"[red]Review failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    if result.posting_warning:
        error_console.print(f"[yellow]{result.posting_warning}[/yellow]")
    if json_output:
        console.print(
            json.dumps([item.model_dump(mode="json") for item in result.findings], indent=2)
        )
    else:
        _render(result.findings)


@app.command("folder")
def review_local_folder(
    folder: Annotated[
        Path,
        typer.Argument(exists=True, file_okay=False, readable=True, help="Code folder to review."),
    ],
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run supported syntax parsers only, without API calls."),
    ] = False,
    agent: Annotated[
        LocalAgent | None, typer.Option("--agent", help="Run only this review specialist.")
    ] = None,
    no_fixes: Annotated[
        bool, typer.Option("--no-fixes", help="Review without generating replacement code.")
    ] = False,
    max_files: Annotated[
        int, typer.Option("--max-files", min=1, max=1000, help="Maximum source files to load.")
    ] = 100,
    output: Annotated[
        Path | None, typer.Option("--output", help="Save the review report as JSON.")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the complete machine-readable report.")
    ] = False,
) -> None:
    """Review a local folder through the agents, without a PR or GitHub token."""

    from reviewer_ai.folder import load_folder, review_folder

    try:
        settings = get_settings()
        snapshot = load_folder(
            folder, max_files=max_files, max_file_chars=settings.max_syntax_file_chars
        )
        if (
            output is not None
            and output.exists()
            and output.resolve().is_relative_to(snapshot.root)
        ):
            raise ValueError(
                "Report output cannot overwrite an existing file in the reviewed folder"
            )
        report = asyncio.run(
            review_folder(
                snapshot, settings, offline=offline, agent=agent, generate_fixes=not no_fixes
            )
        )
        serialized = report.model_dump_json(indent=2)
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(serialized + "\n", encoding="utf-8")
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        message = str(exc) or (
            "Review timed out" if isinstance(exc, TimeoutError) else type(exc).__name__
        )
        error_console.print(f"[red]Local folder review failed:[/red] {message}")
        raise typer.Exit(code=1) from exc
    for path, reason in report.skipped_files.items():
        error_console.print(f"Skipped {path}: {reason}", markup=False)
    for error in report.reviewer_errors:
        error_console.print(f"Reviewer warning: {error}", markup=False)
    if json_output:
        typer.echo(serialized)
    else:
        console.print(
            f"Reviewed {len(report.reviewed_files)} file(s) "
            f"in {report.batches_reviewed} batch(es). "
            f"Agents: {', '.join(report.selected_reviewers)}",
            markup=False,
        )
        if offline:
            console.print("Offline mode checks syntax only; AI review and code fixes were skipped.")
        _render(report.findings)
        if output is not None:
            console.print(f"JSON report: {output}", markup=False)


@app.command("agent")
def run_agent(
    agent: Annotated[LocalAgent, typer.Argument(help="Run only this agent.")],
    fixture: Annotated[
        Path,
        typer.Option("--fixture", help="JSON with diff, full files, and optional input findings."),
    ],
    response: Annotated[
        Path | None,
        typer.Option("--response", help="Replay a saved model response without API calls."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Save final findings as JSON."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable JSON."),
    ] = False,
) -> None:
    """Run one agent locally, without a pull request or GitHub connection."""

    from reviewer_ai.local import load_fixture, run_local_agent

    try:
        findings = asyncio.run(
            run_local_agent(agent, load_fixture(fixture), get_settings(), response=response)
        )
        serialized = json.dumps([item.model_dump(mode="json") for item in findings], indent=2)
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(serialized + "\n", encoding="utf-8")
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        error_console.print(f"[red]Local agent failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(serialized)
    else:
        _render(findings)
        if output is not None:
            console.print(f"JSON findings: {output}")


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
        error_console.print(f"[red]Evaluation failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    _render_eval_report(report)
    if comparison is not None:
        _render_comparison(comparison)
    console.print(f"JSON report: {output}")


if __name__ == "__main__":
    app()
