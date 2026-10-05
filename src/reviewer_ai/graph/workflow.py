import asyncio
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph

from reviewer_ai.domain.state import BugReviewState, ReviewState
from reviewer_ai.github.diff import parse_changed_files
from reviewer_ai.mcp.github import PullRequestReader


@dataclass(frozen=True)
class ReviewLimits:
    max_diff_chars: int


def build_review_graph(pr_reader: PullRequestReader, bug_reviewer: Any, limits: ReviewLimits):
    """Compile the Milestone 1 workflow: fetch PR, then run the bug subgraph."""

    async def fetch_pr(state: ReviewState) -> dict[str, object]:
        metadata, full_diff = await asyncio.gather(
            pr_reader.metadata(state.pr),
            pr_reader.diff(state.pr),
        )
        diff = full_diff[: limits.max_diff_chars]
        return {
            "metadata": metadata,
            "diff": diff,
            "changed_files": parse_changed_files(diff),
        }

    async def review_bugs(state: ReviewState) -> dict[str, object]:
        if state.metadata is None:
            raise RuntimeError("PR metadata was not loaded")
        result = await bug_reviewer.ainvoke(
            BugReviewState(
                metadata=state.metadata,
                diff=state.diff,
                changed_files=state.changed_files,
            )
        )
        findings = result.findings if isinstance(result, BugReviewState) else result["findings"]
        return {"findings": findings}

    builder = StateGraph(ReviewState)
    builder.add_node("fetch_pull_request", fetch_pr)
    builder.add_node("bug_reviewer", review_bugs)
    builder.add_edge(START, "fetch_pull_request")
    builder.add_edge("fetch_pull_request", "bug_reviewer")
    builder.add_edge("bug_reviewer", END)
    return builder.compile()
