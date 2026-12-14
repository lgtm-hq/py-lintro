"""Shared in-memory MCP 2.x client helper for unit tests.

SDK 2.0 removed ``mcp.shared.memory.create_connected_server_and_client_session``.
``mcp.client.Client`` accepts a low-level ``Server`` directly and owns the
in-memory transport plus session handshake.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest
from assertpy import assert_that
from mcp.client import Client
from mcp.types import CallToolResult, TextContent

from lintro.mcp.registry import McpToolRegistry
from lintro.mcp.server import create_mcp_server
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_result import ToolResult

_T = TypeVar("_T")

__all__ = [
    "call_tool_with_results",
    "payload_from_result",
    "run_in_memory_client",
]


def run_in_memory_client(
    *,
    workspace: Path,
    check: Callable[[Client], Awaitable[_T]],
    registry: McpToolRegistry | None = None,
) -> _T:
    """Run ``check`` against an in-memory MCP client bound to a lintro server.

    Args:
        workspace: Workspace root for the server under test.
        check: Async callback receiving an initialized ``Client``.
        registry: Optional registry override; defaults to the built-ins.

    Returns:
        Whatever ``check`` returns.
    """
    server = create_mcp_server(workspace=workspace, registry=registry)

    async def _main() -> _T:
        async with Client(server) as client:
            return await check(client)

    return asyncio.run(_main())


def payload_from_result(result: CallToolResult) -> dict[str, Any]:
    """Extract a tool result payload and require the dual-write contract.

    Production always sets the same JSON object on ``structured_content`` and
    the text block. Tests must fail if either side is missing or they drift.

    Args:
        result: The ``CallToolResult`` returned by ``client.call_tool``.

    Returns:
        The payload the server sent.
    """
    assert result.structured_content is not None
    payload = dict(result.structured_content)
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert dict(json.loads(block.text)) == payload
    return payload


def call_tool_with_results(
    *,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    results: list[ToolResult],
    tool: str = "lintro_check",
) -> dict[str, Any]:
    """Call an MCP lint tool with the run replaced by canned tool results.

    Only the run is replaced; tool selection, the server, the serializer and the
    client round trip are the real ones.

    Args:
        workspace: Workspace root for the server under test.
        monkeypatch: Pytest monkeypatch fixture.
        results: Tool results the stand-in run produces.
        tool: ``lintro_check`` or ``lintro_format``.

    Returns:
        The tool's payload.
    """
    monkeypatch.setattr(
        "lintro.mcp.toolkits.lint.run_lintro",
        lambda **_: RunArtifact(tool_results=results),
    )

    async def _call(client: Client) -> dict[str, Any]:
        result = await client.call_tool(name=tool, arguments={"tools": ["ruff"]})
        assert_that(result.is_error).is_false()
        return payload_from_result(result)

    return run_in_memory_client(workspace=workspace, check=_call)
