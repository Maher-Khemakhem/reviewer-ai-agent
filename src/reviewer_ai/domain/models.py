from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class PullRequestRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    owner: str = Field(min_length=1)
    repo: str = Field(min_length=1)
    number: int = Field(gt=0)

    @classmethod
    def parse(cls, repository: str, number: int) -> PullRequestRef:
        parts = repository.strip().strip("/").split("/")
        if len(parts) != 2 or not all(parts):
            raise ValueError("Repository must use the owner/repo form.")
        return cls(owner=parts[0], repo=parts[1], number=number)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}"


class PullRequestMetadata(BaseModel):
    ref: PullRequestRef
    title: str = ""
    description: str = ""
    author: str = ""
    base_sha: str | None = None
    head_sha: str | None = None
    url: str | None = None


class ChangedLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    file: str
    line: int = Field(gt=0)
    content: str


class ChangedFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    added_lines: tuple[ChangedLine, ...] = ()


class Finding(BaseModel):
    """A specific, evidence-backed issue anchored to a changed line."""

    file: str = Field(min_length=1)
    line: int = Field(gt=0)
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    title: str = Field(min_length=1, max_length=120)
    rationale: str = Field(min_length=1, max_length=1200)
    suggested_fix: str = Field(min_length=1, max_length=1200)

    @field_validator("file")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        return value.replace("\\", "/").removeprefix("./")


class BugReviewOutput(BaseModel):
    findings: list[Finding] = Field(default_factory=list)
