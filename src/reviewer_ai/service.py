import asyncio

from reviewer_ai.agents.bug import BugReviewerLimits, GroqBugAnalyzer, build_bug_reviewer
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import Finding, PullRequestRef
from reviewer_ai.domain.state import ReviewState
from reviewer_ai.graph.workflow import ReviewLimits, build_review_graph
from reviewer_ai.mcp.github import GitHubMCPConnection


async def review_pull_request(
    settings: Settings, pr: PullRequestRef, *, github_token: str | None = None
) -> list[Finding]:
    analyzer = GroqBugAnalyzer(
        api_key=settings.require_groq_api_key(),
        model=settings.model,
    )
    async with GitHubMCPConnection(
        url=settings.github_mcp_url,
        token=github_token if github_token is not None else settings.require_github_token(),
        timeout=settings.tool_timeout_seconds,
    ) as github:
        bug_reviewer = build_bug_reviewer(
            analyzer,
            github.file_context(),
            BugReviewerLimits(
                max_changed_files=settings.max_changed_files,
                max_context_chars=settings.max_context_chars,
                max_findings=settings.max_findings,
            ),
        )
        graph = build_review_graph(
            github.pull_requests(),
            bug_reviewer,
            ReviewLimits(max_diff_chars=settings.max_diff_chars),
        )
        result = await asyncio.wait_for(
            graph.ainvoke(
                ReviewState(pr=pr),
                config={"recursion_limit": settings.recursion_limit},
            ),
            timeout=settings.run_timeout_seconds,
        )
    findings = result.findings if isinstance(result, ReviewState) else result["findings"]
    return [
        item if isinstance(item, Finding) else Finding.model_validate(item) for item in findings
    ]
