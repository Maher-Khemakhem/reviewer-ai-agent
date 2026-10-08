import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool

from reviewer_ai.domain.models import PullRequestMetadata, PullRequestRef

logger = logging.getLogger(__name__)


class PullRequestReader(Protocol):
    async def metadata(self, pr: PullRequestRef) -> PullRequestMetadata: ...

    async def diff(self, pr: PullRequestRef) -> str: ...


class FileContextReader(Protocol):
    async def read(self, pr: PullRequestRef, path: str) -> str: ...


class CachedFileContextReader:
    """Deduplicate file reads shared by concurrently running specialist subgraphs."""

    def __init__(self, delegate: FileContextReader) -> None:
        self._delegate = delegate
        self._tasks: dict[tuple[str, int, str], asyncio.Task[str]] = {}
        self._lock = asyncio.Lock()

    async def read(self, pr: PullRequestRef, path: str) -> str:
        key = (pr.slug, pr.number, path)
        async with self._lock:
            task = self._tasks.get(key)
            if task is None:
                task = asyncio.create_task(self._delegate.read(pr, path))
                self._tasks[key] = task
        return await task


def _logical_tool_name(name: str) -> str:
    return name.removeprefix("github_")


def select_tools(tools: Sequence[BaseTool], allowed: set[str]) -> dict[str, BaseTool]:
    """Return exactly the allowlisted tools and fail closed if any are unavailable."""

    selected = {
        _logical_tool_name(tool.name): tool
        for tool in tools
        if _logical_tool_name(tool.name) in allowed
    }
    missing = allowed - selected.keys()
    if missing:
        raise RuntimeError(f"GitHub MCP server is missing required tools: {sorted(missing)}")
    return selected


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, Mapping):
        if isinstance(value.get("text"), str):
            return value["text"]
        if value.get("content") is not None:
            return _as_text(value["content"])
        if value.get("artifact") is not None:
            return _as_text(value["artifact"])
        if value.get("structured_content") is not None:
            return json.dumps(value["structured_content"], ensure_ascii=False)
        return json.dumps(value, ensure_ascii=False, default=str)
    text = getattr(value, "text", None)
    if isinstance(text, str):
        return text
    content = getattr(value, "content", None)
    if content is not None and content is not value:
        return _as_text(content)
    artifact = getattr(value, "artifact", None)
    if artifact is not None:
        return _as_text(artifact)
    structured_content = getattr(value, "structured_content", None)
    if structured_content is not None:
        return json.dumps(structured_content, ensure_ascii=False, default=str)
    if isinstance(value, Sequence):
        return "\n".join(_as_text(item) for item in value)
    return str(value)


def _looks_like_unified_diff(value: str) -> bool:
    return value.startswith("diff --git ") or "\ndiff --git " in value


def _unwrap_diff(value: Any) -> str:
    text = _as_text(value)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(parsed, Mapping) and isinstance(parsed.get("diff"), str):
        return parsed["diff"]
    return text


def _text_parts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, bytes):
        return [value.decode("utf-8", errors="replace")]
    if isinstance(value, Mapping):
        content = value.get("content")
        if content is not None:
            return _text_parts(content)
        text = value.get("text")
        return [text] if isinstance(text, str) else []
    content = getattr(value, "content", None)
    if content is not None and content is not value:
        return _text_parts(content)
    text = getattr(value, "text", None)
    if isinstance(text, str):
        return [text]
    if isinstance(value, Sequence):
        parts: list[str] = []
        for item in value:
            parts.extend(_text_parts(item))
        return parts
    return []


def _unwrap_file_content(value: Any) -> str:
    parts = _text_parts(value)
    source_parts = [
        part
        for part in parts
        if not part.lstrip().casefold().startswith("successfully downloaded text file")
    ]
    if source_parts:
        return "\n".join(source_parts)
    return _as_text(value)


def _log_diff_payload(source: str, value: str, max_chars: int) -> None:
    displayed = value[:max_chars]
    truncated = len(value) > len(displayed)
    lines = displayed.splitlines() or [""]
    safe_payload = "\n".join(f"DIFF | {line}" for line in lines)
    logger.warning(
        "Reviewer diff debug: %s (%d characters%s)\n%s",
        source,
        len(value),
        ", truncated" if truncated else "",
        safe_payload,
    )


