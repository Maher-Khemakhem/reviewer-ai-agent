import asyncio
from dataclasses import dataclass
from typing import Literal

from langgraph.graph import END, START, StateGraph

from reviewer_ai.agents.specialists.base import (
    ReviewAnalyzer,
    SpecialistReviewerLimits,
    SpecialistSpec,
    build_review_prompt,
    validate_model_findings,
)
from reviewer_ai.domain.models import (
    ChangedFile,
    Finding,
    FindingCategory,
    FindingSource,
    Severity,
)
from reviewer_ai.domain.state import SpecialistReviewState, SyntaxReviewState
from reviewer_ai.mcp.github import FileContextReader
from reviewer_ai.syntax import DEFAULT_SYNTAX_CHECKERS, SyntaxCheckerRegistry, SyntaxIssue

SPEC = SpecialistSpec(
    name="syntax",
    category=FindingCategory.SYNTAX,
    role="language-aware syntax and compilation reviewer",
    review_rules=(
        "Infer the language from the file path and source context.",
        "Report concrete parser, compiler, malformed-expression, and structural syntax errors.",
        "Explain why the changed code cannot parse or compile in that language.",
        "Do not report style, runtime logic, or speculative build-system concerns.",
    ),
)

SyntaxMode = Literal["hybrid", "parser", "model"]


@dataclass(frozen=True)
class SyntaxReviewerOptions:
    mode: SyntaxMode = "hybrid"
    max_file_chars: int = 500_000


def _last_non_empty_line(source: str) -> int | None:
    for line_number, content in reversed(list(enumerate(source.splitlines(), start=1))):
        if content.strip():
            return line_number
    return None


def anchor_syntax_issue(
    issue: SyntaxIssue,
    changed_file: ChangedFile,
    source: str,
) -> int | None:
    """Anchor a parser error conservatively to a new-side added line."""

    added_lines = {line.line for line in changed_file.added_lines}
    if issue.line in added_lines:
        return issue.line
    if issue.at_eof:
        last_line = _last_non_empty_line(source)
        if last_line is not None and last_line in added_lines and issue.line >= last_line:
            return last_line
    return None


def _parser_finding(path: str, issue: SyntaxIssue, line: int) -> Finding:
    location = f"line {issue.line}"
    if issue.column is not None:
        location += f", column {issue.column}"
    title = f"{issue.language} syntax error: {issue.message}"[:120]
    rationale = (
        f"The deterministic {issue.language} parser rejected {path} at {location}: {issue.message}."
    )[:1200]
    return Finding(
        file=path,
        line=line,
        category=FindingCategory.SYNTAX,
        reviewer=SPEC.name,
        source=FindingSource.PARSER,
        severity=Severity.HIGH,
        confidence=1.0,
        title=title,
        rationale=rationale,
        suggested_fix=(
            "Correct the malformed syntax near this added line and parse the complete file again."
        ),
    )


def build_syntax_reviewer(
    analyzer: ReviewAnalyzer,
    context_reader: FileContextReader,
    limits: SpecialistReviewerLimits,
    *,
    options: SyntaxReviewerOptions | None = None,
    registry: SyntaxCheckerRegistry = DEFAULT_SYNTAX_CHECKERS,
):
    """Compile the deterministic syntax subgraph with an unknown-language model fallback."""

    selected_options = options or SyntaxReviewerOptions()

    async def load_context(state: SyntaxReviewState) -> dict[str, dict[str, str]]:
        selected = sorted(
            (item for item in state.changed_files if item.added_lines),
            key=lambda item: len(item.added_lines),
            reverse=True,
        )[: limits.max_changed_files]
        results = await asyncio.gather(
            *(context_reader.read(state.metadata.ref, item.path) for item in selected),
            return_exceptions=True,
        )
        contexts: dict[str, str] = {}
        for changed, result in zip(selected, results, strict=True):
            if isinstance(result, BaseException):
                continue
            contexts[changed.path] = result
        return {"file_contexts": contexts}

    async def run_parsers(state: SyntaxReviewState) -> dict[str, object]:
        if selected_options.mode == "model":
            return {
                "parser_findings": [],
                "model_paths": list(state.file_contexts),
            }

        changed_by_path = {item.path: item for item in state.changed_files}
        findings: list[Finding] = []
        model_paths: list[str] = []
        for path, source in state.file_contexts.items():
            if len(source) > selected_options.max_file_chars:
                if selected_options.mode == "hybrid":
                    model_paths.append(path)
                continue
            checker = registry.for_path(path)
            if checker is None:
                if selected_options.mode == "hybrid":
                    model_paths.append(path)
                continue
            changed_file = changed_by_path[path]
            for issue in checker.check(path, source):
                line = anchor_syntax_issue(issue, changed_file, source)
                if line is not None:
                    findings.append(_parser_finding(path, issue, line))
                    break
        return {
            "parser_findings": findings,
            "model_paths": model_paths,
        }

    async def run_model_fallback(state: SyntaxReviewState) -> dict[str, list[Finding]]:
        if not state.model_paths:
            return {"findings": state.parser_findings}
        allowed_paths = set(state.model_paths)
        remaining = limits.max_context_chars
        fallback_contexts: dict[str, str] = {}
        for path in state.model_paths:
            if remaining <= 0:
                break
            excerpt = state.file_contexts[path][:remaining]
            fallback_contexts[path] = excerpt
            remaining -= len(excerpt)
        fallback_state = SpecialistReviewState(
            metadata=state.metadata,
            diff=state.diff,
            changed_files=state.changed_files,
            file_contexts=fallback_contexts,
        )
        prompt = (
            "Review syntax only in parser-unsupported files included in the file context.\n"
            + build_review_prompt(fallback_state, SPEC, limits.max_findings)
        )
        output = await analyzer.analyze(prompt)
        model_findings = validate_model_findings(
            output,
            fallback_state,
            SPEC,
            limits.max_findings,
            allowed_paths=allowed_paths,
        )
        return {
            "findings": (state.parser_findings + model_findings)[: limits.max_findings],
        }

    builder = StateGraph(SyntaxReviewState)
    builder.add_node("load_syntax_context", load_context)
    builder.add_node("run_deterministic_syntax_checkers", run_parsers)
    builder.add_node("run_unknown_language_model_fallback", run_model_fallback)
    builder.add_edge(START, "load_syntax_context")
    builder.add_edge("load_syntax_context", "run_deterministic_syntax_checkers")
    builder.add_edge(
        "run_deterministic_syntax_checkers",
        "run_unknown_language_model_fallback",
    )
    builder.add_edge("run_unknown_language_model_fallback", END)
    return builder.compile(checkpointer=False)
