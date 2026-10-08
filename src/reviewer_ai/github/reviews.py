"""Opt-in GitHub pull-request review publishing through the REST API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from reviewer_ai.domain.models import ChangedFile, Finding, PullRequestRef
from reviewer_ai.github.diff import is_changed_line

_API_VERSION = "2022-11-28"
_MARKER = re.compile(r"<!-- reviewer-ai:(?:finding|summary):([a-f0-9]+) -->")
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class GitHubPostingError(RuntimeError):
    """A safe, token-free description of a GitHub posting failure."""


@dataclass(frozen=True)
class InlineReviewComment:
    path: str
    line: int
    body: str
    start_line: int | None = None

    def payload(self) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "line": self.line,
            "side": "RIGHT",
            "body": self.body,
        }
        if self.start_line is not None and self.start_line != self.line:
            result["start_line"] = self.start_line
            result["start_side"] = "RIGHT"
        return result


@dataclass(frozen=True)
class PostingResult:
    posted: bool
    comments_posted: int = 0
    duplicates_skipped: int = 0


class PullRequestReviewWriter(Protocol):
    async def existing_bodies(self, pr: PullRequestRef) -> list[str]: ...

    async def create_review(
        self,
        pr: PullRequestRef,
        body: str,
        comments: list[InlineReviewComment],
    ) -> None: ...


class GitHubReviewClient:
    """Small async wrapper around the REST endpoints needed for PR reviews."""

    def __init__(
        self,
        *,
        token: str,
        timeout: float,
        api_url: str = "https://api.github.com",
    ) -> None:
        if not token:
            raise ValueError("A GitHub posting token is required")
        self._token = token
        self._timeout = timeout
        self._api_url = api_url.rstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
    ) -> Any:
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            f"{self._api_url}{path}",
            data=data,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "reviewer-ai-agent",
                "X-GitHub-Api-Version": _API_VERSION,
            },
            method=method,
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES)
        except HTTPError as exc:
            raise GitHubPostingError(f"GitHub API returned HTTP {exc.code}") from exc
        except (TimeoutError, URLError) as exc:
            raise GitHubPostingError("GitHub API request failed") from exc
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise GitHubPostingError("GitHub API returned an invalid response") from exc

    async def _get_bodies(self, path: str) -> list[str]:
        bodies: list[str] = []
        page = 1
        while True:
            data = await asyncio.to_thread(
                self._request,
                "GET",
                f"{path}?per_page=100&page={page}",
            )
            if not isinstance(data, list):
                raise GitHubPostingError("GitHub API returned an unexpected response")
            bodies.extend(
                item["body"]
                for item in data
                if isinstance(item, dict) and isinstance(item.get("body"), str)
            )
            if len(data) < 100:
                return bodies
            page += 1

    async def existing_bodies(self, pr: PullRequestRef) -> list[str]:
        root = f"/repos/{quote(pr.owner, safe='')}/{quote(pr.repo, safe='')}"
        review_bodies, comment_bodies = await asyncio.gather(
            self._get_bodies(f"{root}/pulls/{pr.number}/reviews"),
            self._get_bodies(f"{root}/pulls/{pr.number}/comments"),
        )
        return review_bodies + comment_bodies

    async def create_review(
        self,
        pr: PullRequestRef,
        body: str,
        comments: list[InlineReviewComment],
    ) -> None:
        repository = f"/repos/{quote(pr.owner, safe='')}/{quote(pr.repo, safe='')}"
        path = f"{repository}/pulls/{pr.number}/reviews"
        payload: dict[str, object] = {
            "body": body,
            "event": "COMMENT",
            "comments": [comment.payload() for comment in comments],
        }
        await asyncio.to_thread(self._request, "POST", path, payload)


def _fingerprint(finding: Finding) -> str:
    identity = {
        "category": finding.category.value,
        "file": finding.file,
        "line": finding.line,
        "title": " ".join(finding.title.casefold().split()),
    }
    serialized = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()[:20]


def _summary_fingerprint(findings: list[Finding]) -> str:
    fingerprints = ",".join(sorted(_fingerprint(finding) for finding in findings)) or "empty"
    return hashlib.sha256(fingerprints.encode()).hexdigest()[:20]


def _existing_markers(bodies: list[str]) -> set[str]:
    return {match.group(1) for body in bodies for match in _MARKER.finditer(body)}


def _suggestion_range_is_commentable(
    finding: Finding,
    changed_files: list[ChangedFile],
) -> bool:
    edit = finding.code_edit
    return bool(
        edit is not None
        and edit.file == finding.file
        and all(
            is_changed_line(changed_files, edit.file, line)
            for line in range(edit.start_line, edit.end_line + 1)
        )
    )


def _inline_comment(finding: Finding, changed_files: list[ChangedFile]) -> InlineReviewComment:
    fingerprint = _fingerprint(finding)
    body = (
        f"**{finding.severity.value.upper()}: {finding.title}**\n\n"
        f"{finding.rationale}\n\n"
        f"Suggested fix: {finding.suggested_fix}"
    )
    if _suggestion_range_is_commentable(finding, changed_files):
        edit = finding.code_edit
        assert edit is not None
        body += f"\n\n```suggestion\n{edit.replacement}\n```"
        line = edit.end_line
        start_line = edit.start_line
    else:
        line = finding.line
        start_line = None
    body += f"\n\n<!-- reviewer-ai:finding:{fingerprint} -->"
    return InlineReviewComment(
        path=finding.file,
        line=line,
        start_line=start_line,
        body=body,
    )


def _summary(findings: list[Finding]) -> str:
    marker = _summary_fingerprint(findings)
    if not findings:
        message = (
            "Reviewer AI found no high-confidence findings. "
            "This does not prove that the code is correct."
        )
    else:
        message = (
            f"Reviewer AI found {len(findings)} high-confidence "
            f"finding{'s' if len(findings) != 1 else ''}. "
            "Inline comments are non-blocking and should be verified by a human."
        )
    return f"{message}\n\n<!-- reviewer-ai:summary:{marker} -->"


async def post_review_results(
    writer: PullRequestReviewWriter,
    pr: PullRequestRef,
    findings: list[Finding],
    changed_files: list[ChangedFile],
) -> PostingResult:
    """Post one idempotent, non-blocking review for findings not already present."""

    existing = _existing_markers(await writer.existing_bodies(pr))
    comments = [
        _inline_comment(finding, changed_files)
        for finding in findings
        if _fingerprint(finding) not in existing
    ]
    duplicate_count = len(findings) - len(comments)
    summary_fingerprint = _summary_fingerprint(findings)
    if not comments and summary_fingerprint in existing:
        return PostingResult(posted=False, duplicates_skipped=duplicate_count)
    await writer.create_review(pr, _summary(findings), comments)
    return PostingResult(
        posted=True,
        comments_posted=len(comments),
        duplicates_skipped=duplicate_count,
    )
