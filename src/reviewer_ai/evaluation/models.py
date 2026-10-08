from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from reviewer_ai.domain.models import Finding, FindingCategory


class ExpectedFinding(BaseModel):
    model_config = ConfigDict(frozen=True)

    file: str = Field(min_length=1)
    start_line: int = Field(gt=0)
    end_line: int | None = Field(default=None, gt=0)
    category: FindingCategory

    @field_validator("file")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        return value.replace("\\", "/").removeprefix("./")

    @model_validator(mode="after")
    def validate_range(self) -> ExpectedFinding:
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self

    @property
    def final_line(self) -> int:
        return self.end_line or self.start_line


class EvalCase(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2_000)
    diff: str = Field(min_length=1)
    files: dict[str, str] = Field(min_length=1)
    expected_findings: tuple[ExpectedFinding, ...] = ()
    known_clean: bool = False
    tags: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_labels(self) -> EvalCase:
        if self.known_clean and self.expected_findings:
            raise ValueError("known_clean cases cannot contain expected findings")
        missing = {finding.file for finding in self.expected_findings} - self.files.keys()
        if missing:
            raise ValueError(f"Expected finding files are missing from files: {sorted(missing)}")
        return self


class EvalDataset(BaseModel):
    version: int = Field(default=1, ge=1)
    cases: list[EvalCase] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> EvalDataset:
        ids = [case.id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("Evaluation case IDs must be unique")
        return self


class MetricCounts(BaseModel):
    true_positives: int = Field(default=0, ge=0)
    false_positives: int = Field(default=0, ge=0)
    false_negatives: int = Field(default=0, ge=0)
    precision: float = Field(default=0, ge=0, le=1)
    recall: float = Field(default=0, ge=0, le=1)


class UsageMetrics(BaseModel):
    estimated_input_tokens: int = Field(default=0, ge=0)
    estimated_output_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0)


class EvalCaseResult(BaseModel):
    id: str
    known_clean: bool
    tags: tuple[str, ...] = ()
    latency_seconds: float = Field(ge=0)
    expected_count: int = Field(ge=0)
    predicted_count: int = Field(ge=0)
    metrics: MetricCounts
    predictions: list[Finding] = Field(default_factory=list)
    error: str | None = None


class EvalTotals(MetricCounts):
    cases: int = Field(ge=0)
    clean_cases: int = Field(ge=0)
    clean_cases_with_findings: int = Field(ge=0)
    clean_case_false_positive_rate: float = Field(ge=0, le=1)
    total_latency_seconds: float = Field(ge=0)
    average_latency_seconds: float = Field(ge=0)


class EvalReport(BaseModel):
    schema_version: int = 1
    generated_at: datetime
    mode: Literal["fake", "real"]
    dataset: str
    model: str
    totals: EvalTotals
    per_specialist: dict[FindingCategory, MetricCounts]
    usage: UsageMetrics
    cases: list[EvalCaseResult]


class MetricDelta(BaseModel):
    precision: float
    recall: float
    clean_case_false_positive_rate: float
    average_latency_seconds: float
    estimated_cost_usd: float


class EvalComparison(BaseModel):
    baseline: str
    current: str
    delta: MetricDelta
