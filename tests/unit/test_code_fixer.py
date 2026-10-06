from reviewer_ai.agents.specialists import CodeFixerLimits, build_code_fixer
from reviewer_ai.domain.models import (
    ChangedFile,
    ChangedLine,
    CodeEdit,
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
    async def read(self, pr: PullRequestRef, path: str) -> str:
        return "def authenticate(token):\n    return decode(token)\n"


class FakeCodeAnalyzer:
    def __init__(self, output: CodeFixOutput) -> None:
        self.output = output
        self.prompt = ""

    async def generate(self, prompt: str) -> CodeFixOutput:
        self.prompt = prompt
        return self.output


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

    assert result["findings"][0].code_edit == edit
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
