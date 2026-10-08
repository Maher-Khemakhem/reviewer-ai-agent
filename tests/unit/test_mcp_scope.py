import json
from dataclasses import dataclass
from typing import Any, cast

import pytest
from langchain_core.tools import BaseTool, tool

from reviewer_ai.domain.models import PullRequestRef
from reviewer_ai.mcp import github
from reviewer_ai.mcp.github import (
    MCPFileContextReader,
    MCPPullRequestReader,
    _as_text,
    select_tools,
)

DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-value = 1
+value = 2
"""


@dataclass
class TextContent:
    text: str


@dataclass
class ToolResult:
    content: list[Any]


class FakePullRequestTool:
    def __init__(self, result: str) -> None:
        self.result = result

    async def ainvoke(self, arguments: dict[str, Any]) -> str:
        return self.result


class FakeToolResult:
    def __init__(self, result: Any) -> None:
        self.result = result

    async def ainvoke(self, arguments: dict[str, Any]) -> Any:
        return self.result


@tool
def github_pull_request_read() -> str:
    """Read one pull request."""

    return "ok"


@tool
def github_get_file_contents() -> str:
    """Read file contents."""

    return "ok"


@tool
def github_create_issue() -> str:
    """A write tool that must never be selected."""

    return "bad"


def test_select_tools_exposes_only_allowlist() -> None:
    tools = cast(
        list[BaseTool],
        [github_pull_request_read, github_get_file_contents, github_create_issue],
    )

    selected = select_tools(tools, {"pull_request_read", "get_file_contents"})

    assert set(selected) == {"pull_request_read", "get_file_contents"}


def test_select_tools_fails_closed_when_required_tool_is_missing() -> None:
    with pytest.raises(RuntimeError, match="get_file_contents"):
        select_tools(cast(list[BaseTool], [github_pull_request_read]), {"get_file_contents"})


def test_as_text_extracts_object_based_mcp_text_content() -> None:
    result = ToolResult(content=[TextContent(text=DIFF)])

    assert _as_text(result) == DIFF


def test_as_text_extracts_mapping_based_mcp_text_content() -> None:
    result = {"content": [{"type": "text", "text": DIFF}], "isError": False}

    assert _as_text(result) == DIFF


@pytest.mark.asyncio
async def test_pull_request_reader_uses_mcp_unified_diff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_fallback(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("REST fallback should not run for a unified MCP diff")

    monkeypatch.setattr(github, "_fetch_rest_diff", unexpected_fallback)
    reader = MCPPullRequestReader(
        cast(BaseTool, FakePullRequestTool(DIFF)),
        1,
        "read-token",
        "https://api.github.test",
        10_000,
    )

    result = await reader.diff(PullRequestRef(owner="owner", repo="repo", number=7))

    assert result == DIFF


@pytest.mark.asyncio
async def test_pull_request_reader_unwraps_json_diff_without_rest_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_fallback(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("REST fallback should not run for a wrapped MCP diff")

    monkeypatch.setattr(github, "_fetch_rest_diff", unexpected_fallback)
    reader = MCPPullRequestReader(
        cast(BaseTool, FakePullRequestTool(json.dumps({"diff": DIFF}))),
        1,
        "read-token",
        "https://api.github.test",
        10_000,
    )

    result = await reader.diff(PullRequestRef(owner="owner", repo="repo", number=7))

    assert result == DIFF


@pytest.mark.asyncio
async def test_file_reader_discards_mcp_download_status_text() -> None:
    source = '"""A module."""\n\nvalue = [1, 2]\n'
    tool_result = [
        {
            "type": "text",
            "text": "successfully downloaded text file (SHA: abc123)",
        },
        {"type": "text", "text": source},
    ]
    reader = MCPFileContextReader(cast(BaseTool, FakeToolResult(tool_result)), 1)

    result = await reader.read(
        PullRequestRef(owner="owner", repo="repo", number=7),
        "app.py",
    )

    assert result == source


@pytest.mark.asyncio
async def test_pull_request_reader_falls_back_when_mcp_blocks_diff(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[tuple[PullRequestRef, dict[str, Any]]] = []

    def fake_fallback(pr: PullRequestRef, **kwargs: Any) -> str:
        calls.append((pr, kwargs))
        return DIFF

    monkeypatch.setattr(github, "_fetch_rest_diff", fake_fallback)
    reader = MCPPullRequestReader(
        cast(BaseTool, FakePullRequestTool("Pull request content is restricted.")),
        3,
        "read-token",
        "https://api.github.test",
        500,
        True,
    )
    pr = PullRequestRef(owner="owner", repo="repo", number=7)

    result = await reader.diff(pr)

    assert result == DIFF
    assert "Reviewer diff debug: GitHub MCP get_diff response" in caplog.text
    assert "DIFF | Pull request content is restricted." in caplog.text
    assert "Reviewer diff debug: GitHub REST fallback diff" in caplog.text
    assert "DIFF | +value = 2" in caplog.text
    assert calls == [
        (
            pr,
            {
                "token": "read-token",
                "api_url": "https://api.github.test",
                "timeout": 3,
                "max_bytes": 501,
            },
        )
    ]