def _fetch_rest_diff(
    pr: PullRequestRef,
    *,
    token: str,
    api_url: str,
    timeout: float,
    max_bytes: int,
) -> str:
    owner = quote(pr.owner, safe="")
    repo = quote(pr.repo, safe="")
    request = Request(
        f"{api_url.rstrip('/')}/repos/{owner}/{repo}/pulls/{pr.number}",
        headers={
            "Accept": "application/vnd.github.diff",
            "Authorization": f"Bearer {token}",
            "User-Agent": "reviewer-ai-agent",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read(max_bytes).decode("utf-8", errors="replace")
    except HTTPError as error:
        raise RuntimeError(f"GitHub REST diff fallback failed with HTTP {error.code}") from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError("GitHub REST diff fallback could not reach GitHub") from error


async def _invoke(
    tool: BaseTool,
    arguments: dict[str, Any],
    timeout_seconds: float,
) -> Any:
    async with asyncio.timeout(timeout_seconds):
        return await tool.ainvoke(arguments)


def _json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    text = _as_text(raw).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


@dataclass(frozen=True)
class MCPPullRequestReader:
    tool: BaseTool
    timeout: float
    token: str
    api_url: str
    max_diff_chars: int
    log_diff: bool = False

    async def _read(self, pr: PullRequestRef, method: str) -> Any:
        return await _invoke(
            self.tool,
            {
                "method": method,
                "owner": pr.owner,
                "repo": pr.repo,
                "pullNumber": pr.number,
            },
            self.timeout,
        )

    async def metadata(self, pr: PullRequestRef) -> PullRequestMetadata:
        raw = await self._read(pr, "get")
        data = _json_object(raw)
        user = data.get("user") if isinstance(data.get("user"), Mapping) else {}
        base = data.get("base") if isinstance(data.get("base"), Mapping) else {}
        head = data.get("head") if isinstance(data.get("head"), Mapping) else {}
        return PullRequestMetadata(
            ref=pr,
            title=str(data.get("title", "")),
            description=str(data.get("body") or ""),
            author=str(user.get("login", "")),
            base_sha=str(base.get("sha")) if base.get("sha") else None,
            head_sha=str(head.get("sha")) if head.get("sha") else None,
            url=str(data.get("html_url")) if data.get("html_url") else None,
        )

    async def diff(self, pr: PullRequestRef) -> str:
        result = _unwrap_diff(await self._read(pr, "get_diff"))
        if self.log_diff:
            _log_diff_payload("GitHub MCP get_diff response", result, self.max_diff_chars)
        if not result or _looks_like_unified_diff(result):
            return result

        logger.warning(
            "GitHub MCP did not return a unified pull-request diff; "
            "using the read-only GitHub REST fallback"
        )
        fallback = await asyncio.to_thread(
            _fetch_rest_diff,
            pr,
            token=self.token,
            api_url=self.api_url,
            timeout=self.timeout,
            max_bytes=self.max_diff_chars + 1,
        )
        if self.log_diff:
            _log_diff_payload("GitHub REST fallback diff", fallback, self.max_diff_chars)
        return fallback


@dataclass(frozen=True)
class MCPFileContextReader:
    tool: BaseTool
    timeout: float

    async def read(self, pr: PullRequestRef, path: str) -> str:
        result = await _invoke(
            self.tool,
            {
                "owner": pr.owner,
                "repo": pr.repo,
                "path": path,
                "ref": f"refs/pull/{pr.number}/head",
            },
            self.timeout,
        )
        return _unwrap_file_content(result)


class GitHubMCPConnection:
    """Read-only GitHub MCP connection with narrow projections for graph nodes."""

    def __init__(
        self,
        *,
        url: str,
        token: str,
        timeout: float,
        api_url: str = "https://api.github.com",
        max_diff_chars: int = 100_000,
        log_diff: bool = False,
    ) -> None:
        self._target = {
            "mcpServers": {
                "github": {
                    "url": url,
                    "headers": {
                        "Authorization": f"Bearer {token}",
                        "X-MCP-Readonly": "true",
                        "X-MCP-Toolsets": "pull_requests,repos",
                    },
                }
            }
        }
        self._timeout = timeout
        self._token = token
        self._api_url = api_url
        self._max_diff_chars = max_diff_chars
        self._log_diff = log_diff
        self._adapter: MCPAdapter | None = None
        self._tools: dict[str, BaseTool] = {}

    async def __aenter__(self) -> GitHubMCPConnection:
        self._adapter = MCPAdapter(self._target)
        await self._adapter.__aenter__()
        discovered = await asyncio.wait_for(self._adapter.list_tools(), timeout=self._timeout)
        self._tools = select_tools(discovered, {"pull_request_read", "get_file_contents"})
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._adapter is not None:
            await self._adapter.__aexit__(exc_type, exc, traceback)

    def pull_requests(self) -> PullRequestReader:
        return MCPPullRequestReader(
            self._tools["pull_request_read"],
            self._timeout,
            self._token,
            self._api_url,
            self._max_diff_chars,
            self._log_diff,
        )

    def file_context(self) -> FileContextReader:
        return MCPFileContextReader(self._tools["get_file_contents"], self._timeout)
