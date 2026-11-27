"""FastAPI router that serves shipped skills (skills-over-MCP foundation).

Endpoints:
  GET /skills/{name}/download              -> zip of the whole skill folder
  GET /skills/{name}/download?file=<rel>   -> one file, verbatim bytes
  GET /skills/catalog/index.json           -> {"skills": [{name, version, files}]}
  GET /skills/catalog/{name}/{file:path}   -> one file, verbatim bytes

The assets are public, read-only, and carry no user data, so the router has
no auth and main.py exempts /api/skills from the launch-token guard.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from app.services.skill_service import (
    PathTraversalError,
    UnknownResourceError,
    UnknownSkillError,
    skill_service,
)

router = APIRouter()

_MEDIA_TYPES = {
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json",
    ".yaml": "application/yaml; charset=utf-8",
    ".yml": "application/yaml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def _media_type(relpath: str) -> str:
    return _MEDIA_TYPES.get(posixpath.splitext(relpath)[1].lower(), "application/octet-stream")


def _read(name: str, relpath: str) -> bytes:
    try:
        return skill_service.read_file(name, relpath)
    except PathTraversalError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (UnknownSkillError, UnknownResourceError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/catalog/index.json")
async def catalog_index() -> dict[str, Any]:
    """Catalog index for MCP clients (OpenCode skill catalog format)."""
    return skill_service.catalog_index()


@router.get("/catalog/{name}/{file:path}")
async def catalog_file(name: str, file: str) -> Response:
    """Serve one skill file listed in the catalog index."""
    return Response(content=_read(name, file), media_type=_media_type(file))


@router.get("/{name}/download")
async def download_skill(name: str, file: str | None = None) -> Response:
    """Serve the whole skill as a zip, or one file when ?file is given."""
    if file:
        data = _read(name, file)
        return Response(
            content=data,
            media_type=_media_type(file),
            headers={"Content-Disposition": f'attachment; filename="{posixpath.basename(file)}"'},
        )

    try:
        files = skill_service.files(name)
    except UnknownSkillError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for rel in files:
            data = _read(name, rel)
            # Skill folder stays at the top level so clients can unzip into
            # their skills directory without renaming anything.
            archive.writestr(f"{name}/{rel}", data)
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
    )
