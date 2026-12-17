"""BM-5: the capitalized stream header workaround is intentional and pinned.

The upstream maintainer introduced ``_apply_capitalized_headers`` in
``server/app/modules/stream/router.py`` (commit ``dd1cee67``) as a
player-compatibility workaround so that the raw wire keys
``Content-Length``, ``Content-Range``, ``Accept-Ranges``,
``Cache-Control`` and ``Content-Type`` go out in capitalized form.
Commit ``34226e63`` removed it as "redundant", but the decision is to
KEEP it (restored by revert ``38b21a08``).

These tests drive the ASGI app directly (no TestClient/httpx
normalization) and assert on the raw ``http.response.start`` header
bytes: the pinned header keys must appear exactly in capitalized form
whenever present, and no lowercased variant of them may exist. They
also pin the Range 200/206 semantics, the truncated ranged body, and
the empty-body HEAD contract for both the stream and subtitle
endpoints. Deterministic, no network.
"""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

from app.main import app
from app.modules.playbacks.service import PlaybacksService
from app.modules.stream import active_playback, router as stream_router
from app.modules.stream.schemas import StreamToken
from app.modules.stream.service import StreamService, parse_range_header
from app.modules.stream.utils.stream_token import generate_stream_token
from app.modules.users.models import UserModel

FILE_SIZE = 4096
API_KEY = "bm5-key"

# The five header names whose raw wire keys the workaround capitalizes.
PINNED_CAPITALIZED_HEADERS = (
    b"Content-Length",
    b"Content-Range",
    b"Accept-Ranges",
    b"Cache-Control",
    b"Content-Type",
)


@contextmanager
def _fixture_db():
    yield None


