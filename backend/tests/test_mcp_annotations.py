"""Tool-annotation tests for the BLM MCP server.

The server applies read-only / destructive / idempotent hints to every tool so
external AI clients can approve reads freely and prompt on writes. These tests
pin both the in-memory registry and the tools/list wire format. Local only.
"""

from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.mcp_server import mcp

ENDPOINT = "/api/mcp/mcp"
BASE_URL = "http://127.0.0.1:4747"
POST_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

_DESTRUCTIVE = {
    "remove_watchlist_item",
    "bulk_replace_watchlist",
    "update_position_leg",
    "delete_position_leg",
    "delete_position",
}
_ADDITIVE = {
    "create_watchlist",
    "add_watchlist_item",
    "open_position",
    "add_position_leg",
}
_WRITE = _DESTRUCTIVE | _ADDITIVE


@asynccontextmanager
async def mcp_client():
    app = FastAPI()
    app.mount(
        "/api/mcp",
        mcp.streamable_http_app(json_response=True, stateless_http=True),
    )
    async with mcp._lowlevel_server._session_manager.run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            yield client


def test_every_tool_has_annotations():
    tools = mcp._tool_manager.list_tools()
    assert len(tools) >= 60
    for tool in tools:
        assert tool.annotations is not None, f"{tool.name} missing annotations"


def test_read_and_write_tool_hints():
    by_name = {t.name: t for t in mcp._tool_manager.list_tools()}
    for name in _WRITE:
        ann = by_name[name].annotations
        assert ann.read_only_hint is False, f"{name} should be a write tool"
    for name in _DESTRUCTIVE:
        ann = by_name[name].annotations
        assert ann.destructive_hint is True, f"{name} should be destructive"
        assert ann.idempotent_hint is True
    for name in _ADDITIVE:
        ann = by_name[name].annotations
        assert ann.destructive_hint is False, f"{name} is additive, not destructive"
        assert ann.idempotent_hint is False
    # A representative read tool runs freely.
    read_ann = by_name["health_check"].annotations
    assert read_ann.read_only_hint is True
    assert read_ann.destructive_hint is False


async def test_tools_list_wire_carries_annotations():
    async with mcp_client() as client:
        resp = await client.post(
            ENDPOINT,
            headers=POST_HEADERS,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert resp.status_code == 200
        tools = resp.json()["result"]["tools"]
        by_name = {t["name"]: t for t in tools}
        assert by_name["health_check"]["annotations"]["readOnlyHint"] is True
        assert by_name["delete_position"]["annotations"]["readOnlyHint"] is False
        assert by_name["delete_position"]["annotations"]["destructiveHint"] is True
        assert by_name["open_position"]["annotations"]["destructiveHint"] is False
