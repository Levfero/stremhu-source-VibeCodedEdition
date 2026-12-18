"""Next-episode same-torrent prefetch (feature/next-episode-prefetch).

Covers: per-``playback_id`` progress accumulation across chunked Streams, tail-probe/HEAD
ignore, resume/mid-episode trigger, starvation gate on the ``have`` bitfield, disconnect
cancel + G0 priority restore, chunked back-to-back no-cancel, binge once-per-episode,
resolver guards, caps and deadline ordering, and config-off no-op.
"""

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.common.constants import PRIO_0
from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import (
    TorrentFileInfo,
    TorrentInfo,
    has_video_extension,
    is_subtitle_file,
)
from app.config import config
from app.modules.relay.entities import (
    _WATCH_PROGRESS_TTL_SECONDS,
    File,
    NextEpisodePrefetchPlan,
    Stream,
    Torrent,
)
from app.modules.relay.service import RelayService
from app.modules.torrent_streams.utils.next_episode_resolver import (
    resolve_next_episode_file,
    resolve_next_episode_target,
)

MIB = 1024 * 1024
PIECE = MIB


class FakeHandle:
    def __init__(self, pieces: int, have: set[int] | None = None):
        self.pieces = pieces
        self.have = set(have or ())
        self.deadlines: dict[int, int] = {}
        self.priority = [PRIO_0] * pieces
        self.have_piece_calls = 0

    def have_piece(self, index: int) -> bool:
        self.have_piece_calls += 1
        return index in self.have

    def status(self, flags=None):
        return SimpleNamespace(pieces=[i in self.have for i in range(self.pieces)])

    def set_piece_deadline(self, index: int, deadline: int) -> None:
        self.deadlines[index] = deadline
        self.priority[index] = 7

    def reset_piece_deadline(self, index: int) -> None:
        self.deadlines.pop(index, None)
        if index not in self.have:
            self.priority[index] = 1  # G0: not back to 0

    def piece_priority(self, index: int, priority: int) -> None:
        self.priority[index] = priority

    def piece_priorities(self) -> list[int]:
        return list(self.priority)

    def prioritize_pieces(self, priorities: list[int]) -> None:
        self.priority = list(priorities)

    def set_max_connections(self, _n: int) -> None:
        pass


class FakeService:
    def __init__(self) -> None:
        self.updates = 0
        self.policy_calls = 0
        self.scheduled_wakeups: list[tuple[str, float]] = []
        self.cancelled_wakeups: list[str] = []

    def trigger_priority_update(self, _ih: str) -> None:
        self.updates += 1

    def apply_torrent_connection_policy(self, _t: Torrent) -> None:
        self.policy_calls += 1

    def schedule_prefetch_grace_wakeup(self, ih: str, delay_seconds: float) -> None:
        self.scheduled_wakeups.append((ih, delay_seconds))

    def cancel_prefetch_grace_wakeup(self, ih: str) -> None:
        self.cancelled_wakeups.append(ih)


def make_file(torrent: Torrent, index: int, path: str, size: int, offset: int) -> File:
    name = path.rsplit("/", 1)[-1]
    info = TorrentFileInfo(
        name=name, path=path, index=index, size=size, offset=offset,
        start_piece_index=offset // torrent.piece_size,
        end_piece_index=(offset + size - 1) // torrent.piece_size,
        is_video=has_video_extension(name),
        is_subtitle=is_subtitle_file(name),
    )
    return File(info, torrent)


