"""Tests for the shipped skills service and HTTP router.

The router is mounted on a standalone FastAPI app so these tests never import
``main`` (which boots the full backend and the launch-token guard).
"""

import hashlib
import io
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.skills import router
from app.services import skill_service as service_module
from app.services.skill_service import (
    PathTraversalError,
    SkillService,
    UnknownResourceError,
    UnknownSkillError,
    parse_skill_markdown,
)

SKILL_NAME = "nse-stock-research"


@pytest.fixture(scope="module")
def service() -> SkillService:
    return service_module.skill_service


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/skills")
    return TestClient(app)


def test_skill_is_discoverable(service: SkillService) -> None:
    assert SKILL_NAME in service.list_skills()
    assert service.root.is_dir()


def test_manifest_shape_and_digests(service: SkillService) -> None:
    manifest = service.manifest(SKILL_NAME)

    assert manifest["name"] == SKILL_NAME
    assert manifest["uri"] == f"skill://{SKILL_NAME}/SKILL.md"
    assert manifest["version"] == manifest["frontmatter"]["metadata"]["version"]
    assert manifest["frontmatter"]["name"] == SKILL_NAME
    assert manifest["resources"], "manifest must list resources"

    uris = [item["uri"] for item in manifest["resources"]]
    assert uris == sorted(uris)
    assert f"skill://{SKILL_NAME}/SKILL.md" in uris
    assert f"skill://{SKILL_NAME}/references/tool-catalog.md" in uris

    for item in manifest["resources"]:
        rel = item["uri"].removeprefix(f"skill://{SKILL_NAME}/")
        data = service.read_file(SKILL_NAME, rel)
        expected = "sha256:" + hashlib.sha256(data).hexdigest()
        assert item["digest"] == expected, f"digest mismatch for {rel}"
        assert item["size"] == len(data)


def test_frontmatter_is_portable_and_short(service: SkillService) -> None:
    meta = service.frontmatter(SKILL_NAME)

    assert set(meta) == {"name", "description", "metadata"}
    assert len(meta["description"]) < 1024
    assert meta["metadata"]["version"]

    body = parse_skill_markdown(service.read_file(SKILL_NAME, "SKILL.md").decode("utf-8"))[1]
    assert len(body.splitlines()) < 500
    assert "health_check" in body


def test_tool_catalog_is_generated_from_mcp_server(service: SkillService) -> None:
    catalog = service.read_file(SKILL_NAME, "references/tool-catalog.md").decode("utf-8")

    assert "## `health_check`" in catalog
    assert "## `company_fdm`" in catalog
    assert "do not edit by hand" in catalog.lower()


def test_download_zip_has_skill_at_top_level(client: TestClient) -> None:
    response = client.get(f"/api/skills/{SKILL_NAME}/download")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert f"{SKILL_NAME}/SKILL.md" in names
        assert f"{SKILL_NAME}/references/output-templates.md" in names
        assert all(name.startswith(f"{SKILL_NAME}/") for name in names)
        assert archive.read(f"{SKILL_NAME}/SKILL.md") == service_module.skill_service.read_file(
            SKILL_NAME, "SKILL.md"
        )


def test_download_single_file(client: TestClient) -> None:
    response = client.get(f"/api/skills/{SKILL_NAME}/download", params={"file": "SKILL.md"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.content == service_module.skill_service.read_file(SKILL_NAME, "SKILL.md")


def test_catalog_index_shape(client: TestClient) -> None:
    response = client.get("/api/skills/catalog/index.json")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"skills"}
    entry = next(item for item in payload["skills"] if item["name"] == SKILL_NAME)
    assert set(entry) == {"name", "version", "files"}
    assert entry["version"] == service_module.skill_service.version(SKILL_NAME)
    assert "SKILL.md" in entry["files"]
    assert "references/tool-catalog.md" in entry["files"]


def test_catalog_file_serves_bytes(client: TestClient) -> None:
    response = client.get(f"/api/skills/catalog/{SKILL_NAME}/references/data-dictionary.md")

    assert response.status_code == 200
    assert response.content == service_module.skill_service.read_file(
        SKILL_NAME, "references/data-dictionary.md"
    )


def test_path_traversal_is_rejected(service: SkillService, client: TestClient) -> None:
    with pytest.raises(PathTraversalError):
        service.read_file(SKILL_NAME, "../SKILL.md")
    with pytest.raises(PathTraversalError):
        service.read_file(SKILL_NAME, "../../main.py")

    response = client.get(f"/api/skills/{SKILL_NAME}/download", params={"file": "../main.py"})
    assert response.status_code == 400


def test_unknown_skill_and_file_return_404(service: SkillService, client: TestClient) -> None:
    with pytest.raises(UnknownSkillError):
        service.manifest("no-such-skill")
    with pytest.raises(UnknownResourceError):
        service.read_file(SKILL_NAME, "references/nope.md")

    assert client.get("/api/skills/no-such-skill/download").status_code == 404
    assert client.get("/api/skills/no-such-skill/download", params={"file": "SKILL.md"}).status_code == 404
    assert client.get("/api/skills/catalog/no-such-skill/SKILL.md").status_code == 404
    assert client.get(f"/api/skills/catalog/{SKILL_NAME}/nope.md").status_code == 404
