import pytest

from reviewer_ai.agents.specialists import SpecialistReviewerLimits
from reviewer_ai.agents.specialists.syntax import (
    SyntaxReviewerOptions,
    build_syntax_reviewer,
)
from reviewer_ai.domain.models import (
    ChangedFile,
    ChangedLine,
    Finding,
    FindingCategory,
    FindingSource,
    PullRequestMetadata,
    PullRequestRef,
    ReviewOutput,
    Severity,
)
from reviewer_ai.domain.state import SyntaxReviewState


class FakeContextReader:
    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    async def read(self, pr: PullRequestRef, path: str) -> str:
        return self.files[path]


class FakeAnalyzer:
    def __init__(self, output: ReviewOutput | None = None) -> None:
        self.output = output or ReviewOutput()
        self.calls = 0
        self.prompt = ""

    async def analyze(self, prompt: str) -> ReviewOutput:
        self.calls += 1
        self.prompt = prompt
        return self.output


def _state(path: str, source: str, added_lines: tuple[int, ...]) -> SyntaxReviewState:
    ref = PullRequestRef(owner="demo", repo="repo", number=8)
    lines = source.splitlines()
    changed = ChangedFile(
        path=path,
        added_lines=tuple(
            ChangedLine(file=path, line=line, content=lines[line - 1]) for line in added_lines
        ),
    )
    return SyntaxReviewState(
        metadata=PullRequestMetadata(ref=ref, title="Change source"),
        diff="\n".join(f"+{lines[line - 1]}" for line in added_lines),
        changed_files=[changed],
    )


def _limits() -> SpecialistReviewerLimits:
    return SpecialistReviewerLimits(
        max_changed_files=3,
        max_context_chars=2_000,
        max_findings=5,
    )


async def test_broken_supported_file_becomes_parser_finding() -> None:
    source = "def greet(name)\n    return name\n"
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({"app.py": source}),
        _limits(),
    )

    result = await graph.ainvoke(_state("app.py", source, (1,)))

    finding = result["findings"][0]
    assert finding.category == FindingCategory.SYNTAX
    assert finding.reviewer == "syntax"
    assert finding.source == FindingSource.PARSER
    assert finding.confidence == 1.0
    assert finding.line == 1
    assert analyzer.calls == 0


async def test_valid_supported_file_does_not_call_model() -> None:
    source = "def greet(name):\n    return name\n"
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({"app.py": source}),
        _limits(),
    )

    result = await graph.ainvoke(_state("app.py", source, (1, 2)))

    assert result["findings"] == []
    assert analyzer.calls == 0


async def test_parser_error_on_unchanged_line_is_ignored() -> None:
    source = "value = (\n# newly added comment\n"
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({"app.py": source}),
        _limits(),
    )

    result = await graph.ainvoke(_state("app.py", source, (2,)))

    assert result["findings"] == []
    assert analyzer.calls == 0


async def test_eof_error_is_anchored_to_last_added_line() -> None:
    source = '{\n  "value": 1\n'
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({"config.json": source}),
        _limits(),
    )

    result = await graph.ainvoke(_state("config.json", source, (2,)))

    assert result["findings"][0].line == 2
    assert result["findings"][0].source == FindingSource.PARSER


async def test_parser_receives_full_file_beyond_model_context_limit() -> None:
    valid_prefix = "value = 1\n" * 20
    source = valid_prefix + "broken = (\n"
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({"app.py": source}),
        SpecialistReviewerLimits(
            max_changed_files=3,
            max_context_chars=10,
            max_findings=5,
        ),
    )

    result = await graph.ainvoke(_state("app.py", source, (21,)))

    assert result["findings"][0].line == 21
    assert result["findings"][0].source == FindingSource.PARSER


async def test_oversized_supported_file_uses_bounded_model_fallback() -> None:
    path = "app.py"
    source = "value = (\n"
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({path: source}),
        _limits(),
        options=SyntaxReviewerOptions(mode="hybrid", max_file_chars=5),
    )

    result = await graph.ainvoke(_state(path, source, (1,)))

    assert result["findings"] == []
    assert analyzer.calls == 1


async def test_unknown_extension_uses_model_fallback() -> None:
    path = "src/main.zig"
    source = "const value = ;\n"
    model_finding = Finding(
        file=path,
        line=1,
        category=FindingCategory.CORRECTNESS,
        reviewer="untrusted",
        source=FindingSource.PARSER,
        severity=Severity.HIGH,
        confidence=0.9,
        title="Missing expression",
        rationale="The declaration has no value.",
        suggested_fix="Provide a value.",
    )
    analyzer = FakeAnalyzer(ReviewOutput(findings=[model_finding]))
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({path: source}),
        _limits(),
    )

    result = await graph.ainvoke(_state(path, source, (1,)))

    finding = result["findings"][0]
    assert finding.category == FindingCategory.SYNTAX
    assert finding.reviewer == "syntax"
    assert finding.source == FindingSource.MODEL
    assert analyzer.calls == 1
    assert source.strip() in analyzer.prompt
    assert "BEGIN_UNTRUSTED_FILE_CONTEXT_" in analyzer.prompt


async def test_parser_mode_skips_unknown_extension() -> None:
    path = "src/main.zig"
    source = "const value = ;\n"
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({path: source}),
        _limits(),
        options=SyntaxReviewerOptions(mode="parser"),
    )

    result = await graph.ainvoke(_state(path, source, (1,)))

    assert result["findings"] == []
    assert analyzer.calls == 0


async def test_model_mode_uses_model_for_supported_file() -> None:
    path = "app.py"
    source = "value = (\n"
    model_finding = Finding(
        file=path,
        line=1,
        severity=Severity.HIGH,
        confidence=0.9,
        title="Unclosed parenthesis",
        rationale="The expression cannot parse.",
        suggested_fix="Close the parenthesis.",
    )
    analyzer = FakeAnalyzer(ReviewOutput(findings=[model_finding]))
    graph = build_syntax_reviewer(
        analyzer,
        FakeContextReader({path: source}),
        _limits(),
        options=SyntaxReviewerOptions(mode="model"),
    )

    result = await graph.ainvoke(_state(path, source, (1,)))

    assert result["findings"][0].source == FindingSource.MODEL
    assert analyzer.calls == 1


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("Answer.java", "class Answer {\n    int answer() { return 42 }\n}\n"),
        ("answer.cpp", "int answer() {\n    return 42\n}\n"),
    ],
)
async def test_java_cpp_syntax_uses_parser_without_model(path: str, source: str) -> None:
    analyzer = FakeAnalyzer()
    graph = build_syntax_reviewer(analyzer, FakeContextReader({path: source}), _limits())

    result = await graph.ainvoke(_state(path, source, (1, 2, 3)))

    assert len(result["findings"]) == 1
    assert result["findings"][0].line == 2
    assert result["findings"][0].source == FindingSource.PARSER
    assert analyzer.calls == 0
