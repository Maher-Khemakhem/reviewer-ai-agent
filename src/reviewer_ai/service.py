import asyncio
import logging
from dataclasses import dataclass

from reviewer_ai.agents.specialists import (
    SPECIALISTS,
    CodeFixerLimits,
    CodeFixerOptions,
    GroqCodeFixAnalyzer,
    GroqReviewAnalyzer,
    SpecialistReviewerLimits,
    SyntaxReviewerOptions,
    build_code_fixer,
    build_specialist_reviewer,
    build_syntax_reviewer,
    ruff_correctness_findings,
)
from reviewer_ai.agents.triage import GroqTriageAnalyzer
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import ChangedFile, Finding, PullRequestRef
from reviewer_ai.domain.state import ReviewState
from reviewer_ai.graph.workflow import ReviewLimits, build_review_graph
from reviewer_ai.mcp.github import CachedFileContextReader, GitHubMCPConnection

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewResult:
    findings: list[Finding]
    changed_files: list[ChangedFile]


async def review_pull_request(
    settings: Settings, pr: PullRequestRef, *, github_token: str | None = None
) -> list[Finding]:
    result = await review_pull_request_result(settings, pr, github_token=github_token)
    return result.findings


async def review_pull_request_result(
    settings: Settings, pr: PullRequestRef, *, github_token: str | None = None
) -> ReviewResult:
    analyzer = GroqReviewAnalyzer(
        api_key=settings.require_groq_api_key(),
        model=settings.model,
    )
    triage_analyzer = GroqTriageAnalyzer(
        api_key=settings.require_groq_api_key(),
        model=settings.model,
    )
    code_analyzer = GroqCodeFixAnalyzer(
        api_key=settings.require_groq_api_key(),
        model=settings.model,
    )
    async with GitHubMCPConnection(
        url=settings.github_mcp_url,
        token=github_token if github_token is not None else settings.require_github_token(),
        timeout=settings.tool_timeout_seconds,
        api_url=settings.github_api_url,
        max_diff_chars=settings.max_diff_chars,
        log_diff=settings.log_diff,
    ) as github:
        context_reader = CachedFileContextReader(github.file_context())
        reviewer_limits = SpecialistReviewerLimits(
            max_changed_files=settings.max_changed_files,
            max_context_chars=settings.max_context_chars,
            max_findings=settings.max_findings,
        )
        reviewers = {}
        for name, spec in SPECIALISTS.items():
            if name == "syntax":
                reviewers[name] = build_syntax_reviewer(
                    analyzer,
                    context_reader,
                    reviewer_limits,
                    options=SyntaxReviewerOptions(
                        mode=settings.syntax_mode,
                        max_file_chars=settings.max_syntax_file_chars,
                    ),
                )
            else:
                reviewers[name] = build_specialist_reviewer(
                    analyzer,
                    context_reader,
                    reviewer_limits,
                    spec,
                    static_reviewer=ruff_correctness_findings if name == "correctness" else None,
                )
        code_fixer = build_code_fixer(
            code_analyzer,
            context_reader,
            CodeFixerLimits(
                max_context_chars=settings.max_context_chars,
                max_edits=settings.max_code_edits,
                max_edit_lines=settings.max_code_edit_lines,
            ),
            options=CodeFixerOptions(
                validate_edits=settings.validate_code_edits,
                max_file_chars=settings.max_syntax_file_chars,
            ),
        )
        graph = build_review_graph(
            github.pull_requests(),
            reviewers,
            ReviewLimits(
                max_diff_chars=settings.max_diff_chars,
                max_findings=settings.max_findings,
            ),
            code_fixer=code_fixer,
            triage_analyzer=triage_analyzer,
        )
        result = await asyncio.wait_for(
            graph.ainvoke(
                ReviewState(pr=pr),
                config={
                    "recursion_limit": settings.recursion_limit,
                    "max_concurrency": settings.max_parallel_reviewers,
                },
            ),
            timeout=settings.run_timeout_seconds,
        )
    reviewer_errors = (
        result.reviewer_errors
        if isinstance(result, ReviewState)
        else result.get("reviewer_errors", [])
    )
    if reviewer_errors:
        logger.warning("Review completed with failed specialists: %s", ", ".join(reviewer_errors))
    triage_errors = (
        result.triage_errors
        if isinstance(result, ReviewState)
        else result.get("triage_errors", [])
    )
    if triage_errors:
        logger.warning("Triage completed with fallback routing: %s", ", ".join(triage_errors))
    raw_findings = result.findings if isinstance(result, ReviewState) else result["findings"]
    findings = [
        item if isinstance(item, Finding) else Finding.model_validate(item) for item in raw_findings
    ]
    changed_files = (
        result.changed_files if isinstance(result, ReviewState) else result["changed_files"]
    )
    return ReviewResult(findings=findings, changed_files=changed_files)
