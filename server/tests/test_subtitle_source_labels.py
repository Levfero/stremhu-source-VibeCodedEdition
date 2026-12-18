"""A felirat forrásának jelölése („Mellékelt” / „Másik forrásból”) és az egységes URL/id."""

import os
import sys
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote, unquote

import pytest
from fastapi import HTTPException, Request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import create_torrent_source, stub_profile_reader

from app.modules.playbacks.service import PlaybacksService
from app.modules.stream.active_playback import (
    clear_active_playbacks,
    record_active_playback,
)
from app.modules.stream.schemas import SUBTITLE_PLAYBACK_ID
from app.modules.stream.utils.stream_token import parse_stream_token
from app.modules.stremio import router as stremio_router
from app.modules.stremio.enums import MediaType
from app.modules.stremio.schemas import ImdbStreamId, StremioStream, StremioSubtitle
from app.modules.stremio.service import StremioService, invalidate_stream_cache
from app.modules.stremio.tvdb_resolver import TvdbResolver
from app.modules.torrent_streams.schemas import TorrentStream
from app.modules.users.models import UserModel

MOVIE_ID = ImdbStreamId(imdb_id="tt7654321", series_info=None)
NUVIO_USER_AGENTS = ["Nuvio/1.2.0", "okhttp/5.3.2"]
BROWSER_USER_AGENT = "Mozilla/5.0 (Web0S; Linux/SmartTV) AppleWebKit/537.36"


@pytest.fixture(autouse=True)
def _clean_shared_state():
    clear_active_playbacks()
    invalidate_stream_cache()
    yield
    clear_active_playbacks()
    invalidate_stream_cache()


def _torrent_stream(
    torrent_id: str,
    files: list[str],
    *,
    indexer: tuple[str, str] = ("ncore", "nCore"),
    file_size: int = 50_000,
) -> TorrentStream:
    """A valódi feloldási úton előállított, aláírt stream (mint egy új keresés után)."""
    source = create_torrent_source(
        *indexer, torrent_id, f"Teszt.Film.{torrent_id}", files=files, file_size=file_size
    )
    stream = TorrentStream.from_imdb_id(
        indexer_torrent=source.indexer_torrent,
        torrent_file=source.torrent_file,
        app_url="https://fixture.invalid",
        api_key="secret-key",
    )
    assert stream is not None
    stream.ensure_urls()
    return stream


def _with_subtitle(**kwargs: Any) -> TorrentStream:
    return _torrent_stream("100", ["film.mkv", "film.srt"], **kwargs)


def _without_subtitle() -> TorrentStream:
    return _torrent_stream("200", ["masik.mkv"], indexer=("hun", "HunTorrent"), file_size=70_000)


def _service(*torrent_streams: TorrentStream) -> StremioService:
    torrent_streams_service = AsyncMock()
    torrent_streams_service.read_stream_profile = stub_profile_reader()
    torrent_streams_service.find_by_imdb.return_value = (list(torrent_streams), [])
    tvdb_resolver = AsyncMock(spec=TvdbResolver)
    tvdb_resolver.get_alternate_imdb_ids.return_value = []
    return StremioService(
        torrent_streams_service=torrent_streams_service,
        settings_service=Mock(),
        tvdb_resolver_service=tvdb_resolver,
    )


def _full_download(stream: TorrentStream) -> TorrentStream:
    """A stream trackerén be van kapcsolva a „Teljes torrent letöltése”."""
    stream.indexer_account = stream.indexer_account.model_copy(
        update={"download_full_torrent": True}
    )
    return stream


def _user(*, borrowing: bool = True) -> UserModel:
    return UserModel(
        id="label-user", username="fixture", api_key="secret-key",
        enable_fallback_subtitles=borrowing,
    )


def _labels(stream: StremioStream) -> list[str | None]:
    return [sub.label for sub in stream.subtitles or []]


def test_attached_subtitles_are_labelled_numbered_and_keep_the_forced_marker():
    torrent_stream = _torrent_stream(
        "100",
        ["film.mkv", "film.hun.srt", "film.hun.forced.srt", "film.magyar.srt"],
    )
    stream = StremioStream.from_imdb_torrent_stream(torrent_stream)

    assert sorted(label or "" for label in _labels(stream)) == [
        "Mellékelt", "Mellékelt (Forced)", "Mellékelt 2",
    ]


@pytest.mark.anyio
async def test_borrowed_subtitle_names_the_source_and_leaves_the_owner_untouched():
    streams = await _service(_without_subtitle(), _with_subtitle()).get_streams(_user(), MOVIE_ID)

    assert _labels(streams[0]) == ["Másik forrásból - nCore"]
    assert _labels(streams[1]) == ["Mellékelt"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("played", "expected"),
    [(("hun", "200"), "Másik forrásból - nCore"), (("ncore", "100"), "Mellékelt")],
)
async def test_subtitle_list_label_follows_the_played_torrent(played, expected):
    """Azonos URL mellett is a lejátszott torrent dönti el, mellékelt-e vagy kölcsönzött."""
    user = _user()
    record_active_playback(user.id, *played)

    subtitles = await _service(_without_subtitle(), _with_subtitle()).get_subtitles(user, MOVIE_ID)

    assert [sub.label for sub in subtitles] == [expected]


