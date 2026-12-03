"""Token refresh regression tests.

The browser harvester caches HTML for 24 hours, but Morningstar tokens expire
after one hour. A cached token page therefore produced a 401 on every refresh.
Refresh must use the fresh HTTP page first and force the harvester cache only
as a fallback.
"""

from __future__ import annotations

import pytest

from app.services import morningstar_client as mc

TOKEN_HTML = (
    '<html><head>'
    '<meta name="accessToken" content="fresh-access">'
    '<meta name="realTimeToken" content="fresh-realtime">'
    '</head></html>'
)


class _FakeResponse:
    status_code = 200
    text = TOKEN_HTML


class _FakeClient:
    async def get(self, url, headers=None):  # noqa: ANN001, ANN201
        return _FakeResponse()


@pytest.fixture(autouse=True)
def _clear_token_cache():
    mc._token_cache.clear()
    yield
    mc._token_cache.clear()


@pytest.mark.asyncio
async def test_refresh_tokens_uses_fresh_http_page(monkeypatch):
    async def fake_get_client():
        return _FakeClient()

    async def fail_harvest(*args, **kwargs):
        raise AssertionError("harvester must not run when the HTTP page has tokens")

    monkeypatch.setattr(mc, "_get_client", fake_get_client)
    monkeypatch.setattr(mc, "harvest_public_html", fail_harvest)

    tokens = await mc.morningstar_client._refresh_tokens()

    assert tokens == {"access_token": "fresh-access", "X-Api-Realtime-E": "fresh-realtime"}


@pytest.mark.asyncio
async def test_refresh_tokens_forces_harvester_when_http_fails(monkeypatch):
    calls: list[bool] = []

    async def fail_get_client():
        raise RuntimeError("client not initialized")

    async def fake_harvest(url, selector=None, ttl_seconds=86400, force=False):
        calls.append(force)
        return TOKEN_HTML

    monkeypatch.setattr(mc, "_get_client", fail_get_client)
    monkeypatch.setattr(mc, "harvest_public_html", fake_harvest)

    tokens = await mc.morningstar_client._refresh_tokens()

    assert tokens == {"access_token": "fresh-access", "X-Api-Realtime-E": "fresh-realtime"}
    assert calls == [True]
