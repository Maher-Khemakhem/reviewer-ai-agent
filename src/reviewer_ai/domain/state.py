from pydantic import BaseModel, Field

from reviewer_ai.domain.models import ChangedFile, Finding, PullRequestMetadata, PullRequestRef


class ReviewState(BaseModel):
    pr: PullRequestRef
    metadata: PullRequestMetadata | None = None
    diff: str = ""
    changed_files: list[ChangedFile] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)


class BugReviewState(BaseModel):
    metadata: PullRequestMetadata
    diff: str
    changed_files: list[ChangedFile]
    file_contexts: dict[str, str] = Field(default_factory=dict)
    findings: list[Finding] = Field(default_factory=list)
