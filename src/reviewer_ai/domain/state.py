import operator
from typing import Annotated

from pydantic import BaseModel, Field

from reviewer_ai.domain.models import (
    ChangedFile,
    Finding,
    GeneratedFix,
    PullRequestMetadata,
    PullRequestRef,
)


class ReviewState(BaseModel):
    pr: PullRequestRef
    metadata: PullRequestMetadata | None = None
    diff: str = ""
    changed_files: list[ChangedFile] = Field(default_factory=list)
    selected_reviewers: list[str] = Field(default_factory=list)
    triage_errors: Annotated[list[str], operator.add] = Field(default_factory=list)
    candidate_findings: Annotated[list[Finding], operator.add] = Field(default_factory=list)
    reviewer_errors: Annotated[list[str], operator.add] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)


class SpecialistReviewState(BaseModel):
    metadata: PullRequestMetadata
    diff: str
    changed_files: list[ChangedFile]
    file_contexts: dict[str, str] = Field(default_factory=dict)
    findings: list[Finding] = Field(default_factory=list)


class SyntaxReviewState(SpecialistReviewState):
    parser_findings: list[Finding] = Field(default_factory=list)
    model_paths: list[str] = Field(default_factory=list)


class CodeFixState(BaseModel):
    metadata: PullRequestMetadata
    diff: str
    changed_files: list[ChangedFile]
    findings: list[Finding]
    file_contexts: dict[str, str] = Field(default_factory=dict)
    proposed_fixes: list[GeneratedFix] = Field(default_factory=list)


class BugReviewState(SpecialistReviewState):
    """Backward-compatible state name for the original correctness reviewer."""
