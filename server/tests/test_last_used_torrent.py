"""A „🕒 Legutóbb használt” forrás: lekérdezés, sorrend (100%-os letöltött mögött),
jelölés, több-trackeres deduplikáció, sorozat-évadcsomag, felhasználó-izoláció és
commit utáni stream-cache érvénytelenítés."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import libtorrent
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.common import database
from app.common.database import Base, isolated_db_session
from app.common.schemas.internal import SeriesInfo
from app.config import config
from app.modules.indexer_accounts.models import IndexerAccountModel
from app.modules.indexer_accounts.schemas import IndexerAccountRef
from app.modules.indexer_definitions.models import IndexerDefinitionModel
from app.modules.media_attributes.constants import MediaAttributeKey
from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES
from app.modules.playback_histories import background_tasks as history_bg
from app.modules.playback_histories.models import PlaybackHistoryModel
from app.modules.playback_histories.repository import PlaybackHistoryRepository
from app.modules.playback_histories.schemas.internal import (
    PlaybackHistoryClientInfo,
    PlaybackHistoryCreate,
)
from app.modules.playback_histories.service import PlaybackHistoriesService
from app.modules.preferences.constants import PreferenceKey
from app.modules.relay.service import RelayService
from app.modules.roles.models import RoleModel
from app.modules.settings.dependencies import create_settings_service
from app.modules.settings.schemas.internal import SystemSettingsUpdate
from app.modules.stremio.cache import stream_cache_state
from app.modules.stremio.schemas import (
    DOWNLOADED_BANNER,
    DOWNLOADED_MARKER,
    LAST_USED_BANNER,
    LAST_USED_MARKER,
    ImdbStreamId,
    StremioStream,
)
from app.modules.stremio.service import StremioService, invalidate_stream_cache
from app.modules.torrent_streams.dependencies import find_latest_played_torrent
from app.modules.torrent_streams.profile import PreferenceRank, StreamProfile
from app.modules.torrent_streams.schemas import TorrentStream
from app.modules.torrent_streams.service import TorrentStreamsService
from app.modules.users.models import UserModel
from app.scheduler import setup_scheduler
from tests.helpers import create_torrent_source, stream_profile, stub_profile_reader

HASH_A = "0123456789abcdef0123456789abcdef01234567"
HASH_B = "89abcdef0123456789abcdef0123456789abcdef"
HASH_C = "fedcba9876543210fedcba9876543210fedcba98"
HASH_D = "1111111111111111111111111111111111111111"
GIB = 1024**3
ATTRS = {attr.id: attr for attr in DEFAULT_ATTRIBUTES}


def _account(indexer_id: str = "ncore", name: str = "nCore") -> IndexerAccountRef:
    definition = IndexerDefinitionModel(
        id=indexer_id, name=name, url=f"https://{indexer_id}.invalid", details_path="/d"
    )
    account = IndexerAccountModel(indexer_id=indexer_id, username="x", password="x")
    account.indexer_definition = definition
    return IndexerAccountRef.from_model(account)


def _stream(
    torrent_id: str,
    info_hash: str,
    *,
    indexer_id: str = "ncore",
    indexer_name: str = "nCore",
    file_index: int = 0,
    seeders: int = 10,
    attributes: list[Any] | None = None,
) -> TorrentStream:
    return TorrentStream(
        indexer_account=_account(indexer_id, indexer_name),
        torrent_id=torrent_id,
        info_hash=info_hash,
        torrent_name=f"Film.{torrent_id}.1080p",
        file_name=f"Film.{torrent_id}.E0{file_index + 1}.mkv",
        file_size=GIB,
        file_index=file_index,
        play_url=f"https://app.invalid/play/{indexer_id}/{torrent_id}/{file_index}",
        seeders=seeders,
        attributes=list(attributes) if attributes else [ATTRS[MediaAttributeKey.R1080P]],
    )


def _relay(entries: dict[str, dict]) -> RelayService:
    relay = RelayService.__new__(RelayService)
    relay._torrents = {}
    for info_hash, state in entries.items():
        handle = MagicMock()
        handle.is_valid.return_value = state.get("valid", True)
        handle.status.return_value = SimpleNamespace(is_seeding=state.get("seeding", False))
        handle.file_progress.return_value = state.get("progress", [])
        torrent = MagicMock()
        torrent.torrent_handle = handle
        relay._torrents[libtorrent.sha1_hash(bytes.fromhex(info_hash))] = torrent
    return relay


def _service(relay: RelayService | None = None, **kwargs) -> TorrentStreamsService:
    effective_relay = relay if relay is not None else _relay({})
    torrents = SimpleNamespace(
        _relay_service=effective_relay,
        is_file_downloaded=effective_relay.is_file_downloaded,
    )
    return TorrentStreamsService(
        db=kwargs.get("db", MagicMock()),
        torrent_source_provider_service=kwargs.get("provider", MagicMock()),
        torrents_service=cast(Any, torrents),
        settings_service=kwargs.get("settings", MagicMock()),
        preferences_service=MagicMock(),
        last_used_lookup=kwargs.get("last_used_lookup"),
    )


@pytest.fixture
def history_engine(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'history.db'}",
        connect_args={"check_same_thread": False},
        hide_parameters=True,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, autoflush=False))
    with Session(engine) as db:
        db.add(RoleModel(id="user", name="Fixture user"))
        db.add_all(
            [
                IndexerDefinitionModel(
                    id="ncore",
                    name="nCore",
                    url="https://ncore.invalid",
                    details_path="/d/{torrent_id}",
                ),
                IndexerDefinitionModel(
                    id="huntorrent",
                    name="HunTorrent",
                    url="https://huntorrent.invalid",
                    details_path="/d/{torrent_id}",
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                UserModel(id="user-a", username="alice", api_key="key-a", role_id="user"),
                UserModel(id="user-b", username="bob", api_key="key-b", role_id="user"),
            ]
        )
        db.commit()
    invalidate_stream_cache()
    try:
        yield engine
    finally:
        invalidate_stream_cache()
        engine.dispose()


def _record(
    db: Session,
    *,
    playback_id: str,
    user_id: str,
    indexer_id: str,
    torrent_id: str,
    file_index: int = 0,
    created_at: datetime,
) -> PlaybackHistoryModel:
    row = PlaybackHistoryModel(
        playback_id=playback_id,
        user_id=user_id,
        indexer_id=indexer_id,
        torrent_id=torrent_id,
        file_index=file_index,
        torrent_name=f"Torrent-{torrent_id}",
        file_name=f"File-{torrent_id}-{file_index}.mkv",
        imdb_info=None,
        client=None,
        created_at=created_at,
    )
    db.add(row)
    db.flush()
    return row


def test_unfinished_last_used_moves_to_top_above_higher_seeders_and_preferences():
    # A kevesebb seederű, 720p-s legutóbb használt forrás előre kerül a 1080p-s, népszerűbb elé
    last_used = _stream("t1", HASH_A, seeders=2, attributes=[ATTRS[MediaAttributeKey.R720P]])
    preferred = _stream("t2", HASH_B, seeders=500, attributes=[ATTRS[MediaAttributeKey.R1080P]])
    profile = StreamProfile(
        user_id="user-a",
        api_key="key-a",
        app_url="https://app.invalid",
        torrent_seed=None,
        enable_smart_filter=False,
        smart_filter_limit=10,
        smart_filter_grouping_preference_id=None,
        enable_stream_deduplication=True,
        enable_downloaded_marker=True,
        enable_fallback_subtitles=False,
        excluded_attribute_ids=frozenset(),
        preference_ranks=(
            PreferenceRank(
                preference_id=PreferenceKey.RESOLUTION,
                ranks={MediaAttributeKey.R1080P: 0, MediaAttributeKey.R720P: 1},
                fallback=2,
            ),
        ),
        preference_multiple={},
        preference_strict_exclusion={},
    )

    result = _service()._sort_torrent_streams(
        [preferred, last_used],
        profile,
        last_used_torrent=("ncore", "t1"),
    )

    assert [s.torrent_id for s in result] == ["t1", "t2"]
    assert result[0].is_last_used is True
    assert result[1].is_last_used is False


def test_completed_downloaded_torrent_always_outranks_unfinished_last_used():
    # 100%-ban kész torrent > félkész legutóbb használt > többi népszerű forrás
    relay = _relay(
        {
            HASH_A: {"progress": [GIB]},  # 100% kész
            HASH_B: {"progress": [GIB // 2]},  # 50% félkész (legutóbb használt)
        }
    )
    downloaded = _stream("t-done", HASH_A, seeders=1)
    partial_last_used = _stream("t-last", HASH_B, seeders=5)
    popular = _stream("t-pop", HASH_C, seeders=500)

    result = _service(relay)._sort_torrent_streams(
        [popular, partial_last_used, downloaded],
        stream_profile(enable_downloaded_marker=True),
        last_used_torrent=("ncore", "t-last"),
    )

    assert [s.torrent_id for s in result] == ["t-done", "t-last", "t-pop"]
    assert result[0].is_persisted_torrent is True
    assert result[0].is_last_used is False
    assert result[1].is_persisted_torrent is False
    assert result[1].is_last_used is True


def test_last_used_completed_torrent_outranks_other_completed_and_keeps_downloaded_marker():
    relay = _relay(
        {
            HASH_A: {"seeding": True},
            HASH_B: {"seeding": True},
        }
    )
    other_done = _stream("t-done-1", HASH_A, seeders=500)
    last_used_done = _stream("t-done-2", HASH_B, seeders=1)

    result = _service(relay)._sort_torrent_streams(
        [other_done, last_used_done],
        stream_profile(enable_downloaded_marker=True),
        last_used_torrent=("ncore", "t-done-2"),
    )

    assert [s.torrent_id for s in result] == ["t-done-2", "t-done-1"]

    rendered = StremioStream.from_imdb_torrent_stream(
        result[0], show_downloaded_marker=True
    )
    assert DOWNLOADED_MARKER in rendered.name
    assert DOWNLOADED_BANNER in rendered.description
    assert LAST_USED_MARKER not in rendered.name
    assert LAST_USED_BANNER not in rendered.description


def test_unfinished_last_used_renderer_marks_stream_without_changing_behavior_hints():
    stream = _stream("t-last", HASH_A, seeders=10)
    baseline = StremioStream.from_imdb_torrent_stream(
        stream, is_series=True, show_downloaded_marker=True
    )

    stream.is_last_used = True
    marked = StremioStream.from_imdb_torrent_stream(
        stream, is_series=True, show_downloaded_marker=True
    )

    assert marked.name.startswith(f"{LAST_USED_MARKER} | ")
    assert marked.description.startswith(f"{LAST_USED_BANNER}\n")
    assert DOWNLOADED_MARKER not in marked.name
    assert marked.behavior_hints == baseline.behavior_hints


def test_disabled_downloaded_marker_still_promotes_and_marks_last_used():
    relay = _relay({HASH_A: {"seeding": True}})
    downloaded_last_used = _stream("t-last", HASH_A, seeders=1)
    popular = _stream("t-pop", HASH_B, seeders=500)

    result = _service(relay)._sort_torrent_streams(
        [popular, downloaded_last_used],
        stream_profile(enable_downloaded_marker=False),
        last_used_torrent=("ncore", "t-last"),
    )

    assert [s.torrent_id for s in result] == ["t-last", "t-pop"]
    rendered = StremioStream.from_imdb_torrent_stream(
        result[0], show_downloaded_marker=False
    )
    assert LAST_USED_MARKER in rendered.name
    assert DOWNLOADED_MARKER not in rendered.name


def test_deduplication_preserves_last_used_flag_and_played_source():
    # Két tracker azonos info_hash-sel: az nCore volt legutóbb használva, a HunTorrent népszerűbb
    ncore_played = _stream(
        "100", HASH_A, indexer_id="ncore", indexer_name="nCore", seeders=5
    )
    hun_unplayed = _stream(
        "200", HASH_A, indexer_id="huntorrent", indexer_name="HunTorrent", seeders=200
    )
    other = _stream("300", HASH_B, seeders=100)

    svc = _service()
    sorted_streams = svc._sort_torrent_streams(
        [hun_unplayed, other, ncore_played],
        stream_profile(),
        last_used_torrent=("ncore", "100"),
    )
    deduped = svc._deduplicate_torrent_streams(sorted_streams)

    assert [s.info_hash for s in deduped] == [HASH_A, HASH_B]
    assert deduped[0].is_last_used is True
    assert deduped[0].torrent_id == "100"
    assert deduped[0].indexer_account.indexer_id == "ncore"
    assert deduped[0].combined_seeders == 205
    assert deduped[0].extra_indexer_names == ["nCore", "HunTorrent"]

    # Akkor is átveszi a lejátszott forrást, ha a nem-lejátszott példány állna elöl
    hun_first = _stream(
        "200", HASH_A, indexer_id="huntorrent", indexer_name="HunTorrent", seeders=200
    )
    ncore_second = _stream(
        "100", HASH_A, indexer_id="ncore", indexer_name="nCore", seeders=5
    )
    ncore_second.is_last_used = True
    propagated = svc._deduplicate_torrent_streams([hun_first, ncore_second])
    assert len(propagated) == 1
    assert propagated[0].is_last_used is True
    assert propagated[0].torrent_id == "100"
    assert propagated[0].play_url == ncore_second.play_url


def test_repository_picks_latest_played_for_user_isolates_users_and_chunks_over_200(
    history_engine,
):
    now = datetime(2026, 12, 14, 12, 0, 0)
    with Session(history_engine) as db:
        # user-a előbb t-old-ot, majd t-new-t indította; user-b még később t-other-t
        _record(
            db,
            playback_id="pb-1",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="t-old",
            created_at=now - timedelta(hours=2),
        )
        _record(
            db,
            playback_id="pb-2",
            user_id="user-a",
            indexer_id="huntorrent",
            torrent_id="t-new",
            created_at=now - timedelta(hours=1),
        )
        _record(
            db,
            playback_id="pb-3",
            user_id="user-b",
            indexer_id="ncore",
            torrent_id="t-other",
            created_at=now,
        )
        db.commit()

        repo = PlaybackHistoryRepository(db)
        assert repo.find_latest_torrent_for_user(
            "user-a",
            [("ncore", "t-old"), ("huntorrent", "t-new"), ("ncore", "t-other")],
        ) == ("huntorrent", "t-new")
        # user-b előzménye nem szivárog át user-a-hoz
        assert repo.find_latest_torrent_for_user("user-a", [("ncore", "t-other")]) is None
        assert repo.find_latest_torrent_for_user("user-b", [("ncore", "t-other")]) == (
            "ncore",
            "t-other",
        )

        # > 400 jelölt egy indexeren: a 2. chunkban lévő találatot is megtalálja
        many_candidates = [("ncore", f"filler-{i}") for i in range(430)]
        many_candidates.append(("ncore", "t-old"))
        assert repo.find_latest_torrent_for_user("user-a", many_candidates) == (
            "ncore",
            "t-old",
        )
        many_candidates.append(("huntorrent", "t-new"))
        assert repo.find_latest_torrent_for_user("user-a", many_candidates) == (
            "huntorrent",
            "t-new",
        )


def test_last_used_query_uses_composite_indexer_torrent_index(history_engine):
    executed: list[tuple[str, Any]] = []

    def capture(_conn, _cursor, statement, parameters, _context, _executemany):
        if "FROM playback_histories" in statement:
            executed.append((statement, parameters))

    event.listen(history_engine, "before_cursor_execute", capture)
    try:
        with Session(history_engine) as db:
            PlaybackHistoryRepository(db).find_latest_torrent_for_user(
                "user-a", [("ncore", "1"), ("ncore", "2")]
            )
    finally:
        event.remove(history_engine, "before_cursor_execute", capture)

    assert len(executed) == 1
    statement, parameters = executed[0]
    with history_engine.connect() as conn:
        plan_rows = [
            str(row[-1])
            for row in conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)
        ]
    assert any(
        "ix_playback_history_indexer_torrent" in line
        and "indexer_id=?" in line
        and "torrent_id=?" in line
        for line in plan_rows
    ), plan_rows


@pytest.mark.anyio
async def test_series_season_pack_carries_last_used_from_episode_1_to_episode_2_and_survives_smart_filter(
    history_engine,
):
    now = datetime(2026, 12, 14, 12, 0, 0)
    with Session(history_engine) as db:
        # A felhasználó a pack-1 évadcsomagból az 1. részt (file_index=0) indította el
        _record(
            db,
            playback_id="pb-s01e01",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="pack-1",
            file_index=0,
            created_at=now,
        )
        db.commit()

    pack_files = [
        "Sorozat.S01E01.1080p.WEB-DL.mkv",
        "Sorozat.S01E02.1080p.WEB-DL.mkv",
    ]
    pack_source = create_torrent_source(
        "ncore",
        "nCore",
        "pack-1",
        "Sorozat.S01.1080p.WEB-DL-PACK",
        files=pack_files,
        seeders=5,
    )
    popular_e02 = create_torrent_source(
        "ncore",
        "nCore",
        "single-e02",
        "Sorozat.S01E02.1080p.WEB-DL-POP",
        files=["Sorozat.S01E02.1080p.WEB-DL.mkv"],
        seeders=300,
    )

    provider = SimpleNamespace(
        find_by_imdb_id=AsyncMock(return_value=([popular_e02, pack_source], [])),
    )
    svc = _service(provider=provider, last_used_lookup=find_latest_played_torrent)

    # 2. epizód lekérése Smart Filter limit=1 mellett is megtartja a korábban elindított évadcsomagot
    profile = stream_profile(
        UserModel(
            id="user-a",
            username="alice",
            api_key="key-a",
            enable_smart_filter=True,
            smart_filter_limit=1,
            enable_downloaded_marker=True,
        )
    )
    streams, errors = await svc.find_by_imdb(
        profile=profile,
        imdb_id="tt1234567",
        series=SeriesInfo(season=1, episode=2),
    )

    assert errors == []
    assert len(streams) == 1
    assert streams[0].torrent_id == "pack-1"
    assert streams[0].file_index == 1
    assert streams[0].is_persisted_torrent is False
    assert streams[0].is_last_used is True


@pytest.mark.anyio
async def test_lookup_failure_degrades_gracefully_without_breaking_stream_list():
    source_a = create_torrent_source(
        "ncore",
        "nCore",
        "t1",
        "Film.2026.1080p.WEB-DL",
        files=["Film.2026.1080p.WEB-DL.mkv"],
        seeders=10,
    )
    provider = SimpleNamespace(
        find_by_imdb_id=AsyncMock(return_value=([source_a], [])),
    )

    def broken_lookup(user_id, candidates):
        raise RuntimeError("transient sqlite busy")

    svc = _service(provider=provider, last_used_lookup=broken_lookup)
    streams, errors = await svc.find_by_imdb(
        profile=stream_profile(UserModel(id="user-a", username="alice", api_key="key-a")),
        imdb_id="tt9999999",
    )

    assert errors == []
    assert len(streams) == 1
    assert streams[0].is_last_used is False


def test_playback_history_write_invalidates_only_owner_stream_cache_after_commit(
    history_engine,
):
    rev_a_before = stream_cache_state.revision("user-a")
    rev_b_before = stream_cache_state.revision("user-b")
    stream_cache_state.put_if_revision(
        "user-a",
        "k-a",
        rev_a_before,
        [StremioStream(name="cached-a", description="")],
    )
    stream_cache_state.put_if_revision(
        "user-b",
        "k-b",
        rev_b_before,
        [StremioStream(name="cached-b", description="")],
    )

    payload = PlaybackHistoryCreate(
        playback_id="pb-cache-1",
        user_id="user-a",
        indexer_id="ncore",
        torrent_id="t1",
        file_index=0,
        torrent_name="Film",
        file_name="Film.mkv",
        imdb_info=None,
        client=PlaybackHistoryClientInfo(user_agent="Stremio", ip="192.0.2.1"),
    )

    # Új bejegyzés: commit után csak user-a cache-e ürül
    with isolated_db_session() as db:
        PlaybackHistoryRepository(db).get_or_create(payload)
        # Commit előtt még nem érvénytelenedik (CR12 invariáns)
        assert stream_cache_state.get("k-a") is not None

    assert stream_cache_state.get("k-a") is None
    assert stream_cache_state.get("k-b") is not None

    # Ismételt get_or_create ugyanazzal a playback_id-val (Range/HEAD): NEM invalidálja újra a cache-t
    rev_a_after_insert = stream_cache_state.revision("user-a")
    stream_cache_state.put_if_revision(
        "user-a",
        "k-a-2",
        rev_a_after_insert,
        [StremioStream(name="cached-a-2", description="")],
    )
    with isolated_db_session() as db:
        PlaybackHistoryRepository(db).get_or_create(payload)

    assert stream_cache_state.revision("user-a") == rev_a_after_insert
    assert stream_cache_state.get("k-a-2") is not None

    # Törlés: ismét csak user-a cache-e ürül
    with isolated_db_session() as db:
        repo = PlaybackHistoryRepository(db)
        row = repo.find_by_id("pb-cache-1")
        assert row is not None
        repo.delete(row)

    assert stream_cache_state.get("k-a-2") is None
    assert stream_cache_state.get("k-b") is not None


@pytest.mark.anyio
async def test_stremio_get_streams_refreshes_immediately_after_playback_history_commit(
    history_engine,
    monkeypatch,
):
    popular = create_torrent_source(
        "ncore",
        "nCore",
        "t-pop",
        "Film.2026.1080p.WEB-DL-POP",
        files=["Film.2026.1080p.WEB-DL.mkv"],
        seeders=300,
    )
    chosen = create_torrent_source(
        "ncore",
        "nCore",
        "t-chosen",
        "Film.2026.1080p.WEB-DL-CHOSEN",
        files=["Film.2026.1080p.WEB-DL.mkv"],
        seeders=5,
    )
    provider = SimpleNamespace(
        find_by_imdb_id=AsyncMock(return_value=([popular, chosen], [])),
    )
    tvdb = SimpleNamespace(
        get_episode_mappings=AsyncMock(return_value=([], [])),
        get_alternate_imdb_ids=AsyncMock(return_value=None),
        get_title_by_imdb=AsyncMock(return_value=None),
    )
    torrent_streams_service = _service(
        provider=provider,
        last_used_lookup=find_latest_played_torrent,
    )
    monkeypatch.setattr(
        torrent_streams_service,
        "read_stream_profile",
        stub_profile_reader("https://app.invalid"),
    )
    stremio = StremioService(
        torrent_streams_service=torrent_streams_service,
        settings_service=cast(Any, SimpleNamespace(get_app_url=lambda: "https://app.invalid")),
        tvdb_resolver_service=cast(Any, tvdb),
    )
    user = UserModel(id="user-a", username="alice", api_key="key-a", enable_downloaded_marker=True)
    stream_id = ImdbStreamId(imdb_id="tt7654321")

    # 1. Előzmény előtt: a több seederes áll elöl, egyik sem jelölt
    first = await stremio.get_streams(user, stream_id)
    assert [s.behavior_hints.binge_group for s in first if s.behavior_hints] == [
        "ncore-t-pop",
        "ncore-t-chosen",
    ]
    assert LAST_USED_MARKER not in first[0].name

    # 2. A felhasználó elindítja a kevesebb seederű torrentet -> commit érvényteleníti a cache-t
    with isolated_db_session() as db:
        PlaybackHistoryRepository(db).get_or_create(
            PlaybackHistoryCreate(
                playback_id="pb-e2e-1",
                user_id="user-a",
                indexer_id="ncore",
                torrent_id="t-chosen",
                file_index=0,
                torrent_name="Film.2026.1080p.WEB-DL-CHOSEN",
                file_name="Film.2026.1080p.WEB-DL.mkv",
                imdb_info=None,
                client=None,
            )
        )

    # 3. Azonnali újralekérésnél már a választott forrás az első, „Legutóbb használt” jelöléssel
    second = await stremio.get_streams(user, stream_id)
    assert [s.behavior_hints.binge_group for s in second if s.behavior_hints] == [
        "ncore-t-chosen",
        "ncore-t-pop",
    ]
    assert LAST_USED_MARKER in second[0].name
    assert LAST_USED_BANNER in second[0].description
    assert LAST_USED_MARKER not in second[1].name


def test_retention_cleanup_deletes_rows_older_than_180_days_protects_active_and_invalidates_cache(
    history_engine,
):
    now = datetime(2026, 12, 14, 3, 30, 0)
    with isolated_db_session() as db:
        _record(
            db,
            playback_id="pb-old",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="t-old",
            created_at=now - timedelta(days=181),
        )
        _record(
            db,
            playback_id="pb-old-active",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="t-active",
            created_at=now - timedelta(days=200),
        )
        _record(
            db,
            playback_id="pb-recent",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="t-recent",
            created_at=now - timedelta(days=179),
        )

    rev_before = stream_cache_state.revision("user-a")
    stream_cache_state.put_if_revision(
        "user-a",
        "k-retention",
        rev_before,
        [StremioStream(name="cached", description="")],
    )

    with isolated_db_session() as db:
        deleted = PlaybackHistoriesService(PlaybackHistoryRepository(db)).cleanup_expired(
            retention_days=180,
            active_playback_ids={"pb-old-active"},
            now=now,
        )

    assert deleted == 1
    assert stream_cache_state.get("k-retention") is None

    with Session(history_engine) as db:
        remaining = {
            row.playback_id for row in db.query(PlaybackHistoryModel).all()
        }
    assert remaining == {"pb-old-active", "pb-recent"}

    # Második futás (0 törölt sor): nem üríti feleslegesen a cache-t
    rev_second = stream_cache_state.revision("user-a")
    stream_cache_state.put_if_revision(
        "user-a",
        "k-retention-2",
        rev_second,
        [StremioStream(name="cached-2", description="")],
    )
    with isolated_db_session() as db:
        deleted_again = PlaybackHistoriesService(
            PlaybackHistoryRepository(db)
        ).cleanup_expired(
            retention_days=180,
            active_playback_ids={"pb-old-active"},
            now=now,
        )

    assert deleted_again == 0
    assert stream_cache_state.get("k-retention-2") is not None


def test_retention_cleanup_background_task_respects_longer_keep_seed_and_disable_flag(
    history_engine,
    monkeypatch,
):
    now = datetime.now()
    with isolated_db_session() as db:
        create_settings_service(db).save_system(
            SystemSettingsUpdate(keep_seed_seconds=60 * 86_400)
        )
        # Egy indexer 250 napos seedidővel: a 200 napos előzmény nem törölhető, a 260 napos igen
        db.add(
            IndexerAccountModel(
                indexer_id="ncore",
                username="u",
                password="p",
                keep_seed_seconds=250 * 86_400,
            )
        )
        _record(
            db,
            playback_id="pb-200d",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="t-200",
            created_at=now - timedelta(days=200),
        )
        _record(
            db,
            playback_id="pb-260d",
            user_id="user-a",
            indexer_id="ncore",
            torrent_id="t-260",
            created_at=now - timedelta(days=260),
        )

    monkeypatch.setattr(history_bg, "_active_playback_ids", lambda: set())
    monkeypatch.setattr(config, "playback_history_retention_days", 0)
    assert history_bg.run_playback_histories_retention_cleanup() == 0

    monkeypatch.setattr(config, "playback_history_retention_days", 180)
    deleted = history_bg.run_playback_histories_retention_cleanup()
    assert deleted == 1

    with Session(history_engine) as db:
        remaining = {
            row.playback_id for row in db.query(PlaybackHistoryModel).all()
        }
    assert remaining == {"pb-200d"}


def test_scheduler_registers_playback_histories_retention_job():
    scheduler = setup_scheduler()
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert "playback_histories_cleanup" in job_ids


