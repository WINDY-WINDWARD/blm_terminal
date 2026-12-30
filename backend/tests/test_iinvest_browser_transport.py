from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import pytest


@pytest.mark.asyncio
async def test_http_403_switches_to_browser_transport(monkeypatch):
    from app.services import iinvest_client as mod

    client = mod.IinvestClient()
    client._jwt = "fake.jwt.token"
    client._jwt_expires_at = datetime.now(timezone.utc) + timedelta(hours=12)
    fake_http = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(status_code=403, text="<HTML>Access Denied</HTML>")),
        post=AsyncMock(),
    )
    client._http = fake_http

    payload = {"status": True, "message": "Sucess", "response": {"rows": [1, 2]}}
    browser_mock = AsyncMock(return_value=(200, json.dumps(payload)))
    monkeypatch.setattr(client, "_fetch_via_browser", browser_mock)
    # Isolate from any real api_cache database.
    async def no_cache(key):
        return None

    async def no_store(*args, **kwargs):
        return None

    monkeypatch.setattr(mod, "get_cached_json", no_cache)
    monkeypatch.setattr(mod, "set_cached_json", no_store)

    result = await client._call(
        "iinvest.test_endpoint", "GET", "https://data.cogencis.com/api/v1/test",
        params={"pageNo": 1},
    )

    assert result == payload
    assert client._browser_mode is True
    browser_mock.assert_awaited_once()
    assert client._last_http_status == 200
    assert client._last_error is None

    # The next call must go straight to the browser transport.
    fake_http.get.reset_mock()
    await client._call("iinvest.test_endpoint", "GET", "https://data.cogencis.com/api/v1/test2",
                       params={"pageNo": 2})
    fake_http.get.assert_not_awaited()
    assert browser_mock.await_count == 2


@pytest.mark.asyncio
async def test_browser_transport_403_is_reported(monkeypatch):
    from app.services import iinvest_client as mod

    client = mod.IinvestClient()
    client._jwt = "fake.jwt.token"
    client._jwt_expires_at = datetime.now(timezone.utc) + timedelta(hours=12)
    client._browser_mode = True
    fake_http = SimpleNamespace(get=AsyncMock(), post=AsyncMock())
    client._http = fake_http
    monkeypatch.setattr(
        client, "_fetch_via_browser",
        AsyncMock(return_value=(403, "<HTML>Access Denied</HTML>")),
    )

    async def no_cache(key):
        return None

    monkeypatch.setattr(mod, "get_cached_json", no_cache)

    with pytest.raises(RuntimeError, match="HTTP 403"):
        await client._call("iinvest.test_endpoint", "GET", "https://data.cogencis.com/api/v1/test")
    assert client.health()["healthy"] is False