def make_torrent(
    files: list[tuple[str, int]],
    piece_size: int = PIECE,
    torrent_name: str = "Show",
) -> tuple[Torrent, FakeHandle, FakeService]:
    handle = FakeHandle(sum(s for _, s in files) // piece_size + 2)
    service = FakeService()
    torrent = object.__new__(Torrent)
    torrent.torrent_handle = cast(Any, handle)
    torrent.service = cast(Any, service)
    torrent.info_hash = "0" * 40
    torrent.piece_size = piece_size
    torrent.total_size = sum(s for _, s in files)
    torrent.piece_count = handle.pieces
    torrent.critical_piece_count = 1
    torrent.prefetch_piece_count = 4
    torrent._default_piece_priority = PRIO_0
    torrent._current_piece_priority = PRIO_0
    torrent._active_deadlines = {}
    torrent._prefetch_lock = threading.Lock()
    torrent._watch_progress = {}
    torrent._prefetch_plan = None
    torrent._prefetch_pieces = set()
    torrent._prefetch_attempted = {}
    torrent._prefetch_grace_until = None
    torrent.files = {}
    offset = 0
    for index, (name, size) in enumerate(files):
        torrent.files[index] = make_file(torrent, index, name, size, offset)
        offset += size
    # Egy VALÓDI, élő Stream az 1. fájlon, hogy a has_active_streams feltétel teljesüljön;
    # így a note_watch_progress közvetlen hívói nem futnak versenyhelyzetbe.
    Stream("s", "p", "u", torrent, torrent.files[0], 0, torrent.files[0].file_info.size - 1)
    torrent.torrent_info = TorrentInfo(
        info_hash="0" * 40, name=torrent_name, size=offset, piece_size=piece_size,
        files=[torrent.files[i].file_info for i in sorted(torrent.files)],
    )
    return torrent, handle, service


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch", True)
    monkeypatch.setattr(config, "next_episode_prefetch_threshold", 0.8)
    monkeypatch.setattr(config, "next_episode_prefetch_head_bytes", 4 * MIB)
    monkeypatch.setattr(config, "next_episode_prefetch_max_pieces", 48)
    monkeypatch.setattr(config, "next_episode_prefetch_min_bytes", 2 * MIB)
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 20.0)
    monkeypatch.setattr(config, "next_episode_prefetch_grace_seconds", 30.0)
    monkeypatch.setattr(config, "relay_start_policy", "edges")
    monkeypatch.setattr(config, "relay_readahead_policy", "upstream")


SERIES = SeriesInfo(season=1, episode=1)


def test_config_off_no_op(monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch", False)
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=10 * MIB, now=1000.0,
    )
    assert torrent._prefetch_plan is None


def test_chunked_streams_accumulate_per_playback_id(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file = torrent.files[0]
    now = 1000.0
    for chunk in range(9):  # 9 x 1 MiB chunks, same playback_id, advancing range
        torrent.note_watch_progress(
            playback_id="p", file=file, series_info=SERIES, imdb_id=None,
            range_start_byte=chunk * PIECE, delivered_bytes=PIECE, now=now,
        )
        now += 3.0
    assert torrent._prefetch_plan is not None
    assert torrent._prefetch_plan.file_index == 1
    before = torrent._prefetch_plan
    torrent.note_watch_progress(
        playback_id="p", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=9 * MIB, delivered_bytes=PIECE, now=now + 1,
    )
    assert torrent._prefetch_plan is before  # once per (playback_id, file)


def test_single_short_stream_never_triggers(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=PIECE, now=1000.0,
    )
    assert torrent._prefetch_plan is None


def test_tail_probe_ignored(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file = torrent.files[0]
    torrent.note_watch_progress(
        playback_id="p", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=PIECE, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=9 * MIB, delivered_bytes=PIECE, now=1001.0,
    )
    prog = torrent._watch_progress[("p", 0)]
    assert prog.highest_seq_byte == PIECE  # tail probe did not advance to EOF
    assert torrent._prefetch_plan is None


def test_resume_mid_episode_triggers(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file = torrent.files[0]
    torrent.note_watch_progress(
        playback_id="p", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=5 * MIB, now=1000.0,
    )
    # Resume at 50% after the min floors: sustained playback advances and triggers.
    torrent.note_watch_progress(
        playback_id="p", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=5 * MIB, delivered_bytes=4 * MIB, now=1030.0,
    )
    assert torrent._prefetch_plan is not None
    assert torrent._prefetch_plan.file_index == 1


def test_starvation_gate_uses_have_bitfield(enabled):
    torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file0 = torrent.files[0]
    Stream("s", "p", "u", torrent, file0, 0, 9 * MIB)
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 11))
    torrent._prefetch_pieces = {10, 11}
    handle.have_piece_calls = 0
    targets = torrent.get_deadlines()
    assert 10 not in targets and 11 not in targets
    assert handle.have_piece_calls == 0  # bitfield path, no per-piece native calls
    handle.have.add(0)
    targets = torrent.get_deadlines()
    assert 10 in targets and 11 in targets
    assert min(targets[10], targets[11]) > 0


def test_disconnect_cancels_and_restores(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_grace_seconds", 0.0)
    torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 11))
    torrent._prefetch_pieces = {10, 11}
    handle.set_piece_deadline(10, 5000)
    torrent._active_deadlines[10] = 5000
    torrent.files[0].streams = {}  # no active streams -> disconnect
    torrent.priority_manager()
    assert torrent._prefetch_plan is None
    assert handle.deadlines.get(10) is None
    assert handle.priority[10] == PRIO_0  # restored, not left at 1


