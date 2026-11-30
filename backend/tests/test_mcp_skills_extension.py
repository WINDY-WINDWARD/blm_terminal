"""Conformance probes for the native skills-over-MCP extension (slice 5, SEP-2640).

Exercises skills/list and skills/get over the modern protocol era (2026-07-28).
Modern requests must carry the MCP-Protocol-Version and Mcp-Method headers plus
the params._meta envelope; otherwise the transport routes them as legacy and the
additive methods are not found. No live server and no NSE network calls.
"""

from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.mcp_server import mcp

ENDPOINT = "/api/mcp/mcp"
BASE_URL = "http://127.0.0.1:4747"
MODERN_VERSION = "2026-07-28"
SKILL = "nse-stock-research"
SKILL_URI = f"skill://{SKILL}/SKILL.md"
META_PROTOCOL = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"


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


def _modern_headers(method: str) -> dict:
    return {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": MODERN_VERSION,
        "Mcp-Method": method,
    }


def _modern_rpc(method: str, params: dict | None = None, rid: int = 1) -> dict:
    merged = dict(params or {})
    merged["_meta"] = {
        META_PROTOCOL: MODERN_VERSION,
        META_CAPABILITIES: {},
    }
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": merged}


async def _post_modern(client: httpx.AsyncClient, method: str, params: dict | None = None) -> dict:
    resp = await client.post(
        ENDPOINT, headers=_modern_headers(method), json=_modern_rpc(method, params)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_skills_list_returns_manifest():
    async with mcp_client() as client:
        body = await _post_modern(client, "skills/list")
        result = body["result"]
        assert result["resultType"] == "complete"
        skills = {s["uri"]: s for s in result["skills"]}
        assert SKILL_URI in skills
        entry = skills[SKILL_URI]
        assert entry["frontmatter"]["name"] == SKILL
        assert entry["frontmatter"]["description"]
        assert any(r["uri"].endswith("/SKILL.md") for r in entry["resources"])
        assert all(r["digest"].startswith("sha256:") for r in entry["resources"])
        assert all(isinstance(r["size"], int) for r in entry["resources"])


async def test_skills_get_returns_skill():
    async with mcp_client() as client:
        body = await _post_modern(client, "skills/get", {"uri": SKILL_URI})
        skill = body["result"]["skill"]
        assert skill["uri"] == SKILL_URI
        assert skill["frontmatter"]["name"] == SKILL
        assert skill["resources"]


async def test_skills_get_unknown_uri_is_invalid_params():
    async with mcp_client() as client:
        resp = await client.post(
            ENDPOINT,
            headers=_modern_headers("skills/get"),
            json=_modern_rpc("skills/get", {"uri": "skill://nope/SKILL.md"}),
        )
        # INVALID_PARAMS surfaces as a JSON-RPC error (HTTP 400 on the modern era).
        assert resp.status_code in (200, 400), resp.text
        body = resp.json()
        assert "error" in body
        assert body["error"]["code"] == -32602


async def test_discover_advertises_skills_extension():
    async with mcp_client() as client:
        body = await _post_modern(client, "server/discover")
        extensions = body["result"]["capabilities"]["extensions"]
        assert "io.modelcontextprotocol/skills" in extensions
        assert extensions["io.modelcontextprotocol/skills"]["directoryRead"] is False
