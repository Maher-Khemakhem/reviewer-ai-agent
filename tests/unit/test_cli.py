import pytest
from typer.testing import CliRunner

from reviewer_ai.cli import _run_review, app
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import Finding, PullRequestRef, Severity
from reviewer_ai.github.reviews import GitHubPostingError
from reviewer_ai.service import ReviewResult


def test_review_is_an_explicit_subcommand() -> None:
    result = CliRunner().invoke(app, ["review", "--help"])

    assert result.exit_code == 0
    assert "repository" in result.stdout
    assert "pr_number" in result.stdout


async def test_posting_api_failure_falls_back_to_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    finding = Finding(
        file="app.py",
        line=2,
        severity=Severity.HIGH,
        confidence=0.9,
        title="Broken behavior",
        rationale="The added line always fails.",
        suggested_fix="Correct the added line.",
    )

    async def fake_review(*args: object, **kwargs: object) -> ReviewResult:
        return ReviewResult(findings=[finding], changed_files=[])

    class FailingClient:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def existing_bodies(self, pr: PullRequestRef) -> list[str]:
            raise GitHubPostingError("GitHub API returned HTTP 422")

    monkeypatch.setattr("reviewer_ai.service.review_pull_request_result", fake_review)
    monkeypatch.setattr("reviewer_ai.github.reviews.GitHubReviewClient", FailingClient)
    settings = Settings(
        _env_file=None,
        GROQ_API_KEY="groq",
        GITHUB_TOKEN="read-token",
        REVIEWER_POST_TOKEN="write-token",
        post_comments=True,
    )

    result = await _run_review(settings, PullRequestRef(owner="demo", repo="repo", number=7))

    assert result.findings == [finding]
    assert "HTTP 422" in (result.posting_warning or "")


def test_posting_requires_separate_token() -> None:
    settings = Settings(
        _env_file=None,
        GROQ_API_KEY="groq",
        GITHUB_TOKEN="read-token",
        post_comments=True,
    )

    with pytest.raises(ValueError, match="REVIEWER_POST_TOKEN"):
        settings.require_post_token()
