from typer.testing import CliRunner

from reviewer_ai.cli import app


def test_review_is_an_explicit_subcommand() -> None:
    result = CliRunner().invoke(app, ["review", "--help"])

    assert result.exit_code == 0
    assert "repository" in result.stdout
    assert "pr_number" in result.stdout
