"""Compatibility wrapper for the original correctness-reviewer API."""

from reviewer_ai.agents.specialists import (
    SPECIALISTS,
    GroqReviewAnalyzer,
    ReviewAnalyzer,
    SpecialistReviewerLimits,
    build_specialist_reviewer,
)
from reviewer_ai.mcp.github import FileContextReader

BugAnalyzer = ReviewAnalyzer
GroqBugAnalyzer = GroqReviewAnalyzer
BugReviewerLimits = SpecialistReviewerLimits


def build_bug_reviewer(
    analyzer: BugAnalyzer,
    context_reader: FileContextReader,
    limits: BugReviewerLimits,
):
    return build_specialist_reviewer(
        analyzer,
        context_reader,
        limits,
        SPECIALISTS["correctness"],
    )
