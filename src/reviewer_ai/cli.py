import asyncio
import json
from dataclasses import dataclass
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from reviewer_ai.config import Settings, get_settings
from reviewer_ai.domain.models import Finding, PullRequestRef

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


if __name__ == "__main__":
    app()