@pytest.mark.anyio
async def test_subtitle_label_is_neutral_when_the_played_torrent_is_unknown():
    subtitles = await _service(_without_subtitle(), _with_subtitle()).get_subtitles(_user(), MOVIE_ID)

    assert [sub.label for sub in subtitles] == ["Magyar"]


@pytest.mark.anyio
async def test_single_source_is_attached_without_knowing_the_playback():
    subtitles = await _service(_with_subtitle()).get_subtitles(_user(), MOVIE_ID)

    assert [sub.label for sub in subtitles] == ["Mellékelt"]


@pytest.mark.anyio
@pytest.mark.parametrize("full_download_on", ["source", "played"])
async def test_subtitle_list_never_borrows_when_full_download_is_on(full_download_on):
    """A külön feliratlista sem indíthatja el egy másik torrent teljes letöltését."""
    played, source = _without_subtitle(), _with_subtitle()
    _full_download(source if full_download_on == "source" else played)
    user = _user()
    service = _service(played, source)
    record_active_playback(user.id, "hun", "200")

    assert _labels((await service.get_streams(user, MOVIE_ID))[0]) == []
    assert await service.get_subtitles(user, MOVIE_ID) == []
    assert await service.get_subtitles(user, MOVIE_ID, extra="videoSize=70000") == []


@pytest.mark.anyio
async def test_owner_keeps_its_subtitle_with_full_download():
    user = _user()
    record_active_playback(user.id, "ncore", "100")
    service = _service(_without_subtitle(), _full_download(_with_subtitle()))

    assert [sub.label for sub in await service.get_subtitles(user, MOVIE_ID)] == ["Mellékelt"]


@pytest.mark.anyio
async def test_unknown_playback_skips_full_download_sources():
    full = _full_download(_with_subtitle())
    lender = _torrent_stream(
        "300", ["harmadik.mkv", "harmadik.srt"], indexer=("bit", "BitHUmen"), file_size=90_000
    )

    assert await _service(_without_subtitle(), full).get_subtitles(_user(), MOVIE_ID) == []

    invalidate_stream_cache()
    subtitles = await _service(full, lender).get_subtitles(_user(), MOVIE_ID)
    assert [(sub.id, sub.label) for sub in subtitles] == [("300-1", "Magyar")]


def test_subtitle_url_survives_a_new_search_but_playback_stays_unique():
    first, second = _with_subtitle(), _with_subtitle()
    assert first.subtitles and second.subtitles

    assert first.subtitles[0].url == second.subtitles[0].url
    assert first.play_url != second.play_url

    token = parse_stream_token(first.subtitles[0].url.split("/subtitles/")[1].split("/")[0])
    assert (token.indexer_id, token.torrent_id, token.file_index) == ("ncore", "100", 1)


def test_subtitle_download_does_not_count_as_a_playback():
    user = UserModel(id="limited", username="fixture", max_concurrent_streams=1)
    relay = Mock()
    histories = Mock()
    service = PlaybacksService(relay_service=relay, playback_histories_service=histories)
    subtitle = SimpleNamespace(user_id=user.id, playback_id=SUBTITLE_PLAYBACK_ID)
    video = SimpleNamespace(user_id=user.id, playback_id="video-playback")

    relay.get_active_streams.return_value = [subtitle]
    service.check_playback_limit(user, current_playback_id="new-playback")
    assert service.get_active_playbacks() == []
    histories.find_by_id.assert_not_called()

    # A valódi lejátszás továbbra is beleszámít
    relay.get_active_streams.return_value = [subtitle, video]
    with pytest.raises(HTTPException) as denied:
        service.check_playback_limit(user, current_playback_id="new-playback")
    assert denied.value.status_code == 403


def _request(user_agent: str | None) -> Request:
    headers = [(b"user-agent", user_agent.encode())] if user_agent is not None else []
    return Request({"type": "http", "headers": headers, "query_string": b""})


async def _listed_and_fetched(service: StremioService, user: UserModel, user_agent: str | None):
    """Ugyanannak a streamnek a csatolt és a külön lekért felirata, JSON-ként."""
    request = _request(user_agent)
    common: dict[str, Any] = {
        "request": request, "media_type": MediaType.MOVIE, "parsed_id": MOVIE_ID,
        "stremio_service": service, "user": user,
    }
    listed = (await stremio_router.streams(**common)).model_dump(by_alias=True)
    fetched = (await stremio_router.subtitles(**common, extra="videoSize=70000")).model_dump(by_alias=True)
    return cast(Any, listed["streams"][0]["subtitles"]), cast(Any, fetched["subtitles"])


