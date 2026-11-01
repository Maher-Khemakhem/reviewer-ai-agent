"""Run one production agent against local JSON data, without a GitHub connection."""

import asyncio
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reviewer_ai.config import Settings
from reviewer_ai.domain.models import (
    CodeFixOutput,
    Finding,
    FindingCategory,
    PullRequestMetadata,
    PullRequestRef,
    ReviewOutput,
)
from reviewer_ai.github.diff import is_changed_line, parse_changed_files


class LocalAgent(StrEnum):
    CODE_FIXER = "code-fixer"
    CORRECTNESS = "correctness"
    SYNTAX = "syntax"
    SECURITY = "security"
    TESTS = "tests"
    PERFORMANCE = "performance"


class LocalAgentFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = "Local agent experiment"
    description: str = ""
    diff: str = Field(min_length=1)
    files: dict[str, str] = Field(min_length=1)
    findings: list[Finding] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_context(self) -> LocalAgentFixture:
        changed_files = parse_changed_files(self.diff)
        if not any(changed.added_lines for changed in changed_files):
            raise ValueError("Fixture diff must contain new-side added lines")
        for changed in changed_files:
            if not changed.added_lines:
                continue
            if changed.path not in self.files:
                raise ValueError(f"Fixture is missing full file content for {changed.path}")
            lines = self.files[changed.path].splitlines()
            for added in changed.added_lines:
                if added.line > len(lines) or lines[added.line - 1] != added.content:
                    raise ValueError(
                        f"Diff and full file content disagree at {changed.path}:{added.line}"
                    )
        for finding in self.findings:
            if not is_changed_line(changed_files, finding.file, finding.line):
                raise ValueError(
                    f"Input finding must point to an added line: {finding.file}:{finding.line}"
                )
        return self


def load_fixture(path: Path) -> LocalAgentFixture:
    return LocalAgentFixture.model_validate_json(path.read_text(encoding="utf-8"))


class LocalFileContextReader:
    def __init__(self, files: dict[str, str]) -> None:
        self._files = files

    async def read(self, pr: PullRequestRef, path: str) -> str:
        return self._files[path]


class ReplayReviewAnalyzer:
    def __init__(self, output: ReviewOutput) -> None:
        self._output = output

    async def analyze(self, prompt: str) -> ReviewOutput:
        return self._output


class ReplayCodeFixAnalyzer:
    def __init__(self, output: CodeFixOutput) -> None:
        self._output = output

    async def generate(self, prompt: str) -> CodeFixOutput:
        return self._output


async def run_local_agent(
    agent: LocalAgent,
    fixture: LocalAgentFixture,
    settings: Settings,
    *,
    response: Path | None = None,
) -> list[Finding]:
    """Invoke only the requested subgraph; edits stay in memory.

    A response file replaces the model adapter, including on the fixer's retry.
    Input findings keep their order so replayed finding_index values are stable.
    """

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
    )
    from reviewer_ai.domain.state import CodeFixState, SpecialistReviewState

    diff = fixture.diff[: settings.max_diff_chars]
    changed_files = parse_changed_files(diff)
    if not any(changed.added_lines for changed in changed_files):
        raise ValueError("No added lines remain within REVIEWER_MAX_DIFF_CHARS")
    metadata = PullRequestMetadata(
        ref=PullRequestRef(owner="local", repo="fixture", number=1),
        title=fixture.title,
        description=fixture.description,
        author="local",
    )
    context_reader = LocalFileContextReader(fixture.files)
    raw_response = (
        await asyncio.to_thread(response.read_text, encoding="utf-8") if response else None
    )
    if agent == LocalAgent.CODE_FIXER:
        if not fixture.findings:
            raise ValueError("The code fixer needs a non-empty findings array in the fixture")
        if not any(f.category != FindingCategory.TESTS for f in fixture.findings):
            raise ValueError("The code fixer needs at least one non-test finding")
        for finding in fixture.findings:
            if finding.confidence < 0.65 or not is_changed_line(
                changed_files, finding.file, finding.line
            ):
                raise ValueError(
                    "Code-fixer input findings must pass the added-line/confidence gate"
                )
        code_analyzer = (
            ReplayCodeFixAnalyzer(CodeFixOutput.model_validate_json(raw_response))
            if raw_response is not None
            else GroqCodeFixAnalyzer(api_key=settings.require_groq_api_key(), model=settings.model)
        )
        graph = build_code_fixer(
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
        state = CodeFixState(
            metadata=metadata,
            diff=diff,
            changed_files=changed_files,
            findings=fixture.findings,
        )
    else:
        analyzer = (
            ReplayReviewAnalyzer(ReviewOutput.model_validate_json(raw_response))
            if raw_response is not None
            else GroqReviewAnalyzer(api_key=settings.require_groq_api_key(), model=settings.model)
        )
        limits = SpecialistReviewerLimits(
            max_changed_files=settings.max_changed_files,
            max_context_chars=settings.max_context_chars,
            max_findings=settings.max_findings,
        )
        if agent == LocalAgent.SYNTAX:
            graph = build_syntax_reviewer(
                analyzer,
                context_reader,
                limits,
                options=SyntaxReviewerOptions(
                    mode=settings.syntax_mode,
                    max_file_chars=settings.max_syntax_file_chars,
                ),
            )
        else:
            graph = build_specialist_reviewer(analyzer, context_reader, limits, SPECIALISTS[agent])
        state = SpecialistReviewState(metadata=metadata, diff=diff, changed_files=changed_files)
    result = await asyncio.wait_for(
        graph.ainvoke(state, config={"recursion_limit": settings.recursion_limit}),
        timeout=settings.run_timeout_seconds,
    )
    return [Finding.model_validate(item) for item in result["findings"]]
