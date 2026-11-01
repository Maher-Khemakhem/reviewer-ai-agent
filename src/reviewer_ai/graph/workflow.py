import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from reviewer_ai.agents.triage import TriageAnalyzer, build_triage_prompt
from reviewer_ai.domain.models import ChangedFile, Finding, FindingCategory, Severity
from reviewer_ai.domain.state import CodeFixState, ReviewState, SpecialistReviewState
from reviewer_ai.github.diff import is_changed_line, parse_changed_files
from reviewer_ai.mcp.github import PullRequestReader

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewLimits:
    max_diff_chars: int
    max_findings: int = 5


_CODE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".go",
    ".java",
    ".js",
    ".jsx",
    ".kt",
    ".kts",
    ".php",
    ".py",
    ".rb",
    ".rs",
    ".scala",
    ".sh",
    ".sql",
    ".swift",
    ".ts",
    ".tsx",
}
_CONFIG_SUFFIXES = {".json", ".toml", ".yaml", ".yml"}
_NON_SOURCE_SUFFIXES = {
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".lock",
    ".md",
    ".pdf",
    ".png",
    ".rst",
    ".svg",
    ".txt",
    ".webp",
}
_SECURITY_SIGNALS = {
    "auth",
    "cookie",
    "cors",
    "credential",
    "crypto",
    "jwt",
    "password",
    "permission",
    "redirect",
    "role",
    "secret",
    "session",
    "shell",
    "sql",
    "token",
    "upload",
}
_PERFORMANCE_SIGNALS = {
    "await ",
    "cache",
    "database",
    "for ",
    "join",
    "query",
    "select ",
    "sleep",
    "sort(",
    "while ",
}
_SEVERITY_ORDER = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
}
_RUNTIME_DEFECT_SIGNALS = {
    "attributeerror",
    "exception",
    "import failure",
    "importerror",
    "indexerror",
    "keyerror",
    "nameerror",
    "runtime error",
    "typeerror",
    "undefined identifier",
    "zerodivisionerror",
}
_TEST_FIX_SIGNALS = {
    "add a test",
    "add tests",
    "assert ",
    "assertion",
    "test case",
    "test coverage",
    "update the test",
}


def _is_test_path(path: str) -> bool:
    normalized = path.casefold().replace("\\", "/")
    name = PurePosixPath(normalized).name
    return (
        "/test/" in f"/{normalized}/"
        or "/tests/" in f"/{normalized}/"
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
    )


def select_reviewers(
    changed_files: list[ChangedFile],
    diff: str,
    available: set[str],
) -> list[str]:
    """Choose useful specialists without spending model calls on irrelevant changes."""

    paths = [item.path.casefold() for item in changed_files if item.added_lines]
    if not paths:
        return []

    selected: list[str] = []
    if "correctness" in available:
        selected.append("correctness")

    reviewable_paths = [
        path
        for path in paths
        if PurePosixPath(path).suffix in _CODE_SUFFIXES | _CONFIG_SUFFIXES
        or path.endswith("dockerfile")
    ]
    production_code = [
        path
        for path in reviewable_paths
        if PurePosixPath(path).suffix in _CODE_SUFFIXES and not _is_test_path(path)
    ]
    syntax_reviewable_paths = [
        path
        for path in paths
        if PurePosixPath(path).suffix not in _NON_SOURCE_SUFFIXES
        and PurePosixPath(path).name not in {"license", "notice"}
    ]
    searchable = f"{' '.join(paths)}\n{diff}".casefold()

    if "syntax" in available and syntax_reviewable_paths:
        selected.append("syntax")
    if "security" in available and (
        reviewable_paths or any(signal in searchable for signal in _SECURITY_SIGNALS)
    ):
        selected.append("security")
    if "tests" in available and production_code:
        selected.append("tests")
    if (
        "performance" in available
        and production_code
        and any(signal in searchable for signal in _PERFORMANCE_SIGNALS)
    ):
        selected.append("performance")

    selected.extend(sorted(available - set(selected) - set(_KNOWN_REVIEWERS)))
    return selected


_KNOWN_REVIEWERS = {
    "correctness",
    "security",
    "syntax",
    "tests",
    "performance",
}


def verify_findings(
    candidates: list[Finding],
    changed_files: list[ChangedFile],
    max_findings: int,
) -> list[Finding]:
    """Apply the final deterministic evidence, confidence, and duplication gate."""

    accepted: dict[tuple[str, int, str], Finding] = {}
    for candidate in candidates:
        finding = _normalize_finding_scope(candidate)
        if finding.confidence < 0.65:
            continue
        if not is_changed_line(changed_files, finding.file, finding.line):
            continue
        normalized_title = " ".join(finding.title.casefold().split())
        key = (finding.file, finding.line, normalized_title)
        previous = accepted.get(key)
        if previous is None or (_SEVERITY_ORDER[finding.severity], -finding.confidence) < (
            _SEVERITY_ORDER[previous.severity],
            -previous.confidence,
        ):
            accepted[key] = finding

    return sorted(
        accepted.values(),
        key=lambda item: (
            _SEVERITY_ORDER[item.severity],
            -item.confidence,
            item.file,
            item.line,
        ),
    )[:max_findings]


