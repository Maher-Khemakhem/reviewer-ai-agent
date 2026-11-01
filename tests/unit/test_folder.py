import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reviewer_ai.cli import app
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import (
    CodeEditValidation,
    CodeFixOutput,
    Finding,
    FindingCategory,
    ReviewOutput,
    Severity,
    TriageOutput,
)
from reviewer_ai.folder import _folder_batches, load_folder, review_folder
from reviewer_ai.github.diff import parse_changed_files
from reviewer_ai.local import LocalAgent, ReplayCodeFixAnalyzer, ReplayReviewAnalyzer


def write(root: Path, name: str, source: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def forbid_remote_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Local offline review must not construct a remote client")

    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqReviewAnalyzer", forbidden)
    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqCodeFixAnalyzer", forbidden)
    monkeypatch.setattr("reviewer_ai.mcp.github.GitHubMCPConnection", forbidden)
    monkeypatch.setattr("reviewer_ai.github.reviews.GitHubReviewClient", forbidden)


class SelectAllTriage:
    async def analyze(self, prompt: str) -> TriageOutput:
        return TriageOutput(
            reviewers=["correctness", "syntax", "security", "tests", "performance"]
        )


def test_scan_filters_generated_hidden_binary_and_empty_files(tmp_path: Path) -> None:
    write(tmp_path, "src/main.py", "pass\n")
    write(tmp_path, "src/header.HPP", "int value;\n")
    write(tmp_path, "Dockerfile", "FROM scratch\n")
    write(tmp_path, ".env", "SECRET=private\n")
    write(tmp_path, ".git/config.py", "pass\n")
    write(tmp_path, "node_modules/package/index.js", "hidden()\n")
    write(tmp_path, "reports/old.json", "{}\n")
    write(tmp_path, "empty.py", "\n")
    write(tmp_path, "binary.py", "\0data")
    (tmp_path / "non_utf8.py").write_bytes(b"\xff\xff")
    write(tmp_path, "README.md", "documentation\n")

    snapshot = load_folder(tmp_path)

    assert set(snapshot.files) == {"src/main.py", "src/header.HPP", "Dockerfile"}
    assert set(snapshot.skipped) == {"empty.py", "binary.py", "non_utf8.py"}
    assert snapshot.root == tmp_path.resolve()


def test_scan_honors_file_and_character_limits(tmp_path: Path) -> None:
    write(tmp_path, "a.py", "pass\n")
    write(tmp_path, "b.py", "pass\n")
    write(tmp_path, "c.py", "x = 'too large'\n")

    count_limited = load_folder(tmp_path, max_files=1)
    size_limited = load_folder(tmp_path, max_file_chars=6, max_total_chars=6)

    assert list(count_limited.files) == ["a.py"]
    assert len(count_limited.skipped) == 2
    assert list(size_limited.files) == ["a.py"]
    assert "snapshot size" in size_limited.skipped["b.py"]
    assert "File size" in size_limited.skipped["c.py"]


def test_scan_does_not_follow_source_symlinks(tmp_path: Path) -> None:
    outside = write(tmp_path.parent, f"{tmp_path.name}-outside.py", "private = 1\n")
    write(tmp_path, "real.py", "pass\n")
    link = tmp_path / "linked.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Creating symlinks requires an unavailable OS permission")

    snapshot = load_folder(tmp_path)

    assert set(snapshot.files) == {"real.py"}
    assert "Linked file" in snapshot.skipped["linked.py"]


def test_bom_and_crlf_preserve_source_line_numbers(tmp_path: Path) -> None:
    (tmp_path / "source.py").write_bytes(b"\xef\xbb\xbfvalue = 1\r\nif :\r\n")

    snapshot = load_folder(tmp_path)

    assert snapshot.files["source.py"] == "value = 1\nif :\n"


def test_batches_preserve_every_line_and_respect_limits() -> None:
    source = "++counter;\n++ expression;\n" + "value += 1\n" * 200
    settings = Settings(_env_file=None, max_diff_chars=1000, max_changed_files=1)
    files = {"src dir/main.cpp": source, "next.py": "pass\n"}
    skipped: dict[str, str] = {}

    batches = _folder_batches(files, settings, skipped)
    changed = [item for batch in batches for item in parse_changed_files(batch)]
    added = [
        line for item in changed if item.path == "src dir/main.cpp" for line in item.added_lines
    ]

    assert len(batches) > 1
    assert not skipped
    assert all(len(batch) <= settings.max_diff_chars for batch in batches)
    assert all(len(parse_changed_files(batch)) <= settings.max_changed_files for batch in batches)
    assert [(line.line, line.content) for line in added] == list(
        enumerate(source.splitlines(), start=1)
    )
    assert changed[-1].path == "next.py"


