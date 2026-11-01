from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingCategory(StrEnum):
    CORRECTNESS = "correctness"
    SYNTAX = "syntax"
    SECURITY = "security"
    TESTS = "tests"
    PERFORMANCE = "performance"


class FindingSource(StrEnum):
    MODEL = "model"
    PARSER = "parser"


class CodeEditValidation(StrEnum):
    DISABLED = "disabled"
    PASSED = "passed"
    UNAVAILABLE = "unavailable"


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


class CodeEdit(BaseModel):
    """An exact replacement for an inclusive range in an existing source file."""

    file: str = Field(min_length=1)
    start_line: int = Field(gt=0)
    end_line: int = Field(gt=0)
    replacement: str = Field(min_length=1, max_length=8_000)
    validation: CodeEditValidation = CodeEditValidation.UNAVAILABLE

    @field_validator("file")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        return value.replace("\\", "/").removeprefix("./")

    @model_validator(mode="after")
    def validate_range(self) -> CodeEdit:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class Finding(BaseModel):
    """A specific, evidence-backed issue anchored to a changed line."""

    file: str = Field(min_length=1)
    line: int = Field(gt=0)
    category: FindingCategory = FindingCategory.CORRECTNESS
    reviewer: str = Field(default="correctness", min_length=1, max_length=40)
    source: FindingSource = FindingSource.MODEL
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    title: str = Field(min_length=1, max_length=120)
    rationale: str = Field(min_length=1, max_length=1200)
    suggested_fix: str = Field(min_length=1, max_length=1200)
    code_edit: CodeEdit | None = None

    @field_validator("file")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        return value.replace("\\", "/").removeprefix("./")


class ReviewOutput(BaseModel):
    findings: list[Finding] = Field(default_factory=list)


class TriageOutput(BaseModel):
    reviewers: list[str] = Field(default_factory=list)
    rationale: dict[str, str] = Field(default_factory=dict)


class BugReviewOutput(ReviewOutput):
    """Backward-compatible name for the original correctness-review output."""


class GeneratedFix(BaseModel):
    finding_index: int = Field(ge=0)
    edit: CodeEdit


class CodeFixOutput(BaseModel):
    fixes: list[GeneratedFix] = Field(default_factory=list)
