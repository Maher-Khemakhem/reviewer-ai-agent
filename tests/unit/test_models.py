import pytest

from reviewer_ai.domain.models import PullRequestRef


def test_pull_request_ref_parses_slug() -> None:
    ref = PullRequestRef.parse("octocat/hello-world", 42)

    assert ref.owner == "octocat"
    assert ref.repo == "hello-world"
    assert ref.number == 42
    assert ref.slug == "octocat/hello-world"


@pytest.mark.parametrize("value", ["repo", "owner/repo/extra", "/", ""])
def test_pull_request_ref_rejects_invalid_slug(value: str) -> None:
    with pytest.raises(ValueError, match="owner/repo"):
        PullRequestRef.parse(value, 1)
