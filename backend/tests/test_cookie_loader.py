"""Tests for audit B.6 — cookie loader from pickle files.

Browser cookie extraction (rookiepy) was removed for legal safety; cookie_loader
now only loads pre-exported pickle files.
"""

from __future__ import annotations

import pickle
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.services import cookie_loader


def _cookie(name: str, value: str, **extras: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "value": value}
    out.update(extras)
    return out


@pytest.fixture
def cookie_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cookie_loader, "COOKIE_PICKLE_DIR", tmp_path)
    return tmp_path


class TestLoadCookiesFromPickle:
    def test_returns_cookies_from_pickle(self, cookie_dir: Path) -> None:
        cookies = [_cookie("sessionid", "abc"), _cookie("csrftoken", "tok")]
        (cookie_dir / "screener.pkl").write_bytes(pickle.dumps(cookies))

        assert cookie_loader.load_cookies_from_pickle("screener") == cookies

    def test_returns_none_when_cookie_dir_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cookie_loader, "COOKIE_PICKLE_DIR", tmp_path / "absent")

        assert cookie_loader.load_cookies_from_pickle("screener") is None

    def test_returns_none_when_pickle_missing(self, cookie_dir: Path) -> None:
        assert cookie_loader.load_cookies_from_pickle("morningstar") is None

    def test_returns_none_when_pickle_is_not_a_list(self, cookie_dir: Path) -> None:
        (cookie_dir / "screener.pkl").write_bytes(pickle.dumps({"not": "a list"}))

        assert cookie_loader.load_cookies_from_pickle("screener") is None

    def test_returns_none_when_pickle_is_corrupt(self, cookie_dir: Path) -> None:
        (cookie_dir / "screener.pkl").write_bytes(b"not a pickle")

        assert cookie_loader.load_cookies_from_pickle("screener") is None

    def test_stale_manifest_still_loads_cookies(self, cookie_dir: Path) -> None:
        cookies = [_cookie("sessionid", "abc")]
        (cookie_dir / "screener.pkl").write_bytes(pickle.dumps(cookies))
        generated_at = datetime.now(timezone.utc) - timedelta(hours=cookie_loader.STALE_HOURS + 1)
        (cookie_dir / "manifest.json").write_text(
            '{"generated_at": "%s"}' % generated_at.isoformat(), encoding="utf-8"
        )

        assert cookie_loader.load_cookies_from_pickle("screener") == cookies
