from typing import cast

import pytest
from langchain_core.tools import BaseTool, tool

from reviewer_ai.mcp.github import select_tools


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
