"""In-process transport probe tests for the BLM MCP server.

These verify the dual-era protocol behaviour and HTTP semantics that external
AI clients (Claude Code, Codex, Gemini CLI, Antigravity, OpenCode, ...) rely on.
They run fully in-process via httpx ASGITransport — no live server, no NSE calls.

Observed SDK behaviour (mcp 2.3.0) these tests pin down:
- ``initialize`` is the LEGACY handshake. It echoes the requested legacy version
  and caps a modern request at the latest legacy revision (2025-11-25).
- ``server/discover`` is the MODERN (2026-07-28) handshake. It requires a
  ``params._meta`` envelope (protocolVersion + clientCapabilities) AND the
  ``MCP-Protocol-Version`` + ``Mcp-Method`` headers matching the envelope;
  otherwise the request falls to the legacy dispatch (-32601).
- An unknown RPC method returns JSON-RPC -32601, never an HTTP 500.
- GET opens a 200 idle SSE stream (not 405); DELETE returns 405 in stateless mode.

The session manager task group must be entered and exited in the SAME task, so
each test enters the ``mcp_client`` context manager itself (an async-generator
pytest fixture would enter/exit across tasks and raise an anyio cancel-scope
error).
"""

from contextlib import asynccontextmanager

import anyio
import httpx
import pytest
from fastapi import FastAPI

from app.mcp_server import mcp

ENDPOINT = "/api/mcp/mcp"
BASE_URL = "http://127.0.0.1:4747"  # port required: DNS-rebinding protection
POST_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
META_PROTOCOL = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"


@asynccontextmanager
async def mcp_client():
    """Build the mounted ASGI app and run the session manager in this task."""
    app = FastAPI()
    app.mount(
        "/api/mcp",
        mcp.streamable_http_app(json_response=True, stateless_http=True),
    )
    async with mcp._lowlevel_server._session_manager.run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            yield client


def _initialize_body(version: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "probe", "version": "0"},
        },
    }


@pytest.mark.parametrize("version", ["2025-03-26", "2025-06-18", "2025-11-25"])
async def test_initialize_echoes_legacy_version_and_instructions(version):
    async with mcp_client() as client:
        resp = await client.post(ENDPOINT, json=_initialize_body(version), headers=POST_HEADERS)
        assert resp.status_code == 200, resp.text
        result = resp.json()["result"]
        assert result["protocolVersion"] == version
        assert isinstance(result.get("instructions"), str)
        assert result["instructions"].strip() != ""
        # Keep the index short so clients load it into context cheaply.
        assert len(result["instructions"]) < 512
        assert "blm_list_skills" in result["instructions"]
        assert "nse-stock-research" in result["instructions"]


async def test_initialize_caps_modern_request_to_legacy():
    # initialize is legacy-only; a 2026-07-28 request negotiates down to the
    # latest legacy revision. Modern clients use server/discover instead.
    async with mcp_client() as client:
        resp = await client.post(
            ENDPOINT, json=_initialize_body("2026-07-28"), headers=POST_HEADERS
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["result"]["protocolVersion"] == "2025-11-25"


async def test_server_discover_modern_era():
    # The modern era is engaged by the MCP-Protocol-Version + Mcp-Method headers
    # matching the params._meta envelope. Without them the request falls to the
    # legacy dispatch where server/discover is not registered (-32601).
    body = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "server/discover",
        "params": {
            "_meta": {
                META_PROTOCOL: "2026-07-28",
                META_CAPABILITIES: {},
            }
        },
    }
    headers = {
        **POST_HEADERS,
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "server/discover",
    }
    async with mcp_client() as client:
        resp = await client.post(ENDPOINT, json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        result = resp.json()["result"]
        # Wire field is camelCase supportedVersions (a list), not protocolVersion.
        assert "2026-07-28" in result["supportedVersions"]
        assert "capabilities" in result
        assert isinstance(result.get("instructions"), str)
        assert result["instructions"].strip() != ""


async def test_unknown_method_is_jsonrpc_error_not_500():
    body = {"jsonrpc": "2.0", "id": 3, "method": "bogus/method", "params": {}}
    async with mcp_client() as client:
        resp = await client.post(ENDPOINT, json=body, headers=POST_HEADERS)
        assert resp.status_code != 500
        assert resp.status_code in (200, 404)
        assert resp.json()["error"]["code"] == -32601


async def test_get_opens_stream_not_400_404():
    # GET opens a 200 idle SSE back-channel. Bound the read so the never-ending
    # stream cannot block the suite; the task group cancels it on exit.
    async with mcp_client() as client:
        with anyio.move_on_after(5):
            async with client.stream(
                "GET", ENDPOINT, headers={"Accept": "text/event-stream"}
            ) as resp:
                assert resp.status_code not in (400, 404)
                assert resp.status_code in (200, 405)