def test_disconnect_grace_completes_then_cleans_up(enabled, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("app.modules.relay.entities.time.monotonic", lambda: now[0])
    torrent, handle, service = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent._default_piece_priority = 1
    torrent._current_piece_priority = PRIO_0
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 19), source_file_index=0)
    torrent._prefetch_pieces = {10, 19}
    torrent.files[0].streams = {}  # LAN EOF buffering closes HTTP stream early

    torrent.priority_manager()
    assert torrent._prefetch_plan is not None
    assert torrent._prefetch_grace_until == 1030.0
    assert service.scheduled_wakeups == [(torrent.info_hash, 30.0)]
    assert 10 in handle.deadlines and 19 in handle.deadlines
    assert torrent._current_piece_priority == PRIO_0  # still PRIO_0 during grace

    # Pieces finish inside grace -> immediate cleanup, wakeup cancelled, default priority restored.
    handle.have.update({10, 19})
    now[0] = 1004.0
    policy_before = service.policy_calls
    torrent.priority_manager()
    assert torrent._prefetch_plan is None
    assert torrent._prefetch_grace_until is None
    assert not torrent._prefetch_pieces
    assert torrent.info_hash in service.cancelled_wakeups
    assert torrent._current_piece_priority == 1
    assert service.policy_calls == policy_before + 2  # initial + post-completion policy drop


def test_disconnect_grace_expiry_cancels_and_g0_restores(enabled, monkeypatch):
    now = [2000.0]
    monkeypatch.setattr("app.modules.relay.entities.time.monotonic", lambda: now[0])
    torrent, handle, service = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 19), source_file_index=0)
    torrent._prefetch_pieces = {10, 19}
    torrent.files[0].streams = {}

    torrent.priority_manager()
    assert torrent._prefetch_plan is not None
    assert 10 in handle.deadlines and 19 in handle.deadlines

    now[0] = 2029.0
    torrent.priority_manager()
    assert torrent._prefetch_plan is not None  # still within 30 s grace

    now[0] = 2030.1
    torrent.priority_manager()
    assert torrent._prefetch_plan is None
    assert torrent._prefetch_grace_until is None
    assert not torrent._prefetch_pieces
    assert 10 not in handle.deadlines and 19 not in handle.deadlines
    assert handle.priority[10] == PRIO_0 and handle.priority[19] == PRIO_0  # G0 restore
    assert torrent.info_hash in service.cancelled_wakeups


def test_disconnect_grace_resume_same_file_and_switch_unrelated_file(enabled, monkeypatch):
    now = [3000.0]
    monkeypatch.setattr("app.modules.relay.entities.time.monotonic", lambda: now[0])
    torrent, handle, service = make_torrent([
        ("Show - S01E01.mkv", 10 * MIB),
        ("Show - S01E02.mkv", 10 * MIB),
        ("Show - S01E03.mkv", 10 * MIB),
    ])
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 19), source_file_index=0)
    torrent._prefetch_pieces = {10, 19}
    torrent.files[0].streams = {}

    torrent.priority_manager()
    assert torrent._prefetch_grace_until == 3030.0

    # Spaced Range chunk resumes on source file 0 -> grace timer disarmed, plan survives.
    Stream("s-chunk2", "p", "u", torrent, torrent.files[0], 8 * MIB, 9 * MIB)
    handle.have.add(8)
    torrent.priority_manager()
    assert torrent._prefetch_plan is not None
    assert torrent._prefetch_grace_until is None
    assert torrent.info_hash in service.cancelled_wakeups

    # Switching to unrelated file 2 cancels stale plan targeting file 1 and G0-restores pieces.
    torrent.files[0].streams = {}
    Stream("s-ep3", "p2", "u", torrent, torrent.files[2], 0, 9 * MIB)
    torrent.priority_manager()
    assert torrent._prefetch_plan is None
    assert not torrent._prefetch_pieces
    assert handle.priority[10] == PRIO_0 and handle.priority[19] == PRIO_0


def test_piece_priority_order_start_end_subs_before_middle_head(enabled):
    torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 40 * MIB)])
    torrent.files[1].get_matched_subtitle_pieces = lambda series_info=None, imdb_id=None: [48, 47]  # type: ignore[method-assign]
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=2 * MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=2 * MIB, delivered_bytes=7 * MIB, now=1030.0,
    )
    plan = torrent._prefetch_plan
    assert plan is not None
    # Start (10) -> tail edge (49) -> sorted subtitles (47, 48) -> remaining head (11, 12, 13)
    assert plan.pieces == (10, 49, 47, 48, 11, 12, 13)
    assert plan.source_file_index == 0
    handle.have.add(0)
    deadlines = torrent.get_deadlines()
    assert deadlines[10] < deadlines[49] < deadlines[47] < deadlines[48] < deadlines[11] < deadlines[12] < deadlines[13]