def _run_asgi(
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    """Drive the ASGI app directly and return (status, raw headers, body)."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in (headers or {}).items()
        ],
        "client": ("127.0.0.1", 54321),
        "server": ("testserver", 80),
    }
    messages: list[dict[str, Any]] = []
    body_sent = False

    async def receive():
        # First call delivers the (empty) request body; every later call
        # signals disconnect so StreamingResponse's listener can finish.
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    async def _call():
        await app(scope, receive, send)

    asyncio.run(_call())
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(
        m["body"] for m in messages if m["type"] == "http.response.body"
    )
    return int(start["status"]), list(start["headers"]), body


def _raw_header(raw_headers: list[tuple[bytes, bytes]], name: bytes) -> bytes | None:
    for key, value in raw_headers:
        if key == name:
            return value
    return None


def _assert_no_lowercased_pinned_keys(
    raw_headers: list[tuple[bytes, bytes]],
    exclude: frozenset[bytes] = frozenset(),
) -> None:
    """The whole point of the workaround: no lowercased pinned keys on the wire.

    ``exclude`` lists pinned names whose raw key is intentionally rewritten
    downstream by app middleware (see the subtitle tests).
    """
    keys = {key for key, _ in raw_headers}
    for name in PINNED_CAPITALIZED_HEADERS:
        if name in exclude:
            continue
        assert name.lower() not in keys, f"lowercased raw key {name.lower()!r} leaked"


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


def _subtitle_url(filename: str = "") -> str:
    token = generate_stream_token(
        StreamToken(indexer_id="fixture", torrent_id="1", file_index=0, playback_id="bm5-sub")
    )
    return f"/api/{API_KEY}/subtitles/{token}{filename}"


def _install_subtitle_cache(monkeypatch, media_type: str, disp_name: str, content: bytes) -> None:
    auth = Mock()
    auth.verify_api_key.return_value = UserModel(id="bm5-sub-user", username="fixture")
    monkeypatch.setattr(stream_router, "isolated_db_session", _fixture_db)
    monkeypatch.setattr(stream_router, "create_auth_service", lambda db: auth)
    stream_router._subtitle_content_cache.clear()
    stream_router._put_cached_subtitle(("fixture", "1", 0, False), media_type, disp_name, content)


def test_stream_get_without_range_has_200_and_capitalized_headers(monkeypatch):
    active_playback.clear_active_playbacks()
    _install_stream_endpoint(monkeypatch)
    try:
        status, raw_headers, body = _run_asgi("GET", _stream_url())
    finally:
        active_playback.clear_active_playbacks()
    assert status == 200
    assert len(body) == FILE_SIZE
    assert _raw_header(raw_headers, b"Content-Length") == str(FILE_SIZE).encode()
    assert _raw_header(raw_headers, b"Accept-Ranges") == b"bytes"
    assert _raw_header(raw_headers, b"Cache-Control") == b"no-store, no-transform"
    assert _raw_header(raw_headers, b"Content-Type") is not None
    _assert_no_lowercased_pinned_keys(raw_headers)


def test_stream_get_with_range_has_206_and_capitalized_headers(monkeypatch):
    active_playback.clear_active_playbacks()
    _install_stream_endpoint(monkeypatch)
    try:
        status, raw_headers, body = _run_asgi(
            "GET", _stream_url(), {"Range": "bytes=0-99"}
        )
    finally:
        active_playback.clear_active_playbacks()
    assert status == 206
    assert _raw_header(raw_headers, b"Content-Range") == b"bytes 0-99/4096"
    assert _raw_header(raw_headers, b"Content-Length") == b"100"
    assert _raw_header(raw_headers, b"Accept-Ranges") == b"bytes"
    assert len(body) == 100
    _assert_no_lowercased_pinned_keys(raw_headers)


def test_stream_head_has_capitalized_headers_and_empty_body(monkeypatch):
    active_playback.clear_active_playbacks()
    _install_stream_endpoint(monkeypatch)
    try:
        plain_status, plain_headers, plain_body = _run_asgi("HEAD", _stream_url())
        ranged_status, ranged_headers, ranged_body = _run_asgi(
            "HEAD", _stream_url(), {"Range": "bytes=0-99"}
        )
    finally:
        active_playback.clear_active_playbacks()
    assert plain_status == 200
    assert _raw_header(plain_headers, b"Accept-Ranges") == b"bytes"
    assert _raw_header(plain_headers, b"Cache-Control") == b"no-store, no-transform"
    assert _raw_header(plain_headers, b"Content-Length") == str(FILE_SIZE).encode()
    assert plain_body == b""
    _assert_no_lowercased_pinned_keys(plain_headers)
    assert ranged_status == 206
    assert _raw_header(ranged_headers, b"Content-Range") == b"bytes 0-99/4096"
    assert ranged_body == b""
    _assert_no_lowercased_pinned_keys(ranged_headers)


def test_subtitle_get_has_capitalized_headers_and_body(monkeypatch):
    _install_subtitle_cache(
        monkeypatch, "text/plain; charset=utf-8", "fixture.srt", b"0123456789"
    )
    try:
        status, raw_headers, body = _run_asgi("GET", _subtitle_url())
    finally:
        stream_router._subtitle_content_cache.clear()
    assert status == 200
    assert body == b"0123456789"
    assert _raw_header(raw_headers, b"Content-Length") == b"10"
    assert _raw_header(raw_headers, b"Content-Type") == b"text/plain; charset=utf-8"
    assert _raw_header(raw_headers, b"Accept-Ranges") == b"bytes"
    # Subtitle paths are sensitive: SensitiveResponsePolicy rewrites the
    # helper's capitalized Cache-Control to the lowercase policy key after
    # the response is built, so only this one pinned name is policy-owned.
    assert _raw_header(raw_headers, b"cache-control") == b"no-store"
    # Content-Disposition is not one of the five pinned names, so it keeps
    # Starlette's lowercase raw key; only its value is pinned here.
    assert b'filename="fixture.srt"' in (_raw_header(raw_headers, b"content-disposition") or b"")
    _assert_no_lowercased_pinned_keys(raw_headers, exclude=frozenset({b"Cache-Control"}))


def test_subtitle_head_has_capitalized_headers_and_empty_body(monkeypatch):
    _install_subtitle_cache(
        monkeypatch, "text/plain; charset=utf-8", "fixture.srt", b"0123456789"
    )
    try:
        status, raw_headers, body = _run_asgi("HEAD", _subtitle_url())
    finally:
        stream_router._subtitle_content_cache.clear()
    assert status == 200
    assert body == b""
    assert _raw_header(raw_headers, b"Content-Length") == b"10"
    assert _raw_header(raw_headers, b"Content-Type") == b"text/plain; charset=utf-8"
    assert _raw_header(raw_headers, b"Accept-Ranges") == b"bytes"
    # Policy-rewritten lowercase key, see the GET subtitle test above.
    assert _raw_header(raw_headers, b"cache-control") == b"no-store"
    _assert_no_lowercased_pinned_keys(raw_headers, exclude=frozenset({b"Cache-Control"}))
