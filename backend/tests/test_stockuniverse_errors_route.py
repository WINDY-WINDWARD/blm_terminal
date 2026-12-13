"""Regression: /api/stockuniverse/errors must not be swallowed by the {symbol} wildcard.

The stockuniverse router declares `/stockuniverse/{symbol}`. When it is included
before the errors router (`/stockuniverse/errors`), FastAPI matches "errors" as a
symbol and the errors list answers 404 "symbol not found" instead of 200.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.auth import get_admin_user
from app.database import get_db


class _EmptyScalars:
    """Minimal scalars() result for an empty stock-universe query."""

    def all(self):
        return []


class _EmptyResult:
    def scalars(self):
        return _EmptyScalars()


class _FakeSession:
    """Routing-only DB stand-in: returns no rows and no symbol records."""

    async def execute(self, statement):
        return _EmptyResult()

    async def get(self, model, key):
        return None


def _iter_effective_paths(app):
    """Yield full route paths in registration order.

    FastAPI >= 0.12x defers include_router into _IncludedRouter placeholders,
    so app.routes holds no concrete path for included routers. Expand each
    placeholder with its include prefix.
    """
    for route in app.routes:
        path = getattr(route, "path", None)
        if path is not None:
            yield path
            continue
        router = getattr(route, "original_router", None)
        if router is None:
            continue
        ctx = getattr(route, "include_context", None)
        prefix = getattr(ctx, "prefix", "") if ctx is not None else ""
        for sub in router.routes:
            sub_path = getattr(sub, "path", None)
            if sub_path is not None:
                yield prefix + sub_path


_LAUNCH_TOKEN = "test-launch-token"


@pytest.fixture
def client(monkeypatch):
    import main

    app = main.app
    monkeypatch.setattr(main, "LAUNCH_TOKEN", _LAUNCH_TOKEN)
    app.dependency_overrides[get_admin_user] = lambda: {"user": "test"}
    app.dependency_overrides[get_db] = lambda: _FakeSession()
    try:
        yield TestClient(app, headers={"x-blm-token": _LAUNCH_TOKEN})
    finally:
        app.dependency_overrides.pop(get_admin_user, None)
        app.dependency_overrides.pop(get_db, None)


def test_errors_route_returns_200(client):
    """/api/stockuniverse/errors must reach the errors router, never the wildcard 404."""
    resp = client.get("/api/stockuniverse/errors")
    assert resp.status_code == 200, resp.text


def test_symbol_named_siemens_does_not_return_errors_list(client):
    """/api/stockuniverse/SIEMENS must resolve as a symbol, not as the errors list."""
    resp = client.get("/api/stockuniverse/SIEMENS")
    # The stand-in session returns no rows, so the wildcard handler raises
    # its own 404. A list body here would mean the errors router answered.
    assert resp.status_code == 404
    assert resp.json()["detail"] == "symbol not found"


def test_unknown_symbol_returns_404_symbol_not_found(client):
    """/api/stockuniverse/NOSUCHSYMBOLXYZ must hit the wildcard handler and 404."""
    resp = client.get("/api/stockuniverse/NOSUCHSYMBOLXYZ")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "symbol not found"


def test_errors_route_registered_before_symbol_wildcard():
    """The errors path must come before the {symbol} wildcard in app.routes order."""
    from main import app

    paths = list(_iter_effective_paths(app))
    errors_at = next(i for i, p in enumerate(paths) if "/stockuniverse/errors" in p)
    symbol_at = next(i for i, p in enumerate(paths) if "/stockuniverse/{symbol}" in p)
    assert errors_at < symbol_at
