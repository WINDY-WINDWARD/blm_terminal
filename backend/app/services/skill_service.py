"""Shipped skill discovery and delivery (skills-over-MCP foundation).

A skill is a directory under ``app/skills/`` that contains a ``SKILL.md``
file with YAML frontmatter and optional reference files. The portable
frontmatter standard uses exactly six keys; this backend ships a subset of
three: ``name``, ``description``, and ``metadata`` (which carries
``version``). No other top-level keys are accepted.

Each skill exposes a manifest with per-file sha256 digests computed over the
exact bytes served, so an MCP client can verify what it downloaded. The
``references/tool-catalog.md`` file is generated at read time from the
mcp_server tool docstrings; it has no file on disk and appears in the
manifest like any other resource.
"""

from __future__ import annotations

import hashlib
import inspect
import sys
from pathlib import Path
from typing import Any

import yaml

SKILL_FILENAME = "SKILL.md"
GENERATED_TOOL_CATALOG = "references/tool-catalog.md"

# Portable six-field frontmatter keys: name, description, license,
# allowed-tools, metadata, version. Only these three are used here.
ALLOWED_FRONTMATTER_KEYS = frozenset({"name", "description", "metadata"})
MAX_DESCRIPTION_CHARS = 1024


class SkillError(Exception):
    """Base error for skill discovery and delivery."""


class UnknownSkillError(SkillError):
    """The requested skill folder does not exist or has no SKILL.md."""


class UnknownResourceError(SkillError):
    """The requested file is not part of the skill."""


class PathTraversalError(SkillError):
    """The requested path escapes the skill folder."""


class SkillFormatError(SkillError):
    """SKILL.md is missing required frontmatter or is malformed."""


def _default_root() -> Path:
    """Return the skills root for source and frozen (PyInstaller) runs."""
    if getattr(sys, "frozen", False):
        bundle_root = getattr(sys, "_MEIPASS", None)
        if bundle_root:
            frozen = Path(bundle_root) / "app" / "skills"
            if frozen.is_dir():
                return frozen
    return Path(__file__).resolve().parents[1] / "skills"