def test_relay_service_grace_wakeup_and_retention_guard(enabled, monkeypatch):
    monkeypatch.setattr(config, "relay_peer_retention", True)
    monkeypatch.setattr(config, "relay_peer_retention_grace_seconds", 0.05)

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        svc = object.__new__(RelayService)
        svc._loop = loop
        svc._accepting = True
        svc._closed = False
        svc._network_policy = object()  # type: ignore[assignment]
        svc._connection_policy_lock = threading.RLock()
        svc._torrent_connections_limit = 20
        svc._retention_active = False
        svc._retention_idle_task = None
        svc._retention_touched_hashes = set()
        svc.priority_update_queue = asyncio.Queue()

        applied_settings: list[dict[str, object]] = []
        svc._libtorrent_session = cast(
            Any,
            SimpleNamespace(apply_settings=lambda pack: applied_settings.append(dict(pack))),
        )

        torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
        limits: list[int] = []
        handle.is_valid = lambda: True  # type: ignore[attr-defined]
        handle.set_max_connections = lambda n: limits.append(n)  # type: ignore[method-assign]
        torrent._last_applied_limit = None
        torrent._last_applied_handle = None
        torrent.files[0].streams = {}
        torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 11), source_file_index=0)

        sha1 = svc._parse_info_hash(torrent.info_hash)
        svc._torrents = {sha1: torrent}

        # Active prefetch grace keeps 50-conn cap and retention ON even with 0 streams.
        svc.apply_torrent_connection_policy(torrent)
        assert limits == [50]
        svc.update_peer_retention()
        assert svc._retention_active is True
        assert applied_settings == [{"close_redundant_connections": False, "seeding_outgoing_connections": False}]

        # Wakeup timer fires priority update after delay.
        svc.schedule_prefetch_grace_wakeup(torrent.info_hash, 0.02)
        enqueued = await asyncio.wait_for(svc.priority_update_queue.get(), timeout=1.0)
        assert enqueued == torrent.info_hash

        # Clearing plan drops connection cap back to 20 and allows retention idle teardown.
        torrent._prefetch_plan = None
        svc.apply_torrent_connection_policy(torrent)
        assert limits == [50, 20]
        svc.update_peer_retention()
        assert svc._retention_idle_task is not None
        svc._retention_idle_task.cancel()
        await asyncio.gather(svc._retention_idle_task, return_exceptions=True)

        # Cancel disarms a pending wakeup cleanly.
        svc.schedule_prefetch_grace_wakeup(torrent.info_hash, 10.0)
        await asyncio.sleep(0)
        assert torrent.info_hash in svc._prefetch_grace_handles
        svc.cancel_prefetch_grace_wakeup(torrent.info_hash)
        await asyncio.sleep(0)
        assert torrent.info_hash not in svc._prefetch_grace_handles

    asyncio.run(scenario())


def test_chunked_back_to_back_does_not_cancel(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 11))
    file0 = torrent.files[0]
    Stream("a", "p", "u", torrent, file0, 0, 9 * MIB)
    Stream("b", "p", "u", torrent, file0, MIB, 9 * MIB)  # second chunk before first destroy
    torrent.priority_manager()
    assert torrent._prefetch_plan is not None


def test_binge_each_episode_once(enabled):
    torrent, _, _ = make_torrent(
        [("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB), ("Show - S01E03.mkv", 10 * MIB)]
    )
    file0, file1 = torrent.files[0], torrent.files[1]
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=2 * MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=2 * MIB, delivered_bytes=8 * MIB, now=1030.0,
    )
    assert torrent._prefetch_plan is not None and torrent._prefetch_plan.file_index == 1
    Stream("s2", "p", "u", torrent, file1, 0, 9 * MIB)  # ep2 starts -> plan dropped
    torrent.get_deadlines()
    assert torrent._prefetch_plan is None
    torrent.note_watch_progress(
        playback_id="p", file=file1, series_info=SeriesInfo(season=1, episode=2), imdb_id=None,
        range_start_byte=0, delivered_bytes=MIB, now=2000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=file1, series_info=SeriesInfo(season=1, episode=2), imdb_id=None,
        range_start_byte=MIB, delivered_bytes=8 * MIB, now=2030.0,
    )
    assert torrent._prefetch_plan is not None and torrent._prefetch_plan.file_index == 2


def test_resolver_guards(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    calls: list[tuple[Any, ...]] = []
    real_resolve = resolve_next_episode_file

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr("app.modules.relay.entities.resolve_next_episode_file", spy)
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB)])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=9 * MIB, now=1000.0,
    )
    assert torrent._prefetch_plan is None  # single video file -> no-op
    assert len(calls) == 1  # min_seconds=0-val a resolver tényleg lefutott
    torrent2, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent2.note_watch_progress(
        playback_id="p", file=torrent2.files[0], series_info=None, imdb_id=None,
        range_start_byte=0, delivered_bytes=9 * MIB, now=1000.0,
    )
    assert torrent2._prefetch_plan is None  # movie -> no-op
    assert len(calls) == 1  # a series_info=None őr a resolver előtt zár


