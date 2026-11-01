import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reviewer_ai.cli import app
from reviewer_ai.config import Settings
from reviewer_ai.domain.models import CodeEditValidation, FindingCategory
from reviewer_ai.local import LocalAgent, LocalAgentFixture, load_fixture, run_local_agent

ROOT = Path(__file__).parents[2]
FIXTURE = ROOT / "evals" / "local" / "code-fixer.json"
FIX_RESPONSE = ROOT / "evals" / "local" / "code-fixer-response.json"
REVIEW_RESPONSE = ROOT / "evals" / "local" / "review-response.json"


def forbid_remote_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Local replay must not construct a remote client")

    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqCodeFixAnalyzer", forbidden)
    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqReviewAnalyzer", forbidden)
    monkeypatch.setattr("reviewer_ai.mcp.github.GitHubMCPConnection", forbidden)
    monkeypatch.setattr("reviewer_ai.github.reviews.GitHubReviewClient", forbidden)


def test_code_fixer_cli_replays_offline_and_preserves_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_remote_calls(monkeypatch)
    # Local mode must stay local even when posting is enabled in the normal settings.
    monkeypatch.setenv("REVIEWER_POST_COMMENTS", "true")
    original = FIXTURE.read_bytes()
    output = tmp_path / "nested" / "findings.json"

    result = CliRunner().invoke(
        app,
        [
            "agent",
            "code-fixer",
            "--fixture",
            str(FIXTURE),
            "--response",
            str(FIX_RESPONSE),
            "--json",
            "--output",
            str(output),
        ],
    )

    assert result.exit_code == 0, result.output
    findings = json.loads(result.stdout)
    assert findings == json.loads(output.read_text(encoding="utf-8"))
    assert len(findings) == 1
    assert findings[0]["code_edit"]["validation"] == "passed"
    assert findings[0]["code_edit"]["replacement"].endswith("if values else 0")
    assert FIXTURE.read_bytes() == original


async def test_local_replay_rejects_edit_with_broken_syntax(tmp_path: Path) -> None:
    raw = json.loads(FIX_RESPONSE.read_text(encoding="utf-8"))
    raw["fixes"][0]["edit"]["replacement"] = "    return sum(values"
    response = tmp_path / "response.json"
    response.write_text(json.dumps(raw), encoding="utf-8")

    findings = await run_local_agent(
        LocalAgent.CODE_FIXER, load_fixture(FIXTURE), Settings(_env_file=None), response=response
    )

    assert len(findings) == 1
    assert findings[0].code_edit is None


async def test_only_selected_specialist_runs_without_fixer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forbid_remote_calls(monkeypatch)
    findings = await run_local_agent(
        LocalAgent.CORRECTNESS,
        load_fixture(FIXTURE),
        Settings(_env_file=None),
        response=REVIEW_RESPONSE,
    )

    assert len(findings) == 1
    assert findings[0].category == FindingCategory.CORRECTNESS
    assert findings[0].reviewer == "correctness"
    assert findings[0].code_edit is None


async def test_real_mode_uses_only_code_fix_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    from reviewer_ai.domain.models import CodeFixOutput
    from reviewer_ai.local import ReplayCodeFixAnalyzer

    constructed = []

    def adapter(*, api_key: str, model: str) -> ReplayCodeFixAnalyzer:
        constructed.append((api_key, model))
        return ReplayCodeFixAnalyzer(
            CodeFixOutput.model_validate_json(FIX_RESPONSE.read_text(encoding="utf-8"))
        )

    forbid_remote_calls(monkeypatch)
    monkeypatch.setattr("reviewer_ai.agents.specialists.GroqCodeFixAnalyzer", adapter)
    settings = Settings(_env_file=None, GROQ_API_KEY="test-key")

    findings = await run_local_agent(LocalAgent.CODE_FIXER, load_fixture(FIXTURE), settings)

    assert constructed == [("test-key", settings.model)]
    assert findings[0].code_edit.validation == CodeEditValidation.PASSED


@pytest.mark.parametrize("problem", ["missing-file", "mismatched-line", "unchanged-finding"])
def test_fixture_rejects_inconsistent_context(problem: str) -> None:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    if problem == "missing-file":
        raw["files"] = {"other.py": "pass\n"}
    elif problem == "mismatched-line":
        raw["files"]["src/stats.py"] = "def average(values):\n    return 0\n"
    else:
        raw["findings"][0]["line"] = 1

    with pytest.raises(ValueError):
        LocalAgentFixture.model_validate(raw)


def test_code_fixer_cli_reports_missing_findings(tmp_path: Path) -> None:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw.pop("findings")
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(raw), encoding="utf-8")

    result = CliRunner().invoke(
        app, ["agent", "code-fixer", "--fixture", str(fixture), "--response", str(FIX_RESPONSE)]
    )

    assert result.exit_code == 1
    assert "non-empty findings array" in result.output


def test_agent_cli_rejects_unknown_agent() -> None:
    result = CliRunner().invoke(app, ["agent", "unknown", "--fixture", str(FIXTURE)])

    assert result.exit_code == 2
    assert "Invalid value" in result.output
