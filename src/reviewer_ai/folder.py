"""Review a local source snapshot through the production graph, without GitHub."""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from reviewer_ai.config import Settings
from reviewer_ai.domain.models import Finding, PullRequestMetadata, PullRequestRef, ReviewOutput
from reviewer_ai.local import LocalAgent, LocalFileContextReader, ReplayReviewAnalyzer
from reviewer_ai.syntax import DEFAULT_SYNTAX_CHECKERS

_IGNORED_DIRECTORIES = {
    "node_modules",
    "venv",
    "env",
    "__pycache__",
    "build",
    "dist",
    "target",
    "vendor",
    "coverage",
    "reports",
}
_SOURCE_SUFFIXES = {
    ".c++",
    ".h++",
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".h",
    ".hh",
    ".hpp",
    ".hxx",
    ".cs",
    ".go",
    ".java",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".py",
    ".pyi",
    ".rb",
    ".rs",
    ".php",
    ".kt",
    ".kts",
    ".scala",
    ".swift",
    ".sh",
    ".bash",
    ".ps1",
    ".sql",
    ".lua",
    ".r",
    ".dart",
    ".ex",
    ".exs",
    ".zig",
    ".vue",
    ".svelte",
    ".html",
    ".css",
    ".scss",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".xml",
    ".tf",
    ".cmake",
    ".gradle",
    ".properties",
}
_SOURCE_NAMES = {"dockerfile", "containerfile", "makefile", "cmakelists.txt", "requirements.txt"}


@dataclass(frozen=True)
class FolderSnapshot:
    root: Path
    files: dict[str, str]
    skipped: dict[str, str]


class FolderReviewReport(BaseModel):
    folder: str
    mode: str
    reviewed_files: list[str]
    selected_reviewers: list[str]
    batches_reviewed: int
    skipped_files: dict[str, str] = Field(default_factory=dict)
    reviewer_errors: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)


def load_folder(
    folder: Path,
    *,
    max_files: int = 100,
    max_file_chars: int = 500_000,
    max_total_chars: int = 5_000_000,
) -> FolderSnapshot:
    """Read bounded UTF-8 source files, pruning hidden/generated folders and links."""

    root = folder.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a folder: {root}")
    if min(max_files, max_file_chars, max_total_chars) < 1:
        raise ValueError("Folder scan limits must be positive")
    files: dict[str, str] = {}
    skipped: dict[str, str] = {}
    total_chars = 0

    def walk_error(error: OSError) -> None:
        raise error

    for directory, directories, names in os.walk(root, followlinks=False, onerror=walk_error):
        directories[:] = sorted(
            name
            for name in directories
            if not name.startswith(".")
            and name.casefold() not in _IGNORED_DIRECTORIES
            and not (Path(directory) / name).is_symlink()
            and not (Path(directory) / name).is_junction()
        )
        for name in sorted(names):
            path = Path(directory) / name
            if name.startswith(".") or (
                path.suffix.casefold() not in _SOURCE_SUFFIXES
                and name.casefold() not in _SOURCE_NAMES
            ):
                continue
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                skipped[relative] = "Linked file; not read"
                continue
            if len(files) >= max_files:
                skipped[relative] = f"Folder file limit ({max_files}) reached"
                continue
            if path.stat().st_size > max_file_chars * 4:
                skipped[relative] = "File size limit exceeded"
                continue
            try:
                source = path.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:
                skipped[relative] = "Not UTF-8 text"
                continue
            if "\0" in source:
                skipped[relative] = "Binary content"
                continue
            if not source.strip():
                skipped[relative] = "Empty file"
                continue
            if len(source) > max_file_chars:
                skipped[relative] = "File size limit exceeded"
                continue
            if total_chars + len(source) > max_total_chars:
                skipped[relative] = "Folder snapshot size limit exceeded"
                continue
            files[relative] = source
            total_chars += len(source)
    if not files:
        raise ValueError("No non-empty UTF-8 source/configuration files found in the folder")
    return FolderSnapshot(root=root, files=files, skipped=skipped)


def _source_diffs(path: str, source: str, max_chars: int) -> list[str]:
    """Split long files on line boundaries while preserving real source line numbers."""

    lines = source.splitlines()
    header = f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n"
    # Reserve the longest possible hunk header before packing lines.
    budget = max_chars - len(header) - len(f"@@ -0,0 +{len(lines)},{len(lines)} @@\n")
    if any(len(line) + 2 > budget for line in lines):
        raise ValueError("A source line exceeds REVIEWER_MAX_DIFF_CHARS")
    diffs: list[str] = []
    start = 1
    chunk: list[str] = []
    size = 0
    for line in lines:
        added = f"+{line}\n"
        if chunk and size + len(added) > budget:
            diffs.append(header + f"@@ -0,0 +{start},{len(chunk)} @@\n" + "".join(chunk))
            start += len(chunk)
            chunk, size = [], 0
        chunk.append(added)
        size += len(added)
    if chunk:
        diffs.append(header + f"@@ -0,0 +{start},{len(chunk)} @@\n" + "".join(chunk))
    return diffs


def _folder_batches(
    files: dict[str, str], settings: Settings, skipped: dict[str, str]
) -> list[str]:
    batches: list[str] = []
    current: list[str] = []
    size = 0
    for path, source in files.items():
        try:
            diffs = _source_diffs(path, source, settings.max_diff_chars)
        except ValueError as exc:
            skipped[path] = str(exc)
            continue
        for diff in diffs:
            if current and (
                size + len(diff) > settings.max_diff_chars
                or len(current) >= settings.max_changed_files
            ):
                batches.append("".join(current))
                current, size = [], 0
            current.append(diff)
            size += len(diff)
    if current:
        batches.append("".join(current))
    return batches


