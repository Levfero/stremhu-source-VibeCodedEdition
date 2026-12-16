"""TODO-01 (relay-seed-retention): Layer 1 retention + Layer 2 cold-return guard unit tests."""

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, cast

import libtorrent

from app.config import Config, config
from app.modules.relay.service import RelayService


class FakeSession:
    def __init__(self) -> None:
        self.applied: list[dict] = []

    def apply_settings(self, pack: dict) -> None:
        self.applied.append(pack)

    def pause(self) -> None:
        pass

    def set_alert_fd(self, fd: int) -> None:
        pass


class FakeHandle:
    def __init__(self, finished: bool = True, num_connections: int = 1) -> None:
        self.finished = finished
        self.num_connections = num_connections
        self.paused = 0
        self.resumed = 0
        self.valid = True

    def is_valid(self) -> bool:
        return self.valid

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(is_finished=self.finished, num_connections=self.num_connections)

    def pause(self) -> None:
        self.paused += 1

    def resume(self) -> None:
        self.resumed += 1


def make_service(monkeypatch, retention: bool = True) -> Any:
    monkeypatch.setattr(config, "relay_peer_retention", retention)
    monkeypatch.setattr(config, "relay_peer_retention_grace_seconds", 0.05)
    service: Any = object.__new__(RelayService)
    service._closed = False
    service._accepting = True
    service._network_policy = object()
    service._libtorrent_session = FakeSession()
    service._retention_touched_hashes = set()
    service._retention_idle_task = None
    service._retention_active = False
    service._torrents = cast(dict, {})
    service._peer_recover_cooldown = cast(dict, {})
    service._removed_waiters = cast(dict, {})
    service._connection_policy_lock = threading.RLock()
    service.on_save_resume = []
    service._resume_pending = cast(dict, {})
    service.priority_update_queue = asyncio.Queue()
    service._loop = None
    return service


def test_flag_off_is_a_no_op(monkeypatch) -> None:
    service = make_service(monkeypatch, retention=False)
    service._torrents[b"x"] = SimpleNamespace(has_active_streams=True)
    service.update_peer_retention()
    assert service._libtorrent_session.applied == []
    assert service._retention_active is False

