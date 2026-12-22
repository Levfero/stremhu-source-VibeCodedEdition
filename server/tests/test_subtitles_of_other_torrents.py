"""Egy felirat nem indíthat el olyan torrentet, amelyet a felhasználó nem néz."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from app.modules.stream import service as stream_service
from app.modules.stream.active_playback import (
    ActivePlaybackRegistry,
    clear_active_playbacks,
    record_active_playback,
)
from app.modules.stream.service import StreamService
from app.modules.users.models import UserModel


class Started(Exception):
    """Idáig csak akkor jut a kérés, ha a torrentet fel is venné."""


@pytest.fixture(autouse=True)
def no_playbacks(monkeypatch):
    monkeypatch.setattr(stream_service, "SUBTITLE_SWITCH_WAIT_SECONDS", 0.2)
    clear_active_playbacks()
    yield
    clear_active_playbacks()


def ask(*, lending: bool = False, can_lend: bool = True, known: bool = False, subtitle: bool = True, streams=()):
    torrents = Mock()
    torrents.find_by_id.return_value = SimpleNamespace(info_hash="h") if known else None
    torrents.can_lend_subtitles.return_value = can_lend
    relay = Mock()
    relay.get_torrent_file.side_effect = Started
    relay.get_active_streams.return_value = [SimpleNamespace(user_id=u, playback_id=p) for u, p in streams]
    files = Mock()
    files.find_by_id.return_value = None
    indexers = Mock(get_torrent_by_torrent_id=AsyncMock(side_effect=Started))
    service = StreamService(torrents, files, indexers, relay, Mock())
    user = UserModel(id="u", username="u", enable_fallback_subtitles=lending)
    return service.prepare_for_stream(
        None, "ncore", "other", 1, require_subtitle=subtitle, subtitle_viewer=user if subtitle else None
    )


async def refused(request) -> bool:
    try:
        await request
    except HTTPException as error:
        assert error.status_code == 403
        return True
    except Started:
        return False
    raise AssertionError("A kérésnek el kellett volna akadnia.")


@pytest.mark.anyio
async def test_subtitle_does_not_start_another_torrent():
    record_active_playback("u", "ncore", "played")
    assert await refused(ask())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"lending": True}, False),
        ({"lending": True, "can_lend": False}, True),  # ott az egész torrent letöltődne
        ({"known": True}, False),  # ez a torrent már fut
        ({"subtitle": False}, False),  # videót bármikor el lehet indítani
    ],
)
async def test_what_may_start_while_something_else_is_played(options, expected):
    record_active_playback("u", "ncore", "played")
    assert await refused(ask(**options)) is expected


@pytest.mark.anyio
async def test_own_subtitle_and_first_request_are_allowed():
    record_active_playback("somebody-else", "ncore", "played")
    assert not await refused(ask())
    record_active_playback("u", "ncore", "played")
    record_active_playback("u", "ncore", "other")
    assert not await refused(ask())


@pytest.mark.anyio
async def test_switching_source_waits_for_the_video():
    record_active_playback("u", "ncore", "played")
    request = asyncio.create_task(refused(ask()))
    await asyncio.sleep(0.03)
    record_active_playback("u", "ncore", "played")  # az előző lejátszás még kér valamit
    await asyncio.sleep(0.03)
    record_active_playback("u", "ncore", "other")
    assert not await request


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("streams", "expected"),
    [
        ([("u", "p")], True),  # egyetlen hosszú kérésen át tölt
        ([("u", "subtitle")], False),  # a feliratletöltés nem lejátszás
        ([("somebody-else", "p")], False),
    ],
)
async def test_open_connection_counts_as_playing(streams, expected):
    assert await refused(ask(streams=streams)) is expected


def test_stopped_playback_does_not_block_the_next_subtitle():
    now = [0.0]
    registry = ActivePlaybackRegistry(clock=lambda: now[0])
    registry.record("u", "ncore-played")
    assert registry.plays_another("u", "ncore-other", connected=False)
    now[0] = 31.0
    assert not registry.plays_another("u", "ncore-other", connected=False)
    assert registry.plays_another("u", "ncore-other", connected=True)
    assert not registry.plays_another("u", "ncore-played", connected=True)
