import asyncio
import json
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from reviewer_ai.config import get_settings
from reviewer_ai.domain.models import Finding, PullRequestRef

app = typer.Typer(no_args_is_help=True, help="Precision-first AI pull request reviewer.")
console = Console()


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
    """Review one GitHub pull request without posting comments."""

    # Keep heavyweight provider imports out of root help and command discovery.
    from reviewer_ai.service import review_pull_request

    try:
        pr = PullRequestRef.parse(repository, pr_number)
        findings = asyncio.run(review_pull_request(get_settings(), pr))
    except (ValueError, RuntimeError, TimeoutError) as exc:
        console.print(f"[red]Review failed:[/red] {exc}", stderr=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        console.print(json.dumps([item.model_dump(mode="json") for item in findings], indent=2))
    else:
        _render(findings)


if __name__ == "__main__":
    app()
