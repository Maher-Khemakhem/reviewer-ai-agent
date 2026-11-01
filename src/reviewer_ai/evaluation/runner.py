from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from reviewer_ai.agents.specialists import (
    SPECIALISTS,
    GroqReviewAnalyzer,
    ReviewAnalyzer,
    SpecialistReviewerLimits,
    SyntaxReviewerOptions,
    build_specialist_reviewer,
    build_syntax_reviewer,
)
from reviewer_ai.agents.triage import GroqTriageAnalyzer, TriageAnalyzer
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import (
    Finding,
    FindingCategory,
    PullRequestMetadata,
    PullRequestRef,
    ReviewOutput,
    Severity,
    TriageOutput,
)
from reviewer_ai.domain.state import ReviewState
from reviewer_ai.evaluation.models import (
    EvalCase,
    EvalCaseResult,
    EvalComparison,
    EvalDataset,
    EvalReport,
    EvalTotals,
    ExpectedFinding,
    MetricCounts,
    MetricDelta,
    UsageMetrics,
)
from reviewer_ai.graph.workflow import ReviewLimits, build_review_graph


def load_dataset(path: Path) -> EvalDataset:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read evaluation dataset: {path}") from exc
    try:
        return EvalDataset.model_validate_json(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid evaluation dataset {path}: {exc}") from exc


@dataclass(frozen=True)
class InMemoryPullRequestReader:
    case: EvalCase

    async def metadata(self, pr: PullRequestRef) -> PullRequestMetadata:
        return PullRequestMetadata(
            ref=pr,
            title=f"[{self.case.id}] {self.case.title}",
            description=self.case.description,
            author="eval-dataset",
        )

    async def diff(self, pr: PullRequestRef) -> str:
        return self.case.diff


@dataclass(frozen=True)
class InMemoryFileContextReader:
    case: EvalCase

    async def read(self, pr: PullRequestRef, path: str) -> str:
        try:
            return self.case.files[path]
        except KeyError as exc:
            message = f"Evaluation case {self.case.id} has no file content for {path}"
            raise ValueError(message) from exc


class FakeEvalAnalyzer:
    """Return deterministic labels while exercising the real specialist graphs."""

    def __init__(self, case: EvalCase) -> None:
        self._case = case

    async def analyze(self, prompt: str) -> ReviewOutput:
        category = next(
            (spec.category for spec in SPECIALISTS.values() if f"You are a {spec.role}" in prompt),
            None,
        )
        if category is None:
            return ReviewOutput()
        findings = [
            Finding(
                file=expected.file,
                line=expected.start_line,
                category=expected.category,
                reviewer=expected.category.value,
                severity=Severity.HIGH,
                confidence=0.99,
                title=f"Expected {expected.category.value} evaluation finding",
                rationale=f"Deterministic fake finding for evaluation case {self._case.id}.",
                suggested_fix="Apply the correction described by the evaluation fixture.",
            )
            for expected in self._case.expected_findings
            if expected.category == category
        ]
        return ReviewOutput(findings=findings)


class FakeEvalTriageAnalyzer:
    """Select the specialists represented by each labeled evaluation case."""

    def __init__(self, case: EvalCase) -> None:
        self._case = case

    async def analyze(self, prompt: str) -> TriageOutput:
        reviewers = (
            finding.category.value for finding in self._case.expected_findings
        )
        return TriageOutput(
            reviewers=list(dict.fromkeys(reviewers))
        )


@dataclass
class UsageAccumulator:
    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0


class MeteredAnalyzer:
    def __init__(self, delegate: ReviewAnalyzer, usage: UsageAccumulator) -> None:
        self._delegate = delegate
        self._usage = usage

    async def analyze(self, prompt: str) -> ReviewOutput:
        output = await self._delegate.analyze(prompt)
        self._usage.input_tokens += math.ceil(len(prompt) / 4)
        self._usage.output_tokens += math.ceil(len(output.model_dump_json()) / 4)
        self._usage.model_calls += 1
        return output


class MeteredTriageAnalyzer:
    def __init__(self, delegate: TriageAnalyzer, usage: UsageAccumulator) -> None:
        self._delegate = delegate
        self._usage = usage

    async def analyze(self, prompt: str) -> TriageOutput:
        output = await self._delegate.analyze(prompt)
        self._usage.input_tokens += math.ceil(len(prompt) / 4)
        self._usage.output_tokens += math.ceil(len(output.model_dump_json()) / 4)
        self._usage.model_calls += 1
        return output


def _metric_counts(true_positives: int, false_positives: int, false_negatives: int) -> MetricCounts:
    precision_denominator = true_positives + false_positives
    recall_denominator = true_positives + false_negatives
    return MetricCounts(
        true_positives=true_positives,
        false_positives=false_positives,
        false_negatives=false_negatives,
        precision=true_positives / precision_denominator if precision_denominator else 1.0,
        recall=true_positives / recall_denominator if recall_denominator else 1.0,
    )


def _matches(expected: ExpectedFinding, predicted: Finding) -> bool:
    return (
        expected.file == predicted.file
        and expected.category == predicted.category
        and expected.start_line <= predicted.line <= expected.final_line
    )


def _match_findings(
    expected: tuple[ExpectedFinding, ...],
    predicted: list[Finding],
) -> tuple[list[tuple[int, int]], set[int], set[int]]:
    pairs: list[tuple[int, int]] = []
    unmatched_expected = set(range(len(expected)))
    unmatched_predicted = set(range(len(predicted)))
    for predicted_index, finding in enumerate(predicted):
        expected_index = next(
            (index for index in sorted(unmatched_expected) if _matches(expected[index], finding)),
            None,
        )
        if expected_index is None:
            continue
        pairs.append((expected_index, predicted_index))
        unmatched_expected.remove(expected_index)
        unmatched_predicted.remove(predicted_index)
    return pairs, unmatched_expected, unmatched_predicted


def _build_graph(
    settings: Settings,
    case: EvalCase,
    analyzer: ReviewAnalyzer,
    triage_analyzer: TriageAnalyzer,
):
    context_reader = InMemoryFileContextReader(case)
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
            )
    return build_review_graph(
        InMemoryPullRequestReader(case),
        reviewers,
        ReviewLimits(
            max_diff_chars=settings.max_diff_chars,
            max_findings=settings.max_findings,
        ),
        triage_analyzer=triage_analyzer,
    )