def test_idle_grace_restores_and_pauses_only_finished_touched(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        active = FakeHandle(finished=True, num_connections=2)
        idle = FakeHandle(finished=False, num_connections=3)
        service._retention_active = True
        service._retention_touched_hashes = {b"a", b"b"}
        service._torrents = cast(
            dict,
            {
                b"a": SimpleNamespace(has_active_streams=False, torrent_handle=active),
                b"b": SimpleNamespace(has_active_streams=False, torrent_handle=idle),
            },
        )
        await service._retention_idle_teardown()
        assert service._libtorrent_session.applied[0] == {
            "close_redundant_connections": True,
            "seeding_outgoing_connections": True,
        }
        assert active.paused == 1 and active.resumed == 1
        assert idle.paused == 0
        assert service._retention_touched_hashes == set()

    asyncio.run(scenario())


def test_cancellation_during_pause_window_still_resumes(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        handle = FakeHandle(finished=True, num_connections=1)
        service._retention_active = True
        service._retention_touched_hashes = {b"a"}
        service._torrents = cast(
            dict, {b"a": SimpleNamespace(has_active_streams=False, torrent_handle=handle)}
        )
        task = asyncio.ensure_future(service._retention_idle_teardown())
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert handle.paused == 1
        assert handle.resumed == 1

    asyncio.run(scenario())


def test_stream_restart_cancels_pending_idle_grace(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        service._retention_active = True
        service._retention_idle_task = asyncio.ensure_future(service._retention_idle_teardown())
        service._torrents[b"x"] = SimpleNamespace(has_active_streams=True)
        service.update_peer_retention()
        assert service._retention_idle_task is None
        assert service._libtorrent_session.applied == []

    asyncio.run(scenario())


def test_release_native_cancels_idle_task(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        service._retention_idle_task = asyncio.ensure_future(service._retention_idle_teardown())
        await service._release_native()
        assert service._retention_idle_task is None

    asyncio.run(scenario())


def test_cold_return_happy_path_strips_peers_and_swaps_handle(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        sha1 = libtorrent.sha1_hash(bytes.fromhex("ab" * 20))
        ti = object()
        handle = SimpleNamespace(
            is_valid=lambda: True,
            status=lambda: SimpleNamespace(
                is_finished=True, num_peers=0, list_peers=8, connect_candidates=0
            ),
            torrent_file=lambda: ti,
        )
        torrent = SimpleNamespace(
            torrent_handle=handle,
            has_active_streams=False,
            _current_piece_priority=0,
            piece_count=4,
            _last_applied_limit=None,
            _last_applied_handle=None,
            _active_deadlines={},
        )
        service._torrents[sha1] = torrent
        new_handle = SimpleNamespace(
            unset_flags=lambda f: None, prioritize_pieces=lambda p: None
        )
        service._libtorrent_session.add_torrent = lambda atp: new_handle
        removed_calls: list = []
        service._libtorrent_session.remove_torrent = lambda h: removed_calls.append(h)
        policy_calls: list = []
        service.apply_torrent_connection_policy = lambda t: policy_calls.append(t)
        resume = libtorrent.bencode(
            {b"peers": b"xx", b"banned_peers": b"yy", b"piece length": 16384}
        )
        seen: list = []

        def read_resume(data):
            seen.append(data)
            return SimpleNamespace(
                ti=None, save_path="", storage_mode=None, flags=int(libtorrent.torrent_flags.paused)
            )

        monkeypatch.setattr(libtorrent, "read_resume_data", read_resume)

        def request(handle_arg):
            future = asyncio.get_running_loop().create_future()
            for callback in list(service.on_save_resume):
                callback("ab" * 20, resume)
                callback("00" * 20, resume)  # decoy from another torrent
            future.set_result(True)
            return future

        service._request_resume = request
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_result(True)
        service._removed_waiters[sha1] = waiter
        assert await service.recover_stalled_peer_list("ab" * 20) is True
        assert seen and b"peers" not in seen[0] and b"banned_peers" not in seen[0]
        assert torrent.torrent_handle is new_handle
        assert policy_calls == [torrent]

    asyncio.run(scenario())


def test_untouched_finished_torrent_not_paused(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        untouched = FakeHandle(finished=True, num_connections=2)
        service._retention_active = True
        service._retention_touched_hashes = set()
        service._torrents = cast(dict, {b"z": SimpleNamespace(has_active_streams=False, torrent_handle=untouched)})
        await service._retention_idle_teardown()
        assert untouched.paused == 0

    asyncio.run(scenario())


def test_cold_return_timeout_never_removes_and_cooldown(monkeypatch) -> None:
    async def scenario() -> None:
        service = make_service(monkeypatch)
        sha1 = libtorrent.sha1_hash(bytes.fromhex("cd" * 20))
        handle = SimpleNamespace(
            is_valid=lambda: True,
            status=lambda: SimpleNamespace(
                is_finished=True, num_peers=0, list_peers=8, connect_candidates=0
            ),
            torrent_file=lambda: object(),
        )
        service._torrents[sha1] = SimpleNamespace(
            torrent_handle=handle, has_active_streams=False, _current_piece_priority=0, piece_count=4
        )
        removed_calls: list = []
        service._libtorrent_session.remove_torrent = lambda h: removed_calls.append(h)

        async def never(handle_arg):
            await asyncio.sleep(5)
            return True

        service._request_resume = never
        assert await service.recover_stalled_peer_list("cd" * 20) is False
        assert removed_calls == []
        assert await service.recover_stalled_peer_list("cd" * 20) is False

    asyncio.run(scenario())


def test_active_stream_applies_retention_once(monkeypatch) -> None:
    service = make_service(monkeypatch)
    service._torrents[b"x"] = SimpleNamespace(has_active_streams=True)
    service.update_peer_retention()
    service.update_peer_retention()
    assert len(service._libtorrent_session.applied) == 1
    assert service._libtorrent_session.applied[0] == {
        "close_redundant_connections": False,
        "seeding_outgoing_connections": False,
    }
    assert b"x" in service._retention_touched_hashes


def test_default_flags_enabled_and_env_override_disables(monkeypatch) -> None:
    monkeypatch.delenv("RELAY_PEER_RETENTION", raising=False)
    monkeypatch.delenv("NEXT_EPISODE_PREFETCH", raising=False)
    default_cfg = Config(_env_file=None)  # type: ignore[call-arg]
    assert default_cfg.relay_peer_retention is True
    assert default_cfg.next_episode_prefetch is True

    monkeypatch.setenv("RELAY_PEER_RETENTION", "false")
    monkeypatch.setenv("NEXT_EPISODE_PREFETCH", "false")
    disabled_cfg = Config(_env_file=None)  # type: ignore[call-arg]
    assert disabled_cfg.relay_peer_retention is False
    assert disabled_cfg.next_episode_prefetch is False
