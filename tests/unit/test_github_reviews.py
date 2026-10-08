from reviewer_ai.domain.models import (
    ChangedFile,
    ChangedLine,
    CodeEdit,
    CodeEditValidation,
    Finding,
    FindingCategory,
    PullRequestRef,
    Severity,
)
from reviewer_ai.github.reviews import InlineReviewComment, post_review_results


class FakeReviewWriter:
    def __init__(self) -> None:
        self.bodies: list[str] = []
        self.created: list[tuple[str, list[InlineReviewComment]]] = []

    async def existing_bodies(self, pr: PullRequestRef) -> list[str]:
        return self.bodies

    async def create_review(
        self,
        pr: PullRequestRef,
        body: str,
        comments: list[InlineReviewComment],
    ) -> None:
        self.created.append((body, comments))
        self.bodies.append(body)
        self.bodies.extend(comment.body for comment in comments)


def _finding() -> Finding:
    return Finding(
        file="app.py",
        line=3,
        category=FindingCategory.CORRECTNESS,
        reviewer="correctness",
        severity=Severity.HIGH,
        confidence=0.96,
        title="Empty values cause division by zero",
        rationale="len(values) is zero for an empty collection.",
        suggested_fix="Handle the empty collection before dividing.",
        code_edit=CodeEdit(
            file="app.py",
            start_line=3,
            end_line=3,
            replacement="average = sum(values) / len(values) if values else 0",
            validation=CodeEditValidation.PASSED,
        ),
    )


def _changed_files() -> list[ChangedFile]:
    return [
        ChangedFile(
            path="app.py",
            added_lines=(
                ChangedLine(
                    file="app.py",
                    line=3,
                    content="average = sum(values) / len(values)",
                ),
            ),
        )
    ]


async def test_posts_single_review_with_inline_suggestion() -> None:
    writer = FakeReviewWriter()
    pr = PullRequestRef(owner="demo", repo="repo", number=7)

    result = await post_review_results(writer, pr, [_finding()], _changed_files())

    assert result.posted
    assert result.comments_posted == 1
    assert len(writer.created) == 1
    summary, comments = writer.created[0]
    assert "1 high-confidence finding" in summary
    assert "```suggestion" in comments[0].body
    assert comments[0].path == "app.py"
    assert comments[0].line == 3


async def test_duplicate_finding_and_summary_are_not_posted_again() -> None:
    writer = FakeReviewWriter()
    pr = PullRequestRef(owner="demo", repo="repo", number=7)
    await post_review_results(writer, pr, [_finding()], _changed_files())

    result = await post_review_results(writer, pr, [_finding()], _changed_files())

    assert not result.posted
    assert result.duplicates_skipped == 1
    assert len(writer.created) == 1


async def test_empty_result_posts_explicit_non_guarantee_once() -> None:
    writer = FakeReviewWriter()
    pr = PullRequestRef(owner="demo", repo="repo", number=7)

    first = await post_review_results(writer, pr, [], _changed_files())
    second = await post_review_results(writer, pr, [], _changed_files())

    assert first.posted
    assert not second.posted
    assert "does not prove that the code is correct" in writer.created[0][0]