async def run_evaluation(
    dataset: EvalDataset,
    settings: Settings,
    *,
    fake: bool,
    dataset_name: str,
    limit: int | None = None,
) -> EvalReport:
    cases = dataset.cases[:limit] if limit is not None else dataset.cases
    if not cases:
        raise ValueError("The evaluation case limit selected no cases")
    usage = UsageAccumulator()
    real_analyzer = (
        None
        if fake
        else GroqReviewAnalyzer(
            api_key=settings.require_groq_api_key(),
            model=settings.model,
        )
    )
    real_triage_analyzer = (
        None
        if fake
        else GroqTriageAnalyzer(
            api_key=settings.require_groq_api_key(),
            model=settings.model,
        )
    )
    case_results: list[EvalCaseResult] = []
    total_tp = total_fp = total_fn = 0
    specialist_counts = {category: [0, 0, 0] for category in FindingCategory}
    clean_with_findings = 0

    for index, case in enumerate(cases, start=1):
        if fake:
            delegate: ReviewAnalyzer = FakeEvalAnalyzer(case)
            triage_delegate: TriageAnalyzer = FakeEvalTriageAnalyzer(case)
        else:
            assert real_analyzer is not None
            assert real_triage_analyzer is not None
            delegate = real_analyzer
            triage_delegate = real_triage_analyzer
        analyzer = MeteredAnalyzer(delegate, usage)
        triage_analyzer = MeteredTriageAnalyzer(triage_delegate, usage)
        graph = _build_graph(settings, case, analyzer, triage_analyzer)
        pr = PullRequestRef(owner="evaluation", repo="dataset", number=index)
        started = time.perf_counter()
        error: str | None = None
        try:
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
            raw_findings = (
                result.findings if isinstance(result, ReviewState) else result["findings"]
            )
            predictions = [
                finding if isinstance(finding, Finding) else Finding.model_validate(finding)
                for finding in raw_findings
            ]
        except Exception as exc:
            predictions = []
            error = f"{type(exc).__name__}: {exc}"
        latency = time.perf_counter() - started
        pairs, unmatched_expected, unmatched_predicted = _match_findings(
            case.expected_findings,
            predictions,
        )
        tp = len(pairs)
        fp = len(unmatched_predicted)
        fn = len(unmatched_expected)
        total_tp += tp
        total_fp += fp
        total_fn += fn
        for expected_index, _ in pairs:
            specialist_counts[case.expected_findings[expected_index].category][0] += 1
        for expected_index in unmatched_expected:
            specialist_counts[case.expected_findings[expected_index].category][2] += 1
        for predicted_index in unmatched_predicted:
            specialist_counts[predictions[predicted_index].category][1] += 1
        if case.known_clean and predictions:
            clean_with_findings += 1
        case_results.append(
            EvalCaseResult(
                id=case.id,
                known_clean=case.known_clean,
                tags=case.tags,
                latency_seconds=latency,
                expected_count=len(case.expected_findings),
                predicted_count=len(predictions),
                metrics=_metric_counts(tp, fp, fn),
                predictions=predictions,
                error=error,
            )
        )

    clean_cases = sum(case.known_clean for case in cases)
    total_latency = sum(result.latency_seconds for result in case_results)
    estimated_cost = (
        usage.input_tokens * settings.eval_input_cost_per_million
        + usage.output_tokens * settings.eval_output_cost_per_million
    ) / 1_000_000
    totals = _metric_counts(total_tp, total_fp, total_fn)
    return EvalReport(
        generated_at=datetime.now(UTC),
        mode="fake" if fake else "real",
        dataset=dataset_name,
        model="deterministic-fake" if fake else settings.model,
        totals=EvalTotals(
            **totals.model_dump(),
            cases=len(cases),
            clean_cases=clean_cases,
            clean_cases_with_findings=clean_with_findings,
            clean_case_false_positive_rate=(
                clean_with_findings / clean_cases if clean_cases else 0
            ),
            total_latency_seconds=total_latency,
            average_latency_seconds=total_latency / len(cases),
        ),
        per_specialist={
            category: _metric_counts(*counts) for category, counts in specialist_counts.items()
        },
        usage=UsageMetrics(
            estimated_input_tokens=usage.input_tokens,
            estimated_output_tokens=usage.output_tokens,
            estimated_cost_usd=estimated_cost,
            model_calls=usage.model_calls,
        ),
        cases=case_results,
    )


def compare_reports(current: EvalReport, baseline: EvalReport) -> EvalComparison:
    return EvalComparison(
        baseline=f"{baseline.dataset} ({baseline.model})",
        current=f"{current.dataset} ({current.model})",
        delta=MetricDelta(
            precision=current.totals.precision - baseline.totals.precision,
            recall=current.totals.recall - baseline.totals.recall,
            clean_case_false_positive_rate=(
                current.totals.clean_case_false_positive_rate
                - baseline.totals.clean_case_false_positive_rate
            ),
            average_latency_seconds=(
                current.totals.average_latency_seconds - baseline.totals.average_latency_seconds
            ),
            estimated_cost_usd=(
                current.usage.estimated_cost_usd - baseline.usage.estimated_cost_usd
            ),
        ),
    )


def load_report(path: Path) -> EvalReport:
    try:
        return EvalReport.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Could not read baseline report: {path}") from exc
    except ValueError as exc:
        raise ValueError(f"Invalid baseline report {path}: {exc}") from exc


def write_report(path: Path, report: EvalReport) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(report.model_dump(mode="json"), indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise ValueError(f"Could not write evaluation report: {path}") from exc
