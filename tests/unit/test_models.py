import pytest

from reviewer_ai.domain.models import (
    CodeEdit,
    CodeEditValidation,
    Finding,
    FindingSource,
    PullRequestRef,
    Severity,
)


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


def test_finding_defaults_to_model_source() -> None:
    finding = Finding(
        file="app.py",
        line=1,
        severity=Severity.HIGH,
        confidence=0.9,
        title="Broken behavior",
        rationale="The added line breaks the behavior.",
        suggested_fix="Correct the added line.",
    )

    assert finding.source == FindingSource.MODEL
    assert finding.model_dump(mode="json")["source"] == "model"


def test_code_edit_defaults_to_explicitly_unavailable_validation() -> None:
    edit = CodeEdit(
        file="app.py",
        start_line=1,
        end_line=1,
        replacement="value = 1",
    )

    assert edit.validation == CodeEditValidation.UNAVAILABLE
    assert edit.model_dump(mode="json")["validation"] == "unavailable"
