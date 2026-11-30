"""Native skills-over-MCP extension (SEP-2640) on the SEP-2133 Extension base.

Advertises ``io.modelcontextprotocol/skills`` and implements the additive
``skills/list`` and ``skills/get`` request methods for protocol 2026-07-28.
Skill files are served through the ``skill://`` resources registered in
``app.mcp_server`` (slice 4); this extension does not re-register them.
"""

from __future__ import annotations

from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, RequestParams

from app.services.skill_service import skill_service


class _SkillsListParams(RequestParams):
    """Params for ``skills/list``. Pagination cursor is optional."""

    cursor: str | None = None


class _SkillsGetParams(RequestParams):
    """Params for ``skills/get``. ``uri`` is the skill's SKILL.md URI."""

    uri: str


def _skill_entry(name: str) -> dict[str, Any]:
    """Map a skill_service manifest to a SEP-2640 skill entry."""
    manifest = skill_service.manifest(name)
    return {
        "uri": manifest["uri"],
        "frontmatter": manifest["frontmatter"],
        "resources": manifest["resources"],
    }


class SkillsExtension(Extension):
    """Serve BLM research skills over the official MCP skills extension."""

    identifier = "io.modelcontextprotocol/skills"

    def settings(self) -> dict[str, Any]:
        # directoryRead stays false: clients read files via resources/read.
        return {"directoryRead": False}

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding("skills/list", _SkillsListParams, self._list_skills),
            MethodBinding("skills/get", _SkillsGetParams, self._get_skill),
        ]

    async def _list_skills(
        self, ctx: ServerRequestContext[Any, Any], params: _SkillsListParams
    ) -> dict[str, Any]:
        skills = [_skill_entry(name) for name in skill_service.list_skills()]
        return {
            "resultType": "complete",
            "skills": skills,
            "ttlMs": 300000,
            "cacheScope": "private",
        }

    async def _get_skill(
        self, ctx: ServerRequestContext[Any, Any], params: _SkillsGetParams
    ) -> dict[str, Any]:
        for name in skill_service.list_skills():
            manifest = skill_service.manifest(name)
            if manifest["uri"] == params.uri:
                return {"skill": _skill_entry(name)}
        raise MCPError(INVALID_PARAMS, f"Unknown skill URI: {params.uri}")
