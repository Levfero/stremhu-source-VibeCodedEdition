"""BM-5: header-name casing is left to Starlette's normalization.

The stream router used to rewrite ``raw_headers`` keys to capitalized
forms via ``_apply_capitalized_headers``. Starlette stores raw header
bytes lowercase and MutableHeaders lookups are case-insensitive, so the
wrapper was redundant. These tests pin the resulting wire contract for
the stream and subtitle endpoints and the normalization behavior the
refactor relies on.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

from fastapi import Response
from fastapi.testclient import TestClient

from app.main import app
from app.modules.playbacks.service import PlaybacksService
from app.modules.stream import active_playback, router as stream_router
from app.modules.stream.schemas import StreamToken
from app.modules.stream.service import StreamService, parse_range_header
from app.modules.stream.utils.stream_token import generate_stream_token
from app.modules.users.models import UserModel

FILE_SIZE = 4096
API_KEY = "bm5-key"


@contextmanager
def _fixture_db():
    yield None


def _stream_url(playback_id: str = "bm5-p") -> str:
    token = generate_stream_token(
        StreamToken(indexer_id="fixture", torrent_id="1", file_index=0, playback_id=playback_id)
    )
    return f"/api/{API_KEY}/stream/{token}"


def _install_stream_endpoint(monkeypatch) -> None:
    """Real stream endpoint with faked auth/relay/storage, mirroring test_playback_history_recording."""
    auth = Mock()
    auth.verify_api_key.return_value = UserModel(id="bm5-user", username="fixture")
    relay = Mock()
    relay.get_active_streams.return_value = []

    async def _body(stream_start_byte: int, stream_end_byte: int, **kwargs):
        async def chunks():
            yield b"\0" * (stream_end_byte - stream_start_byte + 1)

        return chunks()

    file = cast(
        Any,
        SimpleNamespace(
            name="movie.mkv",
            size=FILE_SIZE,
            torrent=SimpleNamespace(name="movie"),
            stream=AsyncMock(side_effect=_body),
        ),
    )

    service = object.__new__(StreamService)

    async def _prepare(range_header, **kwargs):
        return parse_range_header(FILE_SIZE, range_header), file

    service.prepare_for_stream = AsyncMock(side_effect=_prepare)
    service.save_playback_history = AsyncMock()

    monkeypatch.setattr(stream_router, "isolated_db_session", _fixture_db)
    monkeypatch.setattr(stream_router, "create_auth_service", lambda db: auth)
    monkeypatch.setattr(stream_router, "get_relay_service", lambda: relay)
    monkeypatch.setattr(stream_router, "create_playback_histories_service", lambda db: None)
    monkeypatch.setattr(
        stream_router,
        "create_playbacks_service",
        lambda **kwargs: PlaybacksService(
            relay_service=kwargs["relay_service"],
            playback_histories_service=kwargs["playback_histories_service"],
        ),
    )
    monkeypatch.setattr(stream_router, "create_stream_service", lambda db: service)


def test_raw_header_keys_are_lowercase_bytes():
    """Pins the Starlette normalization the refactor relies on."""
    response = Response(
        content=b"x",
        headers={"Content-Length": "1", "Accept-Ranges": "bytes", "Cache-Control": "no-store"},
    )
    keys = [key for key, _ in response.raw_headers]
    assert keys == [key.lower() for key in keys]
    assert b"content-length" in keys
    assert b"accept-ranges" in keys
    assert b"cache-control" in keys


def test_stream_get_without_range(monkeypatch):
    active_playback.clear_active_playbacks()
    _install_stream_endpoint(monkeypatch)
    try:
        response = TestClient(app).get(_stream_url())
    finally:
        active_playback.clear_active_playbacks()
    assert response.status_code == 200
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["cache-control"] == "no-store, no-transform"
    assert response.headers["content-length"] == str(FILE_SIZE)
    assert len(response.content) == FILE_SIZE


def test_stream_get_with_range(monkeypatch):
    active_playback.clear_active_playbacks()
    _install_stream_endpoint(monkeypatch)
    try:
        response = TestClient(app).get(_stream_url(), headers={"Range": "bytes=0-99"})
    finally:
        active_playback.clear_active_playbacks()
    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes 0-99/{FILE_SIZE}"
    assert response.headers["content-length"] == "100"
    assert response.headers["accept-ranges"] == "bytes"
    assert len(response.content) == 100


def test_stream_head_has_headers_and_empty_body(monkeypatch):
    active_playback.clear_active_playbacks()
    _install_stream_endpoint(monkeypatch)
    try:
        plain = TestClient(app).head(_stream_url())
        ranged = TestClient(app).head(_stream_url(), headers={"Range": "bytes=0-99"})
    finally:
        active_playback.clear_active_playbacks()
    assert plain.status_code == 200
    assert plain.headers["accept-ranges"] == "bytes"
    assert plain.headers["cache-control"] == "no-store, no-transform"
    assert plain.headers["content-length"] == str(FILE_SIZE)
    assert plain.content == b""
    assert ranged.status_code == 206
    assert ranged.headers["content-range"] == f"bytes 0-99/{FILE_SIZE}"
    assert ranged.content == b""


def _subtitle_url(filename: str = "") -> str:
    token = generate_stream_token(
        StreamToken(indexer_id="fixture", torrent_id="1", file_index=0, playback_id="bm5-sub")
    )
    return f"/api/{API_KEY}/subtitles/{token}{filename}"


def _install_subtitle_cache(monkeypatch, cache_key_flag: bool, media_type: str, disp_name: str, content: bytes) -> None:
    auth = Mock()
    auth.verify_api_key.return_value = UserModel(id="bm5-sub-user", username="fixture")
    monkeypatch.setattr(stream_router, "isolated_db_session", _fixture_db)
    monkeypatch.setattr(stream_router, "create_auth_service", lambda db: auth)
    stream_router._subtitle_content_cache.clear()
    stream_router._put_cached_subtitle(("fixture", "1", 0, cache_key_flag), media_type, disp_name, content)


def test_subtitle_get_headers_and_body(monkeypatch):
    _install_subtitle_cache(monkeypatch, False, "text/plain; charset=utf-8", "fixture.srt", b"0123456789")
    try:
        response = TestClient(app).get(_subtitle_url())
    finally:
        stream_router._subtitle_content_cache.clear()
    assert response.status_code == 200
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["access-control-allow-headers"] == "*"
    assert 'filename="fixture.srt"' in response.headers["content-disposition"]
    assert response.headers["content-length"] == "10"
    assert response.content == b"0123456789"


def test_subtitle_get_with_range(monkeypatch):
    _install_subtitle_cache(monkeypatch, False, "text/plain; charset=utf-8", "fixture.srt", b"0123456789")
    try:
        response = TestClient(app).get(_subtitle_url(), headers={"Range": "bytes=2-4"})
    finally:
        stream_router._subtitle_content_cache.clear()
    assert response.status_code == 206
    assert response.headers["content-range"] == "bytes 2-4/10"
    assert response.headers["content-length"] == "3"
    assert response.content == b"234"


def test_subtitle_head_has_headers_and_empty_body(monkeypatch):
    _install_subtitle_cache(monkeypatch, False, "text/plain; charset=utf-8", "fixture.srt", b"0123456789")
    try:
        response = TestClient(app).head(_subtitle_url())
    finally:
        stream_router._subtitle_content_cache.clear()
    assert response.status_code == 200
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["cache-control"] == "no-store"
    assert 'filename="fixture.srt"' in response.headers["content-disposition"]
    assert response.headers["content-length"] == "10"
    assert response.content == b""


def test_subtitle_vtt_path_headers_and_body(monkeypatch):
    vtt = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nFixture\n"
    _install_subtitle_cache(monkeypatch, True, "text/vtt; charset=utf-8", "fixture.vtt", vtt)
    try:
        response = TestClient(app).get(_subtitle_url("/fixture.vtt"))
    finally:
        stream_router._subtitle_content_cache.clear()
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/vtt; charset=utf-8"
    assert 'filename="fixture.vtt"' in response.headers["content-disposition"]
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["content-length"] == str(len(vtt))
    assert response.content == vtt