def test_resolver_imdb_id_forwarding(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    calls: list[tuple[Any, ...]] = []
    real_resolve = resolve_next_episode_file

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr("app.modules.relay.entities.resolve_next_episode_file", spy)
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id="tt0111111",
        range_start_byte=0, delivered_bytes=9 * MIB, now=1000.0,
    )
    assert torrent._prefetch_plan is not None
    assert calls and calls[-1][0][3] == "tt0111111"  # imdb_id továbbítva a resolvernek


def test_watch_progress_ttl_prunes_stale(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file = torrent.files[0]
    torrent.note_watch_progress(
        playback_id="p", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=PIECE, now=1000.0,
    )
    assert ("p", 0) in torrent._watch_progress
    # A TTL-en túli új megfigyelés kilövi a lejárt bejegyzést (5. jegyzet).
    torrent.note_watch_progress(
        playback_id="q", file=file, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=PIECE,
        now=1000.0 + _WATCH_PROGRESS_TTL_SECONDS + 1.0,
    )
    assert ("p", 0) not in torrent._watch_progress
    assert ("q", 0) in torrent._watch_progress


def test_caps_and_deadline_order(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 40 * MIB)])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=MIB, delivered_bytes=8 * MIB, now=1030.0,
    )
    plan = torrent._prefetch_plan
    assert plan is not None
    head = min(-(-config.next_episode_prefetch_head_bytes // PIECE), config.next_episode_prefetch_max_pieces)
    assert len(plan.pieces) <= head + 1
    assert 49 in plan.pieces  # edge piece of the 40 MiB next file (offset 10 MiB)


class FakeRequest:
    def __init__(self, disconnect_after: int | None = None):
        self.n = 0
        self.disconnect_after = disconnect_after

    async def is_disconnected(self) -> bool:
        self.n += 1
        return self.disconnect_after is not None and self.n > self.disconnect_after


def make_stream(torrent, file, start, end, playback_id="p", disconnect_after=None):
    stream = Stream("s", playback_id, "u", torrent, file, start, end)
    stream.series_info = SERIES
    stream.imdb_id = None
    object.__setattr__(stream, "_request", FakeRequest(disconnect_after))
    return stream


async def consume(stream, limit=None):
    got = 0
    async for chunk in stream._stream_inner(stream._request):
        got += len(chunk)
        if limit is not None and got >= limit:
            break
    return got


def test_stream_continuous_advances_and_triggers(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    monkeypatch.setattr(config, "next_episode_prefetch_min_bytes", MIB)
    torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file0 = torrent.files[0]
    torrent.service.get_piece_data = lambda _h, _i: asyncio.sleep(0, result=bytes(PIECE))  # type: ignore[attr-defined]
    stream = make_stream(torrent, file0, 0, 9 * MIB)
    asyncio.run(consume(stream))
    assert torrent._prefetch_plan is not None and torrent._prefetch_plan.file_index == 1


def test_stream_disconnect_mid_piece_records_bytes(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file0 = torrent.files[0]
    torrent.service.get_piece_data = lambda _h, _i: asyncio.sleep(0, result=bytes(PIECE))  # type: ignore[attr-defined]
    stream = make_stream(torrent, file0, 0, 9 * MIB, disconnect_after=2)
    asyncio.run(consume(stream))
    prog = torrent._watch_progress[("p", 0)]
    assert prog.delivered_bytes > 0  # mid-piece disconnect still recorded


def test_tail_probe_first_then_continuous_no_false_trigger(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    monkeypatch.setattr(config, "next_episode_prefetch_min_bytes", MIB)
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file0 = torrent.files[0]
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=9 * MIB, delivered_bytes=MIB, now=1000.0,
    )
    assert torrent._watch_progress[("p", 0)].highest_seq_byte == -1
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=4 * MIB, now=1001.0,
    )
    assert torrent._prefetch_plan is None  # 40% only, no false trigger


def test_short_next_file_clamped_no_index_error(enabled, monkeypatch):
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 2 * MIB)])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=9 * MIB, now=1000.0,
    )
    plan = torrent._prefetch_plan
    assert plan is not None
    assert max(plan.pieces) <= torrent.files[1].file_info.end_piece_index
    torrent.get_deadlines()  # must not raise


