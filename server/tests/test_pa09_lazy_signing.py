"""PA09 viselkedés-tesztek: O(1) videó-ellenőrzés és lusta tokenaláírás."""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import create_torrent_source

from app.common.torrent_info import (
    has_video_extension,
    sanitize_filename_for_content_type,
)
from app.modules.indexer_accounts.schemas import IndexerAccountRef, IndexerDefinitionRef
from app.modules.stream.schemas import SUBTITLE_PLAYBACK_ID
from app.modules.torrent_streams import schemas as schemas_module
from app.modules.torrent_streams.profile import StreamProfile
from app.modules.torrent_streams.schemas import TorrentStream
from app.modules.torrent_streams.service import TorrentStreamsService
from app.modules.torrent_streams.utils.resolver_helpers import is_video


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Movie.2023.1080p.BluRay.x264.mkv", True),
        ("Movie.MKV", True),
        ("Subs/hun.srt", False),
        ("info.nfo", False),
        ("sample.mkv", True),
        ("noext", False),
        ("Anime #01.mkv", True),
        ("What?.mkv", True),
        ("My Movie.mkv", True),
        ("archive.zip", False),
    ],
)
def test_has_video_extension(name: str, expected: bool) -> None:
    assert has_video_extension(name) is expected
    assert is_video(name) is expected


def test_sanitize_replaces_unsafe_chars() -> None:
    assert sanitize_filename_for_content_type("a#b?c d.mkv") == "a_b_c_d.mkv"


def _account() -> IndexerAccountRef:
    return IndexerAccountRef(
        indexer_id="i",
        indexer_definition=IndexerDefinitionRef(
            id="i", name="n", url="u", details_path="d",
            requires_full_download=False, supports_totp=False, disabled=False, order=0,
        ),
    )


def test_pydantic_play_url_alias_and_dump() -> None:
    stream = TorrentStream(  # pyright: ignore[reportCallIssue]
        indexer_account=_account(),
        torrent_id="t", info_hash="h", torrent_name="n", file_name="f.mkv",
        file_size=1, file_index=0,
        playUrl="https://a/api/k/stream/tok",  # pyright: ignore[reportCallIssue]
    )
    assert stream.play_url == "https://a/api/k/stream/tok"
    assert "playUrl" in stream.model_dump(by_alias=True)
    assert stream.model_dump()["play_url"] == "https://a/api/k/stream/tok"


def test_from_imdb_id_lazy_then_ensure(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(
        schemas_module, "generate_stream_token", lambda token: calls.append(token) or "tok"
    )
    source = create_torrent_source(
        "ncore", "nCore", "t1", "Show.Name.S02E01.1080p.HUN-GRP",
        files=["Show.Name.S02E01.1080p.HUN-GRP.mkv", "Subs/Show.Name.S02E01.hun.srt"],
        seeders=5,
    )
    stream = TorrentStream.from_imdb_id(
        indexer_torrent=source.indexer_torrent,
        torrent_file=source.torrent_file,
        series=None, app_url="https://a", api_key="k",
    )
    assert stream is not None
    assert calls == []
    stream.ensure_urls()
    assert len(calls) == 1 + len(stream.subtitles or [])
    # A felirat állandó azonosítót kap, hogy az URL-je új keresés után is azonos legyen
    assert stream.subtitles
    assert calls[-1].playback_id == SUBTITLE_PLAYBACK_ID != calls[0].playback_id
    assert stream.play_url.startswith("https://a/api/k/stream/tok")
    for sub in stream.subtitles or []:
        assert sub.url.startswith("https://a/api/k/subtitles/tok/")


class _StubProvider:
    def __init__(self, sources):
        self.sources = sources

    async def find_by_imdb_id(self, imdb_id, allow_stale=True):
        return list(self.sources), []

    async def find_by_query(self, q):
        return [], []


def _profile(excluded: frozenset[str]) -> StreamProfile:
    return StreamProfile(
        user_id="u", api_key="k", app_url="https://a", torrent_seed=None,
        enable_smart_filter=True, smart_filter_limit=10,
        smart_filter_grouping_preference_id=None, enable_stream_deduplication=False,
        enable_downloaded_marker=False, enable_fallback_subtitles=False,
        excluded_attribute_ids=excluded, preference_ranks=(),
        preference_multiple={}, preference_strict_exclusion={},
    )


def _service(sources) -> TorrentStreamsService:
    return TorrentStreamsService(
        db=None,  # type: ignore[arg-type]
        torrent_source_provider_service=_StubProvider(sources),  # type: ignore[arg-type]
        torrents_service=None,  # type: ignore[arg-type]
        settings_service=None,  # type: ignore[arg-type]
        preferences_service=None,  # type: ignore[arg-type]
        indexer_definitions_service=None,
    )


def test_find_by_imdb_signs_only_survivors(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(
        schemas_module, "generate_stream_token", lambda token: calls.append(token) or "tok"
    )
    cut = create_torrent_source(
        "ncore", "nCore", "c1", "Show.Name.S02E01.720p.HUN-GRP",
        files=["Show.Name.S02E01.720p.HUN-GRP.mkv"], seeders=1,
    )
    keep = create_torrent_source(
        "ncore", "nCore", "k1", "Show.Name.S02E01.1080p.HUN-GRP",
        files=["Show.Name.S02E01.1080p.HUN-GRP.mkv", "Subs/Show.Name.S02E01.hun.srt"],
        seeders=9,
    )
    streams, _errors = asyncio.run(
        _service([cut, keep]).find_by_imdb(_profile(frozenset({"720p"})), imdb_id="tt1")
    )
    assert len(streams) == 1
    assert streams[0].torrent_id == "k1"
    assert len(calls) == 1 + len(streams[0].subtitles or [])


def test_deduplicate_does_not_sign_early(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(
        schemas_module, "generate_stream_token", lambda token: calls.append(token) or "tok"
    )
    primary = TorrentStream(
        indexer_account=_account(), torrent_id="p1", info_hash="h", torrent_name="n",
        file_name="f.mkv", file_size=1, file_index=0, play_url="",
    )
    primary._sign = schemas_module.StreamSignSpec(
        indexer_id="i", torrent_id="p1", file_index=0, app_url="https://a", api_key="k",
    )
    other = TorrentStream(
        indexer_account=_account(), torrent_id="w1", info_hash="h", torrent_name="n",
        file_name="f.mkv", file_size=1, file_index=0, play_url="",
        is_persisted_torrent=True, is_last_used=True,
    )
    other._sign = schemas_module.StreamSignSpec(
        indexer_id="i", torrent_id="w1", file_index=0, app_url="https://a", api_key="k",
    )
    merged = _service([])._deduplicate_torrent_streams([primary, other])
    assert calls == []
    assert len(merged) == 1
    assert merged[0].torrent_id == "w1"
    winner = merged[0]
    winner.ensure_urls()
    assert len(calls) == 1
    assert calls[0].torrent_id == "w1"
