from reviewer_ai.agents.bug import BugReviewerLimits, build_bug_reviewer
from reviewer_ai.domain.models import BugReviewOutput, PullRequestMetadata, PullRequestRef
from reviewer_ai.domain.state import ReviewState
from reviewer_ai.graph.workflow import ReviewLimits, build_review_graph


class FakePullRequestReader:
    async def metadata(self, pr: PullRequestRef) -> PullRequestMetadata:
        return PullRequestMetadata(ref=pr, title="Small fix")

    async def diff(self, pr: PullRequestRef) -> str:
        return """--- a/app.py
+++ b/app.py
@@ -1 +1,2 @@
 value = 1
+result = value + 1
"""


class FakeContextReader:
    async def read(self, pr: PullRequestRef, path: str) -> str:
        return "value = 1\nresult = value + 1\n"


class EmptyAnalyzer:
    async def analyze(self, prompt: str) -> BugReviewOutput:
        return BugReviewOutput()


async def test_end_to_end_graph_fetches_and_reviews() -> None:
    bug_graph = build_bug_reviewer(
        EmptyAnalyzer(),
        FakeContextReader(),
        BugReviewerLimits(max_changed_files=3, max_context_chars=2_000, max_findings=5),
    )
    graph = build_review_graph(
        FakePullRequestReader(), bug_graph, ReviewLimits(max_diff_chars=5_000)
    )

    result = await graph.ainvoke(
        ReviewState(pr=PullRequestRef(owner="demo", repo="repo", number=3)),
        config={"recursion_limit": 8},
    )

    assert result["metadata"].title == "Small fix"
    assert result["changed_files"][0].path == "app.py"
    assert result["findings"] == []