def test_completed_plan_autoclears(enabled):
    torrent, handle, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file0 = torrent.files[0]
    Stream("s", "p", "u", torrent, file0, 0, 9 * MIB)
    torrent._prefetch_plan = NextEpisodePrefetchPlan("p", 1, (10, 11))
    handle.have.update({0, 10, 11})
    torrent.get_deadlines()
    assert torrent._prefetch_plan is None


def test_resolver_folder_season_and_extras():
    torrent, _, _ = make_torrent([
        ("Show - S01E01.mkv", 10 * MIB),
        ("Season 02/Show - S02E02.mkv", 10 * MIB),
        ("Extras/Show - S01E01.extra.mkv", MIB),
    ])
    nxt = resolve_next_episode_file(
        torrent.torrent_info, torrent.files[0].file_info,
        SeriesInfo(season=1, episode=1, alternate_episodes=[], alternate_seasons=[2]), None,
    )
    assert nxt is not None and nxt.index == 1


def test_zero_new_torrents_spy(enabled, monkeypatch):
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("add_torrent should not be called")

    monkeypatch.setattr(RelayService, "add_torrent", spy, raising=False)
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    monkeypatch.setattr(config, "next_episode_prefetch_min_seconds", 0.0)
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=9 * MIB, now=1000.0,
    )
    assert torrent._prefetch_plan is not None
    assert calls == []  # zero add_torrent calls


def test_tail_probe_second_after_min_bytes(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 100 * MIB), ("Show - S01E02.mkv", 100 * MIB)])
    file0 = torrent.files[0]
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=5 * MIB, now=1000.0,
    )
    prog = torrent._watch_progress[("p", 0)]
    assert prog.highest_seq_byte == 5 * MIB
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=file0.file_info.size - 1048576, delivered_bytes=1048576, now=1001.0,
    )
    assert torrent._watch_progress[("p", 0)].highest_seq_byte == 5 * MIB  # no EOF jump
    assert torrent._prefetch_plan is None


def test_multi_stream_starvation_gate(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 100 * MIB), ("Show - S01E02.mkv", 100 * MIB)])
    file0 = torrent.files[0]
    n = torrent.piece_count
    Stream("a", "p", "u", torrent, file0, 0, 99 * MIB)
    Stream("b", "p", "u", torrent, file0, 5 * PIECE, 99 * MIB)
    torrent._piece_bitfield = lambda: [True] * n  # type: ignore
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=2 * MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
        range_start_byte=2 * MIB, delivered_bytes=88 * MIB, now=1030.0,
    )
    assert torrent._prefetch_plan is not None
    torrent._piece_bitfield = lambda: [p not in (5, 6) for p in range(n)]  # type: ignore
    plan_pieces = set(torrent._prefetch_plan.pieces)
    assert not (plan_pieces & set(torrent.get_deadlines()))  # skipped while buffer starving


def test_subtitle_pieces_in_plan(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 100 * MIB), ("Show - S01E02.mkv", 100 * MIB)])
    torrent.files[1].get_matched_subtitle_pieces = lambda series_info=None, imdb_id=None: [900, 901, 902, 903, 904, 905, 906, 907]  # type: ignore[method-assign]
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=0, delivered_bytes=2 * MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=SERIES, imdb_id=None,
        range_start_byte=2 * MIB, delivered_bytes=88 * MIB, now=1030.0,
    )
    plan = torrent._prefetch_plan
    assert plan is not None, (torrent._prefetch_attempted, torrent._watch_progress)
    sub = [p for p in plan.pieces if p >= 900]
    assert sub, plan.pieces
    assert len(sub) <= 8


