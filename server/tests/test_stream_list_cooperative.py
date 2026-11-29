"""A streamlista és a katalóguskeresés CPU-munkája (feloldás, formázás, szűrés) nem állíthatja meg
tartósan az event loopot, és a SeriesParser eredménytára nem keverheti össze a hívásokat."""

import asyncio
import time
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest

from app.common.async_utils import CooperativeSlice
from app.modules.stremio.catalogs_service import StremioCatalogsService
from app.modules.stremio.enums import MediaType
from app.modules.stremio.schemas import ImdbStreamId, ParsedExtra, StremioStream
from app.modules.stremio.service import StremioService
from app.modules.torrent_streams.schemas import SeriesInfo, TorrentStream
from app.modules.torrent_streams.service import TorrentStreamsService
from app.modules.torrent_streams.utils.series_parser import SeriesParser
from tests.helpers import create_torrent_source, stream_profile

# Sok rövid elem: egyben futtatva a loop a teljes időre (30 × 15 ms) megállna; kooperatívan
# legfeljebb egy szeletnyi (≈ 5 ms + egy elem) szünet keletkezik.
_ITEMS = 30
_ITEM_SECONDS = 0.015
_MAX_LOOP_GAP_SECONDS = 0.1


def test_cached_parse_keeps_context_and_standalone_flag_apart():
    name = "Show 105.mkv"

    assert SeriesParser(name).parse() == ([], [105])
    assert SeriesParser(name).parse(context_seasons=[1]) == ([1], [105, 5])
    assert SeriesParser(name).parse(context_seasons=[]) == ([], [105])
    assert SeriesParser(name).parse(allow_standalone_episode=False) == ([], [])
    # Ismételt hívás után is ugyanaz, sorrendtől függetlenül
    assert SeriesParser(name).parse(context_seasons=[1]) == ([1], [105, 5])
    assert SeriesParser(name).parse() == ([], [105])


def test_cached_parse_returns_independent_lists():
    name = "Show.Name.S02E05.1080p.WEB-DL.mkv"
    seasons, episodes = SeriesParser(name).parse()
    seasons.append(99)
    episodes.clear()

    assert SeriesParser(name).parse() == ([2], [5])


@pytest.mark.anyio
async def test_checkpoint_lets_a_woken_task_run_before_the_next_slice():
    order: list[str] = []

    async def waiter() -> None:
        await asyncio.sleep(0.001)
        order.append("waiter")

    task = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    # CPU-munka, közben a waiter időzítője lejár. Windowson a loop órája (monotonic, Python
    # 3.12) 15,6 ms-os lépésű: rövidebb munka alatt a határidő a loop szerint még nem telne le.
    time.sleep(0.04)
    await CooperativeSlice(budget_seconds=0).checkpoint()
    order.append("next-slice")
    await task

    assert order == ["waiter", "next-slice"]


async def _max_loop_gap(work) -> tuple[Any, float]:
    """A munka közben 5 ms-onként ébredő ticker leghosszabb kimaradása."""
    gaps: list[float] = []
    done = asyncio.Event()

    async def ticker() -> None:
        last = time.perf_counter()
        while not done.is_set():
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.02)
    gaps.clear()
    try:
        result = await work()
    finally:
        done.set()
        await tick
    return result, max(gaps, default=0.0)


def _slow(function):
    def wrapper(*args, **kwargs):
        time.sleep(_ITEM_SECONDS)
        return function(*args, **kwargs)

    return wrapper


def _series_sources():
    files = [f"Show.Name.S02E{e:02d}.1080p.WEB-DL.HUN.mkv" for e in range(1, 4)]
    return [
        create_torrent_source("ncore", "nCore", f"t{i}", f"Show.Name.S02.1080p.WEB-DL.HUN-G{i}", files=files)
        for i in range(_ITEMS)
    ]


def _user():
    return SimpleNamespace(
        api_key="fixture-key",
        attribute_exclusions=[],
        preference_definitions=[],
        torrent_seed=None,
        enable_smart_filter=False,
        enable_stream_deduplication=True,
        enable_downloaded_marker=True,
    )