def _normalize_finding_scope(finding: Finding) -> Finding:
    """Correct a narrow, high-signal test-specialist scope mistake.

    Model specialists remain probabilistic. A finding that names a concrete runtime
    failure and recommends changing production code is a correctness finding, even
    when the test-coverage specialist produced it.
    """

    if finding.category != FindingCategory.TESTS:
        return finding
    description = f"{finding.title}\n{finding.rationale}".casefold()
    suggested_fix = finding.suggested_fix.casefold()
    if any(signal in description for signal in _RUNTIME_DEFECT_SIGNALS) and not any(
        signal in suggested_fix for signal in _TEST_FIX_SIGNALS
    ):
        return finding.model_copy(update={"category": FindingCategory.CORRECTNESS})
    return finding


def build_review_graph(
    pr_reader: PullRequestReader,
    reviewer_or_reviewers: Any,
    limits: ReviewLimits,
    *,
    code_fixer: Any | None = None,
    triage_analyzer: TriageAnalyzer | None = None,
):
    """Compile the parent graph with routed, parallel specialist subgraphs."""

    reviewers = (
        dict(reviewer_or_reviewers)
        if isinstance(reviewer_or_reviewers, Mapping)
        else {"correctness": reviewer_or_reviewers}
    )
    if not reviewers:
        raise ValueError("At least one reviewer is required")

    async def fetch_pr(state: ReviewState) -> dict[str, object]:
        metadata, full_diff = await asyncio.gather(
            pr_reader.metadata(state.pr),
            pr_reader.diff(state.pr),
        )
        diff = full_diff[: limits.max_diff_chars]
        changed_files = parse_changed_files(diff)
        added_lines = sum(len(changed.added_lines) for changed in changed_files)
        if full_diff.strip() and added_lines == 0:
            logger.warning(
                "Pull request diff contained %d characters but produced no added lines; "
                "model reviewers will not run",
                len(full_diff),
            )
        return {
            "metadata": metadata,
            "diff": diff,
            "changed_files": changed_files,
        }

    async def triage_review(state: ReviewState) -> dict[str, object]:
        available = set(reviewers)
        if triage_analyzer is None:
            return {
                "selected_reviewers": select_reviewers(
                    state.changed_files,
                    state.diff,
                    available,
                )
            }
        try:
            output = await triage_analyzer.analyze(build_triage_prompt(state, available))
        except Exception as exc:
            logger.warning("Triage failed; using deterministic routing: %s", type(exc).__name__)
            return {
                "selected_reviewers": select_reviewers(
                    state.changed_files,
                    state.diff,
                    available,
                ),
                "triage_errors": [type(exc).__name__],
            }
        selected = [name for name in output.reviewers if name in available]
        if "correctness" in available and any(item.added_lines for item in state.changed_files):
            if "correctness" not in selected:
                selected.insert(0, "correctness")
        return {"selected_reviewers": list(dict.fromkeys(selected))}

    def dispatch_reviewers(state: ReviewState) -> list[Send | str]:
        if not state.selected_reviewers:
            return ["verify_findings"]
        return [
            Send("review_selected", {"reviewer": name, "state": state})
            for name in state.selected_reviewers
        ]

    class ReviewerTask(TypedDict):
        reviewer: str
        state: ReviewState

    async def review_selected(task: ReviewerTask) -> dict[str, object]:
        name = task["reviewer"]
        state = task["state"]
        reviewer = reviewers[name]
        if state.metadata is None:
            raise RuntimeError("PR metadata was not loaded")
        try:
            result = await reviewer.ainvoke(
                SpecialistReviewState(
                    metadata=state.metadata,
                    diff=state.diff,
                    changed_files=state.changed_files,
                )
            )
        except Exception as exc:
            return {"reviewer_errors": [f"{name}: {type(exc).__name__}"]}
        raw_findings = (
            result.findings if isinstance(result, SpecialistReviewState) else result["findings"]
        )
        findings = [
            item if isinstance(item, Finding) else Finding.model_validate(item)
            for item in raw_findings
        ]
        return {"candidate_findings": findings}

    async def verify(state: ReviewState) -> dict[str, object]:
        if state.selected_reviewers and len(state.reviewer_errors) == len(state.selected_reviewers):
            failed = ", ".join(state.selected_reviewers)
            raise RuntimeError(f"All selected reviewers failed: {failed}")
        return {
            "findings": verify_findings(
                state.candidate_findings,
                state.changed_files,
                limits.max_findings,
            )
        }

    async def generate_code(state: ReviewState) -> dict[str, object]:
        if code_fixer is None or not state.findings:
            return {}
        if state.metadata is None:
            raise RuntimeError("PR metadata was not loaded")
        result = await code_fixer.ainvoke(
            CodeFixState(
                metadata=state.metadata,
                diff=state.diff,
                changed_files=state.changed_files,
                findings=state.findings,
            )
        )
        raw_findings = result.findings if isinstance(result, CodeFixState) else result["findings"]
        return {
            "findings": [
                item if isinstance(item, Finding) else Finding.model_validate(item)
                for item in raw_findings
            ]
        }

    builder = StateGraph(ReviewState)
    builder.add_node("fetch_pull_request", fetch_pr)
    builder.add_node("triage_review", triage_review)
    builder.add_node("review_selected", review_selected, input_schema=ReviewerTask)
    builder.add_node("verify_findings", verify)
    if code_fixer is not None:
        builder.add_node("generate_code", generate_code)
    builder.add_edge(START, "fetch_pull_request")
    builder.add_edge("fetch_pull_request", "triage_review")
    builder.add_conditional_edges("triage_review", dispatch_reviewers)
    builder.add_edge("review_selected", "verify_findings")
    if code_fixer is None:
        builder.add_edge("verify_findings", END)
    else:
        builder.add_edge("verify_findings", "generate_code")
        builder.add_edge("generate_code", END)
    return builder.compile()