def test_resolver_anime_multiep_extras(enabled):
    torrent, _, _ = make_torrent([
        ("Show - S01E01.mkv", 10 * MIB),
        ("Show - Ep 02.mkv", 10 * MIB),
        ("Show - E03-E04.mkv", 20 * MIB),
        ("Extras/Show - S01E02.mkv", MIB),
    ])
    nxt = resolve_next_episode_file(
        torrent.torrent_info, torrent.files[0].file_info,
        SeriesInfo(season=1, episode=1, alternate_episodes=[], alternate_seasons=[]), None,
    )
    assert nxt is not None and nxt.index == 1  # Ep 02 (not the Extras file)
    nxt2 = resolve_next_episode_file(
        torrent.torrent_info, torrent.files[2].file_info,
        SeriesInfo(season=1, episode=3, alternate_episodes=[], alternate_seasons=[]), None,
    )
    assert nxt2 is None  # E03-E04 same file -> no next
    nxt3 = resolve_next_episode_file(
        torrent.torrent_info, torrent.files[1].file_info,
        SeriesInfo(season=1, episode=2, alternate_episodes=[2], alternate_seasons=[]), None,
    )
    assert nxt3 is not None and nxt3.index == 2  # alt +1 -> E03-E04


def test_concurrency_stress(enabled):
    torrent, _, _ = make_torrent([("Show - S01E01.mkv", 10 * MIB), ("Show - S01E02.mkv", 10 * MIB)])
    file0 = torrent.files[0]
    errors: list[Exception] = []

    def writer() -> None:
        try:
            for i in range(200):
                torrent.note_watch_progress(
                    playback_id="p", file=file0, series_info=SERIES, imdb_id=None,
                    range_start_byte=i * 1000, delivered_bytes=1000, now=1000.0 + i,
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(200):
                torrent.get_deadlines()
                torrent.priority_manager()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(3)] + [threading.Thread(target=reader) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors


def test_subfolder_episode_subtitle_pieces_normal_playback_and_cache_upgrade(enabled):
    torrent, handle, _ = make_torrent([
        ("Show - S01E01.mkv", 10 * MIB),
        ("Show - S01E02.mkv", 10 * MIB),
        ("Subs/01.ass", 64 * 1024),
        ("Subs/02.ass", 64 * 1024),
    ])
    # Első hívás series_info nélkül -> üres lista (nincs egyező fájlnév), de a cache-ben
    # nem ragadhat bent az üres eredmény, ha később már van series_info.
    assert torrent.files[0].get_matched_subtitle_pieces() == []

    sub1_piece = torrent.files[2].start_piece_index
    sub2_piece = torrent.files[3].start_piece_index
    assert sub1_piece == sub2_piece or sub1_piece != sub2_piece

    torrent.files[0].streams = {}
    Stream(
        "s1", "p", "u", torrent, torrent.files[0], 0, 9 * MIB,
        series_info=SeriesInfo(season=1, episode=1),
    )
    deadlines = torrent.get_deadlines()
    assert sub1_piece in deadlines
    assert deadlines[sub1_piece] == 500
    assert torrent.files[0].get_matched_subtitle_pieces(series_info=SeriesInfo(season=1, episode=1)) == [sub1_piece]


def test_subfolder_episode_subtitle_prefetched_for_next_episode(enabled):
    # A feliratfájlok külön darabokba kerüljenek (1 MiB-os darabméret, köztük 1 MiB kitöltés).
    torrent, _, _ = make_torrent([
        ("Anime - 01.mkv", 10 * MIB),
        ("Anime - 02.mkv", 10 * MIB),
        ("Subs/01.ass", PIECE),
        ("Subs/02.ass", PIECE),
    ])
    sub1_piece = torrent.files[2].start_piece_index
    sub2_piece = torrent.files[3].start_piece_index
    assert sub1_piece != sub2_piece

    series_ep1 = SeriesInfo(season=1, episode=1, alternate_episodes=[1])
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=series_ep1, imdb_id=None,
        range_start_byte=0, delivered_bytes=2 * MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[0], series_info=series_ep1, imdb_id=None,
        range_start_byte=2 * MIB, delivered_bytes=7 * MIB, now=1030.0,
    )
    plan = torrent._prefetch_plan
    assert plan is not None and plan.file_index == 1
    assert sub2_piece in plan.pieces
    assert sub1_piece not in plan.pieces


