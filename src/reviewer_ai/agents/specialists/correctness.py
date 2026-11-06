import asyncio
import json
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from reviewer_ai.agents.specialists.base import SpecialistSpec
from reviewer_ai.domain.models import Finding, FindingCategory, FindingSource, Severity
from reviewer_ai.domain.state import SpecialistReviewState

SPEC = SpecialistSpec(
    name="correctness",
    category=FindingCategory.CORRECTNESS,
    role="precision-first correctness reviewer",
    review_rules=(
        "Report only concrete runtime or logic defects caused by this change.",
        "Explain the exact failing input or execution path and observable consequence.",
        "Do not report style, missing tests, security hardening, or generic advice.",
    ),
)


def _ruff_command() -> str:
    executable = shutil.which("ruff")
    if executable is not None:
        return executable
    sibling = Path(sys.executable).parent / "ruff"
    if sibling.exists():
        return str(sibling)
    sibling_exe = sibling.with_suffix(".exe")
    if sibling_exe.exists():
        return str(sibling_exe)
    return "ruff"


async def ruff_correctness_findings(state: SpecialistReviewState) -> list[Finding]:
    """Run Ruff's bug-focused rules against Python context supplied by the review."""

    findings: list[Finding] = []
    for path, source in state.file_contexts.items():
        if PurePosixPath(path).suffix.casefold() not in {".py", ".pyi"}:
            continue
        process = await asyncio.create_subprocess_exec(
            _ruff_command(),
            "check",
            "--stdin-filename",
            path,
            "--select",
            "F821,F823,F811",
            "--output-format",
            "json",
            "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate(source.encode("utf-8"))
        if process.returncode not in {0, 1}:
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Ruff failed for {path}: {message or process.returncode}")
        diagnostics: list[dict[str, Any]] = json.loads(stdout or b"[]")
        for diagnostic in diagnostics:
            line = int(diagnostic["location"]["row"])
            if not any(
                item.path == path and any(added.line == line for added in item.added_lines)
                for item in state.changed_files
            ):
                continue
            code = diagnostic.get("code") or "Ruff"
            message = str(diagnostic["message"])
            findings.append(
                Finding(
                    file=path,
                    line=line,
                    category=FindingCategory.CORRECTNESS,
                    reviewer=SPEC.name,
                    source=FindingSource.PARSER,
                    severity=Severity.HIGH,
                    confidence=1.0,
                    title=f"Ruff {code}: {message}",
                    rationale=f"Ruff detected {code} on this added line: {message}.",
                    suggested_fix="Correct the reported undefined or redefined name.",
                )
            )
    return findings