async def test_offline_cli_reports_syntax_and_preserves_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_remote_calls(monkeypatch)
    monkeypatch.setattr("reviewer_ai.cli.get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setenv("REVIEWER_POST_COMMENTS", "true")
    folder = tmp_path / "code"
    original = write(folder, "broken.py", "def broken(:\n    pass\n").read_bytes()
    write(folder, "good.py", "pass\n")
    write(folder, "main.zig", "const value = 1;\n")
    output = tmp_path / "reports" / "result.json"

    # CliRunner executes asyncio.run; run it outside this test's event loop.
    import asyncio

    result = await asyncio.to_thread(
        CliRunner().invoke,
        app,
        ["folder", str(folder), "--offline", "--json", "--output", str(output)],
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report == json.loads(output.read_text(encoding="utf-8"))
    assert report["reviewed_files"] == ["broken.py", "good.py"]
    assert report["selected_reviewers"] == ["syntax"]
    assert report["findings"][0]["source"] == "parser"
    assert report["findings"][0]["file"] == "broken.py"
    assert "main.zig" in report["skipped_files"]
    assert "Skipped main.zig" in result.stderr
    assert (folder / "broken.py").read_bytes() == original


async def test_offline_checks_all_batches_and_late_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_remote_calls(monkeypatch)
    write(tmp_path, "long.py", "value = 1\n" * 300 + "if :\n")
    write(tmp_path, "other.json", '{"value": }\n')
    settings = Settings(_env_file=None, max_diff_chars=1000, max_changed_files=1)

    report = await review_folder(load_folder(tmp_path), settings, offline=True)

    assert report.batches_reviewed > 2
    assert report.reviewed_files == ["long.py", "other.json"]
    assert {(item.file, item.line) for item in report.findings} == {
        ("long.py", 301),
        ("other.json", 1),
    }


async def test_offline_reports_oversized_line_as_skipped(tmp_path: Path) -> None:
    write(tmp_path, "large.py", "x = '" + "a" * 2000 + "'\n")
    write(tmp_path, "normal.py", "pass\n")
    settings = Settings(_env_file=None, max_diff_chars=1000)

    report = await review_folder(load_folder(tmp_path), settings, offline=True)

    assert report.reviewed_files == ["normal.py"]
    assert "REVIEWER_MAX_DIFF_CHARS" in report.skipped_files["large.py"]


def test_cli_cannot_overwrite_target_source(tmp_path: Path) -> None:
    source = write(tmp_path, "app.py", "pass\n")

    result = CliRunner().invoke(
        app, ["folder", str(tmp_path), "--offline", "--output", str(source)]
    )

    assert result.exit_code == 1
    assert "cannot overwrite" in result.output
    assert source.read_text(encoding="utf-8") == "pass\n"


@pytest.mark.parametrize("kind", ["empty", "zig-only", "not-folder"])
def test_cli_rejects_unreviewable_targets(tmp_path: Path, kind: str) -> None:
    target = tmp_path
    if kind == "zig-only":
        write(tmp_path, "main.zig", "const value = 1;\n")
    elif kind == "not-folder":
        target = write(tmp_path, "main.py", "pass\n")

    result = CliRunner().invoke(app, ["folder", str(target), "--offline"])

    assert result.exit_code != 0
    assert "No high-confidence findings" not in result.output


async def test_offline_folder_parses_java_and_cpp_without_model_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_remote_calls(monkeypatch)
    write(tmp_path, "Answer.java", "class Answer {\n    int answer() { return 42 }\n}\n")
    write(tmp_path, "answer.cpp", "int answer() {\n    return 42\n}\n")
    write(tmp_path, "answer.py", "def answer():\n    return 42\n")

    report = await review_folder(load_folder(tmp_path), Settings(_env_file=None), offline=True)

    assert not report.skipped_files
    assert report.reviewed_files == ["Answer.java", "answer.cpp", "answer.py"]
    assert {(finding.file, finding.line) for finding in report.findings} == {
        ("Answer.java", 2),
        ("answer.cpp", 2),
    }
    assert all(finding.source.value == "parser" for finding in report.findings)


@pytest.mark.parametrize("agent", ["security", "code-fixer"])
def test_offline_rejects_model_only_agents(tmp_path: Path, agent: str) -> None:
    write(tmp_path, "app.py", "pass\n")

    result = CliRunner().invoke(app, ["folder", str(tmp_path), "--offline", "--agent", agent])

    assert result.exit_code == 1


def test_ai_mode_requires_only_groq_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "app.py", "pass\n")
    monkeypatch.setattr("reviewer_ai.cli.get_settings", lambda: Settings(_env_file=None))

    result = CliRunner().invoke(app, ["folder", str(tmp_path)])

    assert result.exit_code == 1
    assert "GROQ_API_KEY" in result.output
    assert "GITHUB_TOKEN" not in result.output


async def test_ai_folder_runs_graph_and_validated_fixes_without_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_remote_calls(monkeypatch)
    original = "def average(values):\n    return sum(values) / len(values)\n"
    write(tmp_path, "stats.py", original)
    finding = Finding(
        file="stats.py",
        line=2,
        severity=Severity.HIGH,
        confidence=0.99,
        title="Empty collection causes division by zero",
        rationale="average([]) raises ZeroDivisionError.",
        suggested_fix="Return zero for an empty collection.",
    )
    review_calls: list[str] = []
    fix_calls: list[str] = []

    def review_adapter(*, api_key: str, model: str) -> ReplayReviewAnalyzer:
        review_calls.append(api_key)
        return ReplayReviewAnalyzer(ReviewOutput(findings=[finding]))

    def fix_adapter(*, api_key: str, model: str) -> ReplayCodeFixAnalyzer:
        fix_calls.append(api_key)
        replacement = "    return sum(values) / len(values) if values else 0"
        return ReplayCodeFixAnalyzer(
            CodeFixOutput.model_validate(
                {
                    "fixes": [
                        {
                            "finding_index": 0,
                            "edit": {
                                "file": "stats.py",
                                "start_line": 2,
                                "end_line": 2,
                                "replacement": replacement,
                            },
                        }
                    ],
                }
            )
        )

    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqReviewAnalyzer", review_adapter)
    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqCodeFixAnalyzer", fix_adapter)
    settings = Settings(_env_file=None, GROQ_API_KEY="test-key", post_comments=True)

    report = await review_folder(load_folder(tmp_path), settings, agent=LocalAgent.CORRECTNESS)

    assert review_calls == ["test-key"]
    assert fix_calls == ["test-key"]
    assert report.selected_reviewers == ["correctness"]
    assert report.findings[0].category == FindingCategory.CORRECTNESS
    assert report.findings[0].code_edit.validation == CodeEditValidation.PASSED
    assert (tmp_path / "stats.py").read_text(encoding="utf-8") == original


async def test_full_ai_mode_routes_specialists_without_fixer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_remote_calls(monkeypatch)
    write(tmp_path, "query.py", "def query(values):\n    return [value for value in values]\n")
    monkeypatch.setattr(
        "reviewer_ai.agents.specialists.GroqReviewAnalyzer",
        lambda **kwargs: ReplayReviewAnalyzer(ReviewOutput()),
    )
    monkeypatch.setattr(
        "reviewer_ai.agents.triage.GroqTriageAnalyzer",
        lambda **kwargs: SelectAllTriage(),
    )

    report = await review_folder(
        load_folder(tmp_path),
        Settings(_env_file=None, GROQ_API_KEY="test"),
        generate_fixes=False,
    )

    assert set(report.selected_reviewers) == {
        "correctness",
        "syntax",
        "security",
        "tests",
        "performance",
    }
    assert not report.findings


async def test_report_exposes_partial_specialist_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingAnalyzer:
        async def analyze(self, prompt: str) -> ReviewOutput:
            raise RuntimeError("Model unavailable")

    write(tmp_path, "app.py", "pass\n")
    monkeypatch.setattr(
        "reviewer_ai.agents.specialists.GroqReviewAnalyzer", lambda **kwargs: FailingAnalyzer()
    )

    report = await review_folder(
        load_folder(tmp_path),
        Settings(_env_file=None, GROQ_API_KEY="test"),
        generate_fixes=False,
    )

    assert len(report.reviewer_errors) == 3
    assert report.selected_reviewers == ["correctness", "security", "syntax", "tests"]


async def test_all_selected_specialists_failing_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingAnalyzer:
        async def analyze(self, prompt: str) -> ReviewOutput:
            raise RuntimeError("Model unavailable")

    write(tmp_path, "app.py", "pass\n")
    monkeypatch.setattr(
        "reviewer_ai.agents.specialists.GroqReviewAnalyzer", lambda **kwargs: FailingAnalyzer()
    )

    with pytest.raises(RuntimeError, match="All selected reviewers failed"):
        await review_folder(
            load_folder(tmp_path),
            Settings(_env_file=None, GROQ_API_KEY="test"),
            agent=LocalAgent.SECURITY,
            generate_fixes=False,
        )