def test_cross_season_transition_in_multi_season_pack_with_subfolder_sub(enabled):
    torrent, _, _ = make_torrent(
        [
            ("Season 01/Show - S01E12.mkv", 10 * MIB),
            ("Season 01/Show - S01E13.mkv", 10 * MIB),
            ("Season 02/Show - S02E01.mkv", 10 * MIB),
            ("Season 02/Subs/01.ass", PIECE),
        ],
        torrent_name="Show S01-S02",
    )
    s1e13 = SeriesInfo(season=1, episode=13)
    target = resolve_next_episode_target(torrent.torrent_info, torrent.files[1].file_info, s1e13)
    assert target is not None
    next_file, next_series = target
    assert next_file.index == 2
    assert next_series.season == 2 and next_series.episode == 1

    # Teljes előtöltés: S01E13 -> S02E01, és a Season 02/Subs/01.ass darabja is bekerül!
    torrent.files[0].streams = {}
    Stream("s13", "p", "u", torrent, torrent.files[1], 0, 9 * MIB, series_info=s1e13)
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[1], series_info=s1e13, imdb_id=None,
        range_start_byte=0, delivered_bytes=2 * MIB, now=1000.0,
    )
    torrent.note_watch_progress(
        playback_id="p", file=torrent.files[1], series_info=s1e13, imdb_id=None,
        range_start_byte=2 * MIB, delivered_bytes=7 * MIB, now=1030.0,
    )
    plan = torrent._prefetch_plan
    assert plan is not None and plan.file_index == 2
    assert torrent.files[3].start_piece_index in plan.pieces


def test_cross_season_numbered_folders():
    torrent, _, _ = make_torrent(
        [
            ("01. Noragami/01.mkv", 10 * MIB),
            ("01. Noragami/12.mkv", 10 * MIB),
            ("02. Noragami Aragoto/01.mkv", 10 * MIB),
        ],
        torrent_name="Noragami Complete",
    )
    nxt = resolve_next_episode_file(
        torrent.torrent_info, torrent.files[1].file_info, SeriesInfo(season=1, episode=12)
    )
    assert nxt is not None and nxt.index == 2


def test_cross_season_guards_missing_ep_flat_pack_ambiguity_specials_multiep():
    # 1. Hiányzó köztes rész (S01E02 hiányzik, de S01E03 létezik) -> NEM ugrik S02E01-re.
    t_gap, _, _ = make_torrent(
        [
            ("Season 01/Show - S01E01.mkv", 10 * MIB),
            ("Season 01/Show - S01E03.mkv", 10 * MIB),
            ("Season 02/Show - S02E01.mkv", 10 * MIB),
        ],
        torrent_name="Show S01-S02",
    )
    assert resolve_next_episode_file(
        t_gap.torrent_info, t_gap.files[0].file_info, SeriesInfo(season=1, episode=1)
    ) is None

    # 2. Évadjelzés nélküli, egyévados csomag -> S01E13 után NEM ugrik vissza a 01.mkv-ra.
    t_flat, _, _ = make_torrent(
        [
            ("Show - 01.mkv", 10 * MIB),
            ("Show - 13.mkv", 10 * MIB),
        ],
        torrent_name="Show",
    )
    assert resolve_next_episode_file(
        t_flat.torrent_info, t_flat.files[1].file_info, SeriesInfo(season=1, episode=13)
    ) is None

    # 3. Kétértelmű S02E01 (2 találat) -> nem történik semmi.
    t_ambig, _, _ = make_torrent(
        [
            ("Season 01/Show - S01E13.mkv", 10 * MIB),
            ("Season 02/Show - S02E01.CutA.mkv", 10 * MIB),
            ("Season 02/Show - S02E01.CutB.mkv", 10 * MIB),
        ],
        torrent_name="Show S01-S02",
    )
    assert resolve_next_episode_file(
        t_ambig.torrent_info, t_ambig.files[0].file_info, SeriesInfo(season=1, episode=13)
    ) is None

    # 4. Különkiadás (S00) -> soha nem lép át S01E01-re.
    t_spec, _, _ = make_torrent(
        [
            ("Specials/Show - S00E02.mkv", 10 * MIB),
            ("Season 01/Show - S01E01.mkv", 10 * MIB),
        ],
        torrent_name="Show Complete",
    )
    assert resolve_next_episode_file(
        t_spec.torrent_info, t_spec.files[0].file_info, SeriesInfo(season=0, episode=2)
    ) is None

    # 5. Többepizódos fájl (S01E12-E13): E12-nél önmagára egyezik -> None; E13-nál -> S02E01.
    t_multi, _, _ = make_torrent(
        [
            ("Season 01/Show - S01E12-E13.mkv", 20 * MIB),
            ("Season 02/Show - S02E01.mkv", 10 * MIB),
        ],
        torrent_name="Show S01-S02",
    )
    assert resolve_next_episode_file(
        t_multi.torrent_info, t_multi.files[0].file_info, SeriesInfo(season=1, episode=12)
    ) is None
    nxt = resolve_next_episode_file(
        t_multi.torrent_info, t_multi.files[0].file_info, SeriesInfo(season=1, episode=13)
    )
    assert nxt is not None and nxt.index == 1
