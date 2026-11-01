import logging

import pytest

from reviewer_ai.agents.specialists import CodeFixerLimits, CodeFixerOptions, build_code_fixer
from reviewer_ai.domain.models import (
    ChangedFile,
    ChangedLine,
    CodeEdit,
    CodeEditValidation,
    CodeFixOutput,
    Finding,
    FindingCategory,
    GeneratedFix,
    PullRequestMetadata,
    PullRequestRef,
    Severity,
)
from reviewer_ai.domain.state import CodeFixState


class FakeContextReader:
    def __init__(self, content: str | None = None) -> None:
        self.content = content or "def authenticate(token):\n    return decode(token)\n"

    async def read(self, pr: PullRequestRef, path: str) -> str:
        return self.content


class FakeCodeAnalyzer:
    def __init__(self, output: CodeFixOutput | list[CodeFixOutput]) -> None:
        self.outputs = output if isinstance(output, list) else [output]
        self.prompt = ""
        self.prompts: list[str] = []

    async def generate(self, prompt: str) -> CodeFixOutput:
        self.prompt = prompt
        self.prompts.append(prompt)
        index = min(len(self.prompts) - 1, len(self.outputs) - 1)
        return self.outputs[index]


def _finding(category: FindingCategory = FindingCategory.SECURITY) -> Finding:
    return Finding(
        file="src/auth.py",
        line=2,
        category=category,
        reviewer=category.value,
        severity=Severity.HIGH,
        confidence=0.95,
        title="Unvalidated token is decoded",
        rationale="An attacker-controlled token reaches the decoder without validation.",
        suggested_fix="Validate the token before decoding it.",
    )


def _state(findings: list[Finding]) -> CodeFixState:
    pr = PullRequestRef(owner="demo", repo="repo", number=4)
    return CodeFixState(
        metadata=PullRequestMetadata(ref=pr, title="Authenticate requests"),
        diff="""--- a/src/auth.py
+++ b/src/auth.py
@@ -1 +1,2 @@
 def authenticate(token):
+    return decode(token)
""",
        changed_files=[
            ChangedFile(
                path="src/auth.py",
                added_lines=(
                    ChangedLine(file="src/auth.py", line=2, content="return decode(token)"),
                ),
            )
        ],
        findings=findings,
    )


async def test_code_fixer_attaches_exact_replacement_code() -> None:
    edit = CodeEdit(
        file="src/auth.py",
        start_line=2,
        end_line=2,
        replacement="    validate(token)\n    return decode(token)",
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]))
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    result = await graph.ainvoke(_state([_finding()]))

    attached = result["findings"][0].code_edit
    assert attached is not None
    assert attached.file == edit.file
    assert attached.start_line == edit.start_line
    assert attached.end_line == edit.end_line
    assert attached.replacement == edit.replacement
    assert attached.validation == CodeEditValidation.PASSED
    assert "exact source code only" in analyzer.prompt
    assert "Unvalidated token is decoded" in analyzer.prompt


async def test_code_fixer_rejects_unrelated_and_test_coverage_edits() -> None:
    unrelated = GeneratedFix(
        finding_index=0,
        edit=CodeEdit(
            file="src/other.py",
            start_line=2,
            end_line=2,
            replacement="safe_value = True",
        ),
    )
    test_edit = GeneratedFix(
        finding_index=1,
        edit=CodeEdit(
            file="src/auth.py",
            start_line=2,
            end_line=2,
            replacement="    return decode(token)",
        ),
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[unrelated, test_edit]))
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    result = await graph.ainvoke(_state([_finding(), _finding(FindingCategory.TESTS)]))

    assert all(finding.code_edit is None for finding in result["findings"])


async def test_code_fixer_drops_edit_that_breaks_syntax(caplog) -> None:
    edit = CodeEdit(
        file="src/auth.py",
        start_line=2,
        end_line=2,
        replacement="    return decode(token",
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]))
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    with caplog.at_level(logging.WARNING):
        result = await graph.ainvoke(_state([_finding()]))

    assert result["findings"][0].code_edit is None
    assert "Dropped generated edit" in caplog.text
    assert "Python parsing failed" in caplog.text


async def test_code_fixer_drops_out_of_range_edit(caplog) -> None:
    edit = CodeEdit(
        file="src/auth.py",
        start_line=2,
        end_line=3,
        replacement="    validate(token)\n    return decode(token)",
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]))
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    with caplog.at_level(logging.WARNING):
        result = await graph.ainvoke(_state([_finding()]))

    assert result["findings"][0].code_edit is None
    assert "range exceeds the 2-line file" in caplog.text


async def test_code_fixer_retries_once_after_empty_response(caplog) -> None:
    edit = CodeEdit(
        file="src/auth.py",
        start_line=2,
        end_line=2,
        replacement="    validate(token)\n    return decode(token)",
    )
    analyzer = FakeCodeAnalyzer(
        [
            CodeFixOutput(),
            CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]),
        ]
    )
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    with caplog.at_level(logging.WARNING):
        result = await graph.ainvoke(_state([_finding()]))

    assert result["findings"][0].code_edit is not None
    assert len(analyzer.prompts) == 2
    assert "Retry requirement" in analyzer.prompts[1]
    assert "retrying once" in caplog.text