def _digest(data: bytes) -> str:
    """Return the manifest digest string for exact bytes."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def parse_skill_markdown(text: str) -> tuple[dict[str, Any], str]:
    """Split SKILL.md text into (frontmatter dict, body).

    Raises:
        SkillFormatError: the frontmatter fence is missing or not a mapping.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillFormatError("SKILL.md must start with a '---' frontmatter fence")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise SkillFormatError("SKILL.md frontmatter fence is not closed") from exc
    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise SkillFormatError(f"SKILL.md frontmatter is not valid YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise SkillFormatError("SKILL.md frontmatter must be a YAML mapping")
    body = "\n".join(lines[end + 1:]).lstrip("\n")
    return meta, body


def _tool_summary(doc: str) -> str:
    """Collapse the first docstring paragraph into one line."""
    summary: list[str] = []
    for raw in doc.splitlines():
        line = raw.strip()
        if not line:
            if summary:
                break
            continue
        summary.append(line)
    return " ".join(summary)


def _registered_tools(module: Any) -> list[tuple[str, str, str]]:
    """Return sorted (name, signature, summary) rows for every MCP tool.

    Uses the FastMCP tool registry when it is available, and falls back to
    docstring introspection of module functions (the ``_mcp_tool_docs``
    pattern) otherwise.
    """
    manager = getattr(getattr(module, "mcp", None), "_tool_manager", None)
    registry = getattr(manager, "_tools", None)
    if isinstance(registry, dict) and registry:
        rows: list[tuple[str, str, str]] = []
        for key in sorted(registry):
            tool = registry[key]
            fn = getattr(tool, "fn", None)
            name = getattr(tool, "name", key)
            doc = inspect.getdoc(fn) if fn is not None else None
            doc = doc or getattr(tool, "description", "") or ""
            signature = ""
            if fn is not None:
                try:
                    signature = str(inspect.signature(fn))
                except (TypeError, ValueError):
                    signature = ""
            rows.append((name, signature, _tool_summary(doc)))
        return rows

    rows = []
    for name, obj in inspect.getmembers(module, inspect.isfunction):
        doc = inspect.getdoc(obj)
        if not doc:
            continue
        try:
            signature = str(inspect.signature(obj))
        except (TypeError, ValueError):
            signature = ""
        rows.append((name, signature, _tool_summary(doc)))
    return sorted(rows)


def tool_catalog_markdown() -> str:
    """Generate references/tool-catalog.md from mcp_server tool docstrings."""
    from app import mcp_server  # local import: mcp_server is heavy at import time

    rows = _registered_tools(mcp_server)
    out = [
        "# Tool Catalog",
        "",
        "Generated from the `app/mcp_server.py` tool docstrings. Do not edit by hand:",
        "run `get_skill_file` or download the skill again to refresh it.",
        "",
        f"Tools available: {len(rows)}",
        "",
    ]
    for name, signature, summary in rows:
        out.append(f"## `{name}`")
        out.append("")
        if signature:
            out.append(f"Signature: `{name}{signature}`")
            out.append("")
        out.append(summary or "No description provided.")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


class SkillService:
    """Read-only access to the shipped skill assets."""

    def __init__(self, root: Path | str | None = None) -> None:
        self._root = Path(root) if root is not None else _default_root()

    @property
    def root(self) -> Path:
        return self._root

    def list_skills(self) -> list[str]:
        """Return the sorted names of skill folders that contain SKILL.md."""
        if not self._root.is_dir():
            return []
        return sorted(
            entry.name
            for entry in self._root.iterdir()
            if entry.is_dir() and (entry / SKILL_FILENAME).is_file()
        )

    def _skill_dir(self, name: str) -> Path:
        """Resolve a skill folder and reject anything outside the root."""
        if not name or name != name.strip() or name in {".", ".."}:
            raise UnknownSkillError(f"Unknown skill: {name!r}")
        if any(sep in name for sep in ("/", "\\", ":", "\x00")):
            raise UnknownSkillError(f"Unknown skill: {name!r}")
        try:
            skill = (self._root / name).resolve(strict=False)
            root = self._root.resolve(strict=False)
        except OSError as exc:  # pragma: no cover - platform dependent
            raise UnknownSkillError(f"Unknown skill: {name!r}") from exc
        if skill == root or not skill.is_relative_to(root):
            raise UnknownSkillError(f"Unknown skill: {name!r}")
        if not (skill / SKILL_FILENAME).is_file():
            raise UnknownSkillError(f"Unknown skill: {name!r}")
        return skill

    def frontmatter(self, name: str) -> dict[str, Any]:
        """Read and validate the SKILL.md frontmatter for a skill."""
        skill = self._skill_dir(name)
        text = (skill / SKILL_FILENAME).read_text(encoding="utf-8")
        meta, _ = parse_skill_markdown(text)

        extra = set(meta) - ALLOWED_FRONTMATTER_KEYS
        if extra:
            raise SkillFormatError(
                f"{name}: unsupported frontmatter keys {sorted(extra)}; "
                f"allowed: {sorted(ALLOWED_FRONTMATTER_KEYS)}"
            )
        missing = ALLOWED_FRONTMATTER_KEYS - set(meta)
        if missing:
            raise SkillFormatError(f"{name}: missing frontmatter keys {sorted(missing)}")

        if meta["name"] != name:
            raise SkillFormatError(
                f"{name}: frontmatter name {meta['name']!r} does not match the folder"
            )
        description = meta["description"]
        if not isinstance(description, str) or not description.strip():
            raise SkillFormatError(f"{name}: description must be a non-empty string")
        if len(description) >= MAX_DESCRIPTION_CHARS:
            raise SkillFormatError(
                f"{name}: description must be shorter than {MAX_DESCRIPTION_CHARS} characters"
            )
        metadata = meta["metadata"]
        if not isinstance(metadata, dict) or not str(metadata.get("version") or "").strip():
            raise SkillFormatError(f"{name}: metadata.version is required")
        return meta

    def version(self, name: str) -> str:
        """Return metadata.version for a skill."""
        return str(self.frontmatter(name)["metadata"]["version"])

    def files(self, name: str) -> list[str]:
        """Return sorted POSIX relative paths for every servable skill file."""
        skill = self._skill_dir(name)
        rels = [
            path.relative_to(skill).as_posix()
            for path in sorted(skill.rglob("*"))
            if path.is_file()
        ]
        rels.append(GENERATED_TOOL_CATALOG)
        return sorted(set(rels))

    def read_file(self, name: str, relpath: str) -> bytes:
        """Return the exact bytes of one skill file.

        Raises:
            UnknownSkillError: the skill does not exist.
            PathTraversalError: the path is absolute or escapes the skill.
            UnknownResourceError: the file is not part of the skill.
        """
        skill = self._skill_dir(name)
        rel = (relpath or "").replace("\\", "/").strip()
        if not rel:
            raise UnknownResourceError(f"{name}: empty file path")
        if rel == GENERATED_TOOL_CATALOG:
            return tool_catalog_markdown().encode("utf-8")
        if (
            rel.startswith("/")
            or ":" in rel
            or "\x00" in rel
            or any(part in {"", ".", ".."} for part in rel.split("/"))
        ):
            raise PathTraversalError(f"{name}: rejected path {relpath!r}")
        target = (skill / rel).resolve(strict=False)
        if not target.is_relative_to(skill):
            raise PathTraversalError(f"{name}: rejected path {relpath!r}")
        if not target.is_file():
            raise UnknownResourceError(f"{name}: unknown file {relpath!r}")
        return target.read_bytes()

    def manifest(self, name: str) -> dict[str, Any]:
        """Build the manifest for one skill."""
        meta = self.frontmatter(name)
        resources = []
        for rel in self.files(name):
            data = self.read_file(name, rel)
            resources.append(
                {
                    "uri": f"skill://{name}/{rel}",
                    "digest": _digest(data),
                    "size": len(data),
                }
            )
        return {
            "name": name,
            "uri": f"skill://{name}/{SKILL_FILENAME}",
            "frontmatter": meta,
            "version": str(meta["metadata"]["version"]),
            "resources": resources,
        }

    def manifests(self) -> list[dict[str, Any]]:
        """Build manifests for every shipped skill."""
        return [self.manifest(name) for name in self.list_skills()]

    def catalog_index(self) -> dict[str, Any]:
        """Return the OpenCode-style catalog index."""
        return {
            "skills": [
                {
                    "name": name,
                    "version": self.version(name),
                    "files": self.files(name),
                }
                for name in self.list_skills()
            ]
        }


skill_service = SkillService()
