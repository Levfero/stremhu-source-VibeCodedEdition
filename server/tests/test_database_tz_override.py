"""BC-4: STREMHU_TZ / TZ override for the class-level tzlocal lookup."""

import os
import zoneinfo

import tzlocal

from app.common.database import UTCDateTime, _resolve_server_tz


def test_default_path_matches_tzlocal(monkeypatch):
    monkeypatch.delenv("STREMHU_TZ", raising=False)
    monkeypatch.delenv("TZ", raising=False)
    assert _resolve_server_tz().key == tzlocal.get_localzone_name()


def test_stremhu_tz_override_wins(monkeypatch):
    monkeypatch.setenv("STREMHU_TZ", "Europe/Budapest")
    monkeypatch.delenv("TZ", raising=False)
    assert _resolve_server_tz().key == "Europe/Budapest"


def test_tz_fallback_when_stremhu_tz_unset(monkeypatch):
    monkeypatch.delenv("STREMHU_TZ", raising=False)
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert _resolve_server_tz().key == "Asia/Tokyo"


def test_stremhu_tz_beats_tz(monkeypatch):
    monkeypatch.setenv("STREMHU_TZ", "Europe/Budapest")
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert _resolve_server_tz().key == "Europe/Budapest"


def test_server_tz_is_helper_result():
    assert isinstance(UTCDateTime.SERVER_TZ, zoneinfo.ZoneInfo)
    # SERVER_TZ is resolved once at import time, so compare against the
    # import-time environment rather than a cleaned one (containers may set TZ).
    expected = (
        os.environ.get("STREMHU_TZ")
        or os.environ.get("TZ")
        or tzlocal.get_localzone_name()
    )
    assert UTCDateTime.SERVER_TZ.key == expected