@pytest.mark.anyio
@pytest.mark.parametrize("user_agent", NUVIO_USER_AGENTS)
async def test_nuvio_apps_get_the_same_subtitle_identity_on_both_paths(user_agent):
    listed, fetched = await _listed_and_fetched(
        _service(_without_subtitle(), _with_subtitle()), _user(), user_agent
    )

    assert listed == fetched
    assert len(listed) == 1
    assert listed[0]["id"] == listed[0]["url"]
    assert set(listed[0]) == {"id", "url", "lang", "label"}


@pytest.mark.anyio
@pytest.mark.parametrize("user_agent", [BROWSER_USER_AGENT, None])
async def test_other_clients_keep_the_short_id_even_after_a_nuvio_request(user_agent):
    """A böngészős kliens kiírhatja az id-t, ezért abban nem lehet API-kulcsos URL."""
    service, user = _service(_without_subtitle(), _with_subtitle()), _user()
    await _listed_and_fetched(service, user, "Nuvio/1.2.0")

    listed, fetched = await _listed_and_fetched(service, user, user_agent)

    assert listed == fetched
    assert listed[0]["id"] == "100-1"


# --- Eredeti és konvertált ASS/SSA ---

MIB = 1024 * 1024
ORIGINAL, CONVERTED = "Mellékelt", "Mellékelt (konvertált)"


def _typeset(**kwargs: Any) -> TorrentStream:
    return _torrent_stream("100", ["film.mkv", "Film őszi.ASS"], **kwargs)


def test_ass_is_offered_converted_and_original_with_the_same_token():
    converted, original = StremioStream.from_imdb_torrent_stream(_typeset()).subtitles or []

    assert (converted.label, original.label) == (CONVERTED, ORIGINAL)
    assert (converted.id, original.id) == ("100-1", "100-1-original")
    base, name = original.url.rsplit("/", 1)
    assert unquote(name) == "Film őszi.ASS"
    assert converted.url == f"{base}/{quote('Film őszi.vtt')}"


def test_numbering_and_forced_marker_count_each_file_once():
    torrent_stream = _torrent_stream(
        "100", ["film.mkv", "film.hun.ass", "film.hun.forced.ass", "film.magyar.srt"]
    )
    labels = _labels(StremioStream.from_imdb_torrent_stream(torrent_stream))

    assert sorted(label or "" for label in labels) in (
        ["Mellékelt", "Mellékelt (Forced)", "Mellékelt (konvertált)", "Mellékelt (konvertált) (Forced)", "Mellékelt 2"],
        ["Mellékelt", "Mellékelt (Forced)", "Mellékelt (konvertált) (Forced)", "Mellékelt 2", "Mellékelt 2 (konvertált)"],
    )


@pytest.mark.anyio
async def test_borrowed_ass_keeps_both_variants_and_the_converted_mark():
    streams = await _service(_without_subtitle(), _typeset()).get_streams(_user(), MOVIE_ID)

    assert _labels(streams[0]) == ["Másik forrásból - nCore (konvertált)", "Másik forrásból - nCore"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("user_agent", "size", "expected"),
    [
        ("Nuvio/1.2.0", 1 * MIB, [ORIGINAL, CONVERTED]),
        ("Nuvio/1.2.0", 17 * MIB, [CONVERTED, ORIGINAL]),  # telefonnak és tévének túl nagy
        ("okhttp/5.3.2", 79 * MIB, [ORIGINAL, CONVERTED]),  # asztali mpv
        (BROWSER_USER_AGENT, 1 * MIB, [CONVERTED, ORIGINAL]),
        (None, 1 * MIB, [CONVERTED, ORIGINAL]),
    ],
)
async def test_first_subtitle_is_the_one_the_client_can_show(user_agent, size, expected):
    service = _service(_typeset(file_size=size))
    request = _request(user_agent)
    common: dict[str, Any] = {
        "request": request, "media_type": MediaType.MOVIE, "parsed_id": MOVIE_ID,
        "stremio_service": service, "user": _user(),
    }
    for _ in range(2):  # a közös cache-elt lista sorrendje nem változhat meg
        listed = (await stremio_router.streams(**common)).streams[0].subtitles or []
        fetched = (await stremio_router.subtitles(**common)).subtitles
        assert [sub.label for sub in listed] == expected
        assert [(sub.id, sub.url) for sub in fetched] == [(sub.id, sub.url) for sub in listed]


def test_only_the_converted_neighbour_moves_behind_its_original():
    torrent_stream = _torrent_stream("100", ["film.mkv", "a.hun.srt", "b.hun.ass", "c.hun.ass"])
    subtitles = StremioStream.from_imdb_torrent_stream(torrent_stream).subtitles or []
    names = [unquote(s.url.rsplit("/", 1)[1]) for s in StremioSubtitle.originals_first(subtitles, None)]

    assert names.index("b.hun.vtt") == names.index("b.hun.ass") + 1
    assert names.index("c.hun.vtt") == names.index("c.hun.ass") + 1
    assert len(names) == 5