class FolderReviewReader:
    def __init__(self, root: Path, diff: str) -> None:
        self.root = root
        self.source_diff = diff

    async def metadata(self, pr: PullRequestRef) -> PullRequestMetadata:
        return PullRequestMetadata(
            ref=pr,
            title=f"Review local folder: {self.root.name}",
            description=(
                "Review this existing source snapshot. All supplied lines are eligible for "
                "findings; the diff is synthetic and does not imply a recent change."
            ),
            author="local",
        )

    async def diff(self, pr: PullRequestRef) -> str:
        return self.source_diff


async def review_folder(
    snapshot: FolderSnapshot,
    settings: Settings,
    *,
    offline: bool = False,
    agent: LocalAgent | None = None,
    generate_fixes: bool = True,
) -> FolderReviewReport:
    """Run existing reviewers and optional in-memory fixes against every eligible batch."""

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
        ruff_correctness_findings,
    )
    from reviewer_ai.agents.triage import GroqTriageAnalyzer
    from reviewer_ai.domain.state import ReviewState
    from reviewer_ai.graph.workflow import ReviewLimits, build_review_graph, verify_findings

    if agent == LocalAgent.CODE_FIXER:
        raise ValueError(
            "Use 'agent code-fixer --fixture' for existing findings; folder reviews "
            "automatically run the fixer after finding issues"
        )
    if offline and agent not in (None, LocalAgent.SYNTAX):
        raise ValueError("Offline folder mode supports only the syntax agent")
    files = dict(snapshot.files)
    skipped = dict(snapshot.skipped)
    if offline:
        for path in list(files):
            if DEFAULT_SYNTAX_CHECKERS.for_path(path) is None:
                skipped[path] = "No deterministic parser; use AI mode to review this language"
                del files[path]
    batches = _folder_batches(files, settings, skipped)
    if not batches:
        raise ValueError(
            "No reviewable files remain; offline parsers support Python, Java, C++, JSON, "
            "YAML and TOML. Check file sizes and REVIEWER_MAX_DIFF_CHARS."
        )
    analyzer = (
        ReplayReviewAnalyzer(ReviewOutput())
        if offline
        else GroqReviewAnalyzer(api_key=settings.require_groq_api_key(), model=settings.model)
    )
    triage_analyzer = None
    if not offline and agent is None:
        triage_analyzer = GroqTriageAnalyzer(
            api_key=settings.require_groq_api_key(),
            model=settings.model,
        )
    context_reader = LocalFileContextReader(files)
    limits = SpecialistReviewerLimits(
        max_changed_files=settings.max_changed_files,
        max_context_chars=settings.max_context_chars,
        max_findings=settings.max_findings,
    )
    names = ["syntax"] if offline else ([agent.value] if agent else list(SPECIALISTS))
    reviewers = {}
    for name in names:
        if name == "syntax":
            reviewers[name] = build_syntax_reviewer(
                analyzer,
                context_reader,
                limits,
                options=SyntaxReviewerOptions(
                    mode="parser" if offline else settings.syntax_mode,
                    max_file_chars=settings.max_syntax_file_chars,
                ),
            )
        else:
            reviewers[name] = build_specialist_reviewer(
                analyzer,
                context_reader,
                limits,
                SPECIALISTS[name],
                static_reviewer=ruff_correctness_findings if name == "correctness" else None,
            )
    fixer = None
    if not offline and generate_fixes:
        fixer = build_code_fixer(
            GroqCodeFixAnalyzer(api_key=settings.require_groq_api_key(), model=settings.model),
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

    async def run_batches() -> FolderReviewReport:
        findings: list[Finding] = []
        changed_files = []
        selected: set[str] = set()
        errors: list[str] = []
        pr = PullRequestRef(owner="local", repo=snapshot.root.name or "folder", number=1)
        for index, diff in enumerate(batches, start=1):
            graph = build_review_graph(
                FolderReviewReader(snapshot.root, diff),
                reviewers,
                ReviewLimits(
                    max_diff_chars=settings.max_diff_chars, max_findings=settings.max_findings
                ),
                code_fixer=fixer,
                triage_analyzer=triage_analyzer,
            )
            result = await graph.ainvoke(
                ReviewState(pr=pr),
                config={
                    "recursion_limit": settings.recursion_limit,
                    "max_concurrency": settings.max_parallel_reviewers,
                },
            )
            findings.extend(Finding.model_validate(item) for item in result["findings"])
            changed_files.extend(result["changed_files"])
            selected.update(result["selected_reviewers"])
            errors.extend(f"Batch {index}: {error}" for error in result["reviewer_errors"])
        return FolderReviewReport(
            folder=str(snapshot.root),
            mode="offline-syntax" if offline else "ai",
            reviewed_files=sorted({item.path for item in changed_files}),
            selected_reviewers=sorted(selected),
            batches_reviewed=len(batches),
            skipped_files=skipped,
            reviewer_errors=errors,
            findings=verify_findings(findings, changed_files, settings.max_findings),
        )

    return await asyncio.wait_for(run_batches(), timeout=settings.run_timeout_seconds)