@pytest.mark.anyio
async def test_stream_resolution_yields_to_the_event_loop():
    provider = SimpleNamespace(find_by_imdb_id=AsyncMock(return_value=(_series_sources(), [])))
    service = TorrentStreamsService(
        db=cast(Any, None),
        torrent_source_provider_service=cast(Any, provider),
        torrents_service=cast(Any, SimpleNamespace(is_file_downloaded=lambda **_: False)),
        settings_service=cast(Any, SimpleNamespace(get_app_url=lambda: "https://fixture.invalid")),
        preferences_service=cast(Any, SimpleNamespace(get_list=lambda: [])),
    )

    with patch.object(TorrentStream, "from_imdb_id", _slow(TorrentStream.from_imdb_id)):
        (streams, errors), gap = await _max_loop_gap(
            lambda: service.find_by_imdb(
                profile=stream_profile(_user()),
                imdb_id="tt0000001",
                series=SeriesInfo(season=2, episode=2),
            )
        )

    assert errors == []
    assert sorted(s.torrent_id for s in streams) == sorted(f"t{i}" for i in range(_ITEMS))
    assert {s.file_index for s in streams} == {1}
    assert gap < _MAX_LOOP_GAP_SECONDS


@pytest.mark.anyio
async def test_stremio_stream_formatting_yields_to_the_event_loop():
    torrent_streams = [
        TorrentStream.from_imdb_id(
            indexer_torrent=source.indexer_torrent,
            torrent_file=source.torrent_file,
            app_url="https://fixture.invalid",
            api_key="fixture-key",
            series=SeriesInfo(season=2, episode=3),
        )
        for source in _series_sources()
    ]
    torrent_streams_service = SimpleNamespace(
        find_by_imdb=AsyncMock(return_value=(torrent_streams, [])),
        _torrent_source_provider_service=None,
    )
    stremio_service = StremioService(
        torrent_streams_service=cast(Any, torrent_streams_service),
        settings_service=cast(Any, SimpleNamespace(get_app_url=lambda: "https://fixture.invalid")),
        tvdb_resolver_service=cast(Any, SimpleNamespace()),
    )

    with patch.object(
        StremioStream, "from_imdb_torrent_stream", _slow(StremioStream.from_imdb_torrent_stream)
    ):
        streams, gap = await _max_loop_gap(
            lambda: stremio_service._get_streams_uncached(
                stream_profile(_user()),
                ImdbStreamId(imdb_id="tt0000001", series_info=SeriesInfo(season=2, episode=3)),
            )
        )

    assert [s.url for s in streams] == [t.play_url for t in torrent_streams if t is not None]
    assert gap < _MAX_LOOP_GAP_SECONDS


@pytest.mark.anyio
async def test_catalog_name_search_yields_to_the_event_loop():
    # Filmkeresés: a szűrő minden torrent nevét és videófájlját elemzi (nincs epizód, nincs rövidzár)
    sources = [
        create_torrent_source(
            "ncore", "nCore", f"m{i}", f"Movie.Title.2023.1080p.WEB-DL.HUN-G{i}",
            files=[f"Movie.Title.2023.1080p.WEB-DL.HUN-G{i}.mkv"], seeders=_ITEMS - i,
        )
        for i in range(_ITEMS)
    ]
    provider = SimpleNamespace(find_by_query=AsyncMock(return_value=(sources, [])))
    catalogs = StremioCatalogsService(
        torrent_files_service=cast(Any, SimpleNamespace()),
        torrent_source_provider_service=cast(Any, provider),
        isolated_torrent_files_service=cast(Any, SimpleNamespace()),
    )

    with patch.object(SeriesParser, "parse", _slow(SeriesParser.parse)):
        response, gap = await _max_loop_gap(
            lambda: catalogs.get_catalog(MediaType.MOVIE, "search", ParsedExtra(search="Movie Title"))
        )

    assert [meta.name for meta in response.metas] == [s.torrent_file.info.name for s in sources]
    assert gap < _MAX_LOOP_GAP_SECONDS