async def test_code_fixer_stops_after_one_empty_retry(caplog) -> None:
    analyzer = FakeCodeAnalyzer(CodeFixOutput())
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    with caplog.at_level(logging.WARNING):
        result = await graph.ainvoke(_state([_finding()]))

    assert result["findings"][0].code_edit is None
    assert len(analyzer.prompts) == 2
    assert "no proposals after one retry" in caplog.text


async def test_code_fixer_marks_unsupported_language_validation_unavailable() -> None:
    path = "src/main.zig"
    source = "const value = broken;\n"
    finding = _finding().model_copy(update={"file": path, "line": 1})
    state = CodeFixState(
        metadata=PullRequestMetadata(
            ref=PullRequestRef(owner="demo", repo="repo", number=4),
            title="Fix declaration",
        ),
        diff=f"+++ b/{path}\n@@ -0,0 +1 @@\n+{source}",
        changed_files=[
            ChangedFile(
                path=path,
                added_lines=(ChangedLine(file=path, line=1, content=source.rstrip()),),
            )
        ],
        findings=[finding],
    )
    edit = CodeEdit(
        file=path,
        start_line=1,
        end_line=1,
        replacement="const value = 1;",
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]))
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(source),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    result = await graph.ainvoke(state)

    attached = result["findings"][0].code_edit
    assert attached is not None
    assert attached.validation == CodeEditValidation.UNAVAILABLE


async def test_code_fixer_can_disable_parser_validation() -> None:
    edit = CodeEdit(
        file="src/auth.py",
        start_line=2,
        end_line=2,
        replacement="    return decode(token",
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]))
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
        options=CodeFixerOptions(validate_edits=False),
    )

    result = await graph.ainvoke(_state([_finding()]))

    attached = result["findings"][0].code_edit
    assert attached is not None
    assert attached.validation == CodeEditValidation.DISABLED


async def test_code_fixer_clears_preexisting_unvalidated_test_edit() -> None:
    unvalidated = CodeEdit(
        file="src/auth.py",
        start_line=2,
        end_line=2,
        replacement="    return unsafe_model_edit(token)",
    )
    finding = _finding(FindingCategory.TESTS).model_copy(update={"code_edit": unvalidated})
    analyzer = FakeCodeAnalyzer(CodeFixOutput())
    graph = build_code_fixer(
        analyzer,
        FakeContextReader(),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    result = await graph.ainvoke(_state([finding]))

    assert result["findings"][0].code_edit is None


@pytest.mark.parametrize(
    ("path", "source", "valid", "invalid"),
    [
        (
            "answer.py",
            "def answer():\n    return 1\n",
            "    return 42",
            "    return (",
        ),
        (
            "Answer.java",
            "class Answer {\n    int answer() { return 1; }\n}\n",
            "    int answer() { return 42; }",
            "    int answer() { return 42 }",
        ),
        (
            "answer.cpp",
            "int answer() {\n    return 1;\n}\n",
            "    return 42;",
            "    return 42",
        ),
        (
            "answer.hpp",
            "inline int answer() {\n    return 1;\n}\n",
            "    return 42;",
            "    return 42",
        ),
    ],
)
@pytest.mark.parametrize("malformed", [False, True])
async def test_fixer_validates_python_java_cpp_and_headers(
    path: str, source: str, valid: str, invalid: str, malformed: bool
) -> None:
    finding = _finding(FindingCategory.CORRECTNESS).model_copy(
        update={
            "file": path,
            "line": 2,
            "title": "Incorrect return value",
            "rationale": "The function must return 42 but currently returns 1.",
            "suggested_fix": "Return 42.",
        }
    )
    edit = CodeEdit(
        file=path, start_line=2, end_line=2, replacement=invalid if malformed else valid
    )
    analyzer = FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)]))
    reader = FakeContextReader(source)
    graph = build_code_fixer(
        analyzer,
        reader,
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )
    state = _state([finding]).model_copy(
        update={
            "changed_files": [
                ChangedFile(
                    path=path,
                    added_lines=(ChangedLine(file=path, line=2, content=source.splitlines()[1]),),
                )
            ],
        }
    )

    result = await graph.ainvoke(state)

    attached = result["findings"][0].code_edit
    if malformed:
        assert attached is None
    else:
        assert attached is not None
        assert attached.validation == CodeEditValidation.PASSED
        assert attached.replacement == valid
    assert reader.content == source


async def test_fixer_checks_surrounding_java_file_not_only_replacement() -> None:
    path = "Answer.java"
    source = "class Answer {\n    int answer() { return 1; }\n"  # Missing class brace.
    finding = _finding().model_copy(update={"file": path, "line": 2})
    edit = CodeEdit(
        file=path,
        start_line=2,
        end_line=2,
        replacement="    int answer() { return 42; }",
    )
    graph = build_code_fixer(
        FakeCodeAnalyzer(CodeFixOutput(fixes=[GeneratedFix(finding_index=0, edit=edit)])),
        FakeContextReader(source),
        CodeFixerLimits(max_context_chars=2_000, max_edits=3, max_edit_lines=20),
    )

    result = await graph.ainvoke(_state([finding]))

    assert result["findings"][0].code_edit is None
