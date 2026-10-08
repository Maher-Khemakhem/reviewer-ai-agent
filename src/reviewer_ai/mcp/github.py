import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool

from reviewer_ai.domain.models import PullRequestMetadata, PullRequestRef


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
        return _as_text(await self._read(pr, "get_diff"))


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
        return _as_text(result)


class GitHubMCPConnection:
    """Read-only GitHub MCP connection with narrow projections for graph nodes."""

    def __init__(self, *, url: str, token: str, timeout: float) -> None:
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
        return MCPPullRequestReader(self._tools["pull_request_read"], self._timeout)

    def file_context(self) -> FileContextReader:
        return MCPFileContextReader(self._tools["get_file_contents"], self._timeout)
