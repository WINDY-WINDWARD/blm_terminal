"""In-process probes for the universal skills-over-MCP layer (slice 4).

Verifies the blm_list_skills / blm_get_skill tools, the skill:// resources, and
the nse-stock-research prompt are registered and serve real skill content. No
live server and no NSE network calls: the skill assets ship in the repo.
"""

import json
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
SKILL = "nse-stock-research"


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


def _rpc(method: str, params: dict | None = None, rid: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}


async def _call_tool(client: httpx.AsyncClient, name: str, arguments: dict) -> dict:
    resp = await client.post(
        ENDPOINT,
        headers=POST_HEADERS,
        json=_rpc("tools/call", {"name": name, "arguments": arguments}),
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


async def test_skill_tools_registered():
    async with mcp_client() as client:
        resp = await client.post(ENDPOINT, headers=POST_HEADERS, json=_rpc("tools/list"))
        assert resp.status_code == 200
        names = {t["name"] for t in resp.json()["result"]["tools"]}
        assert "blm_list_skills" in names
        assert "blm_get_skill" in names


async def test_blm_list_skills_returns_manifest():
    async with mcp_client() as client:
        data = await _call_tool(client, "blm_list_skills", {})
        skills = {s["name"]: s for s in data["skills"]}
        assert SKILL in skills
        entry = skills[SKILL]
        assert entry["uri"] == f"skill://{SKILL}/SKILL.md"
        assert entry["version"]
        assert any(r["uri"].endswith("/SKILL.md") for r in entry["resources"])
        assert all(r["digest"].startswith("sha256:") for r in entry["resources"])


async def test_blm_get_skill_manifest_and_file():
    async with mcp_client() as client:
        manifest = await _call_tool(client, "blm_get_skill", {"name": SKILL})
        assert manifest["name"] == SKILL
        assert manifest["frontmatter"]["name"] == SKILL

        body = await _call_tool(client, "blm_get_skill", {"name": SKILL, "file": "SKILL.md"})
        assert body["file"] == "SKILL.md"
        assert "name: nse-stock-research" in body["content"]

        catalog = await _call_tool(
            client, "blm_get_skill", {"name": SKILL, "file": "references/tool-catalog.md"}
        )
        assert "Tool Catalog" in catalog["content"]


async def test_blm_get_skill_unknown_returns_error():
    async with mcp_client() as client:
        data = await _call_tool(client, "blm_get_skill", {"name": "does-not-exist"})
        assert "error" in data


async def test_skill_resources_registered():
    async with mcp_client() as client:
        resp = await client.post(ENDPOINT, headers=POST_HEADERS, json=_rpc("resources/list"))
        assert resp.status_code == 200
        uris = {r["uri"] for r in resp.json()["result"]["resources"]}
        assert f"skill://{SKILL}/SKILL.md" in uris
        assert f"skill://{SKILL}/references/tool-catalog.md" in uris


async def test_skill_resource_read_serves_content():
    async with mcp_client() as client:
        resp = await client.post(
            ENDPOINT,
            headers=POST_HEADERS,
            json=_rpc("resources/read", {"uri": f"skill://{SKILL}/SKILL.md"}),
        )
        assert resp.status_code == 200
        contents = resp.json()["result"]["contents"]
        assert contents[0]["uri"] == f"skill://{SKILL}/SKILL.md"
        assert "name: nse-stock-research" in contents[0]["text"]


async def test_skill_prompt_registered():
    async with mcp_client() as client:
        resp = await client.post(ENDPOINT, headers=POST_HEADERS, json=_rpc("prompts/list"))
        assert resp.status_code == 200
        names = {p["name"] for p in resp.json()["result"]["prompts"]}
        assert SKILL in names
