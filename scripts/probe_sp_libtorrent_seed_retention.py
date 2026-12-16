"""G1 (relay-seed-retention): native libtorrent ``PRIO_0`` + ``is_finished`` seed-disconnect probe.

Functional probe, not a gate measurement. Runs in a network-disabled container: every seed is a
separate child process (never sharing the probe's event loop), the product's session settings are
copied verbatim from ``server/app/modules/relay/service.py``, and each arm gets its own save path
and its own fresh seed processes so handshakes/announces are measured per arm.

Loopback topology: production leaves ``allow_multiple_connections_per_ip`` at ``False``, so the 8
seeds bind to 8 DISTINCT loopback addresses (``127.0.0.1``..``127.0.0.8``) and the session listens
on ``127.0.0.99`` (distinct from every seed address). Encryption is disabled so ``local_bt_seed``
does not reject the MSE handshake.

Arms: BASE, R-A anchor deadline, R-B min_reconnect_time=1, R-C reconnect on disconnect,
R-D close_redundant_connections=False (CONTROL), R-E background prio 1 (CONTROL),
R-F10/R-F0 max_failcount, R-G active-stream recovery.
Every arm also carries a pre-created, instantly-seeding idle torrent that must drop its
seed-to-seed connections to 0 on shipped arms and stay > 0 on R-D.

Usage (inside the image): python probe_sp_libtorrent_seed_retention.py [--out path.json]
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import libtorrent

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "fixtures"))
from synthetic_torrent import build, build_multi  # noqa: E402

PIECE = 4 * 1024 * 1024
EPISODE = 128 * 1024 * 1024
PIECES_PER_FILE = EPISODE // PIECE  # 32
TOTAL_PIECES = PIECES_PER_FILE * 2  # 64
PEERS = 8
PORT_BASE = 6900
TRACKER_PORT = 6969
RATE = 4_000_000.0
LATENCY = 0.02
PRIO_0 = 0
WINDOW = 4  # Torrent.prefetch_piece_count with 4 MiB pieces
PLAY_INTERVAL = 0.35  # Ep-1 32 pieces ≈ 11.2 s, then hold, then jump to Ep 2
EP1_PIECES = PIECES_PER_FILE
HOLD_S = 6.0  # stay in the is_finished == True state before jumping to Ep 2
EP2_WAIT_S = 20.0
MAX_S = 42.0
TRACKER_INTERVAL = 10
ANNOUNCE = f"http://127.0.0.1:{TRACKER_PORT}/announce"

ALERT_MASK = (
    libtorrent.alert_category.error
    | libtorrent.alert_category.storage
    | libtorrent.alert_category.status
    | libtorrent.alert_category.piece_progress
    | libtorrent.alert_category.peer
    | libtorrent.alert_category.tracker
    | getattr(libtorrent.alert_category, "connect", 0)
)


def product_settings(**overrides) -> "libtorrent.settings_pack":
    """relay/service.py RelayService.__init__ verbatim, plus probe-only listen/enc/alert mask."""
    extra = overrides.pop("extra_mask", 0)
    pack: libtorrent.settings_pack = {
        "listen_interfaces": "127.0.0.99:0",
        "enable_dht": False,
        "enable_lsd": False,
        "enable_upnp": False,
        "enable_natpmp": False,
        "out_enc_policy": int(libtorrent.enc_policy.disabled),
        "in_enc_policy": int(libtorrent.enc_policy.disabled),
        "alert_mask": int(ALERT_MASK) | extra,
        "connections_limit": 300,
        "auto_sequential": False,
        "piece_extent_affinity": True,
        "peer_timeout": 60,
        "piece_timeout": 10,
        "request_timeout": 30,
        "unchoke_interval": 10,
        "active_downloads": -1,
        "active_seeds": -1,
        "active_limit": -1,
        "connection_speed": 100,
        "mixed_mode_algorithm": libtorrent.bandwidth_mixed_algo_t.prefer_tcp,
        "unchoke_slots_limit": 16,
        "min_reconnect_time": 5,
        "strict_end_game_mode": False,
        "optimistic_unchoke_interval": 20,
    }
    pack.update(overrides)
    return pack

async def _start_one_seed(
    work: Path, arm: str, index: int, spec: dict, port_base: int
) -> tuple[asyncio.subprocess.Process, list[tuple[str, int]]]:
    host = f"127.0.0.{index + 1}"
    err_path = work / f"seed_{arm}_{index}.err"
    script = HERE / "sp_seed_service.py"
    if arm.startswith(("F0", "R-")):
        wrapper = work / f"wrapper_{arm}_{index}.py"
        wrapper.write_text(
            "import sys, itertools, pathlib\n"
            "S, IDX = sys.argv[1], int(sys.argv[2])\n"
            "del sys.argv[1:3]\n"
            "sys.path.insert(0, str(pathlib.Path(S) / 'fixtures'))\n"
            "sys.path.insert(0, S)\n"
            "import local_bt_seed\n"
            "_orig = local_bt_seed.LocalSeed.__init__\n"
            "def _init(self, *a, **k):\n"
            "    _orig(self, *a, **k)\n"
            "    self.sequence = itertools.count(IDX * 10000 + 1)\n"
            "local_bt_seed.LocalSeed.__init__ = _init\n"
            "import asyncio, sp_seed_service\n"
            "asyncio.run(sp_seed_service.main())\n",
            encoding="utf-8",
        )
        script = wrapper
    (work / f"spec_{arm}_{index}.json").write_text(json.dumps(spec), encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        *( [str(HERE), str(index)] if arm.startswith(("F0", "R-")) else [] ),
        "--spec",
        str(work / f"spec_{arm}_{index}.json"),
        "--stats",
        str(work / f"stats_{arm}_{index}.json"),
        stdout=asyncio.subprocess.PIPE,
        stderr=err_path.open("wb"),
    )
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 15)
    except asyncio.TimeoutError:
        line = b""
    if not line:
        proc.kill()
        await asyncio.wait_for(proc.wait(), 5)
        err = err_path.read_text(errors="replace")[-400:] if err_path.exists() else ""
        raise RuntimeError(
            f"seed {arm}#{index} on {host}:{port_base} rc={proc.returncode} line={line!r} stderr={err!r}"
        )
    try:
        ready = json.loads(line)
    except Exception:
        proc.kill()
        await asyncio.wait_for(proc.wait(), 5)
        err = err_path.read_text(errors="replace")[-400:] if err_path.exists() else ""
        raise RuntimeError(
            f"seed {arm}#{index} on {host}:{port_base} rc={proc.returncode} line={line!r} stderr={err!r}"
        ) from None
    print(f"seed {arm}#{index} on {host}:{port_base} ready", flush=True)
    return proc, [(str(h), int(p)) for h, p in ready["endpoints"]]


async def launch_seeds(work: Path, arm: str, arm_idx: int) -> tuple[list, list[tuple[str, int]]]:
    """One fresh seed process per peer for this arm, launched concurrently."""
    port_base = PORT_BASE + arm_idx * 10
    tracker_port = 7100 + arm_idx
    torrents = [
        {"id": "t", "name": "Show.mkv", "piece_size": PIECE, "files": [EPISODE, EPISODE]},
        {"id": "idle", "name": "Show-Idle.mkv", "piece_size": PIECE, "total_size": PIECE},
    ]
    specs = []
    for index in range(PEERS):
        host = f"127.0.0.{index + 1}"
        spec = {
            "peers": 1,
            "seed": index,
            "host": host,
            "port_base": port_base,
            "profiles": [{"rate_bytes_per_s": RATE, "latency_s": LATENCY}],
            "torrents": torrents,
        }
        if index == 0:
            spec["tracker"] = {
                "port": tracker_port,
                "advertise": host,
                "peers": [[f"127.0.0.{j + 1}", port_base] for j in range(PEERS)],
                "interval": TRACKER_INTERVAL,
            }
        specs.append(spec)
    results = await asyncio.gather(
        *(_start_one_seed(work, arm, i, s, port_base) for i, s in enumerate(specs)),
        return_exceptions=True,
    )
    procs: list[asyncio.subprocess.Process] = []
    endpoints: list[tuple[str, int]] = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        procs.append(result[0])
        endpoints.extend(result[1])
    return procs, endpoints


def seed_stats(work: Path, arm: str) -> dict:
    per_peer = []
    for index in range(PEERS):
        path = work / f"stats_{arm}_{index}.json"
        per_peer.append(json.loads(path.read_text()) if path.exists() else None)
    handshakes = [s["handshakes"] for s in per_peer if s]
    first_handshakes = {
        info_hash: ts
        for s in per_peer
        if s
        for info_hash, ts in (s.get("first_handshake_monotonic") or {}).items()
    }
    return {
        "peers_with_stats": sum(1 for s in per_peer if s),
        "handshakes_total": sum(handshakes),
        "handshakes_per_peer": handshakes,
        "first_handshake_monotonic": first_handshakes,
        "bytes_sent": sum(s["bytes_sent"] for s in per_peer if s),
        "peak_connections": max((s["peak_connections"] for s in per_peer if s), default=0),
        "tracker_announces": per_peer[0]["tracker_announces"] if per_peer and per_peer[0] else None,
        "errors": [e for s in per_peer if s for e in s["errors"]],
    }


def snapshot(handle) -> dict:
    status = handle.status()
    return {
        "is_finished": bool(status.is_finished),
        "is_seeding": bool(status.is_seeding),
        "num_peers": status.num_peers,
        "num_seeds": status.num_seeds,
        "num_connections": status.num_connections,
        "total_wanted": status.total_wanted,
        "total_wanted_done": status.total_wanted_done,
        "connect_candidates": status.connect_candidates,
        "state": str(status.state),
        "flags": int(status.flags),
        "list_peers": int(status.list_peers),
        "list_seeds": int(status.list_seeds),
        "num_complete": status.num_complete,
        "num_incomplete": status.num_incomplete,
        "pieces": sum(1 for p in status.pieces if p),
    }


def peers_brief(handle) -> list[dict]:
    listing = getattr(handle, "list_peers", None) or getattr(handle, "get_peer_info", None)
    if listing is None:
        return []
    return [
        {
            "ip": str(peer.ip),
            "flags": int(peer.flags),
            "connection_type": int(peer.connection_type),
            "progress": round(float(peer.progress), 3),
        }
        for peer in listing()
    ]


def connect_all(handle, endpoints: list[tuple[str, int]]) -> None:
    for host, port in endpoints:
        handle.connect_peer((host, port))


class Telemetry:
    def __init__(self) -> None:
        self.disconnected: list[dict] = []
        self.disc_timeline: list[dict] = []
        self.logs: list[dict] = []
        self.tracker: list[dict] = []
        self.tracker_errors: list[dict] = []
        self.finished: list[int] = []
        self.alert_counts: dict[str, int] = {}
        self.t0 = time.monotonic()

    def pump(self, ses: libtorrent.session) -> None:
        for alert in ses.pop_alerts():
            self.alert_counts[type(alert).__name__] = self.alert_counts.get(type(alert).__name__, 0) + 1
            if isinstance(alert, libtorrent.peer_disconnected_alert):
                error = getattr(alert, "error", None)
                self.disconnected.append(
                    {
                        "message": alert.message(),
                        "code": error.value() if error is not None else -1,
                        "text": error.message() if error is not None else "",
                    }
                )
                if len(self.disconnected) <= 30:
                    self.disc_timeline.append(
                        {
                            "t": round(time.monotonic() - self.t0, 3),
                            "message": alert.message(),
                            "code": error.value() if error is not None else -1,
                            "text": error.message() if error is not None else "",
                        }
                    )
            elif isinstance(alert, libtorrent.tracker_reply_alert):
                self.tracker.append(
                    {
                        "t": round(time.monotonic() - self.t0, 3),
                        "num_peers": getattr(alert, "num_peers", None),
                        "message": alert.message(),
                    }
                )
            elif isinstance(alert, libtorrent.tracker_error_alert):
                self.tracker_errors.append({"message": alert.message()})
            elif isinstance(alert, libtorrent.tracker_warning_alert):
                self.tracker_errors.append({"message": alert.message()})
            elif isinstance(alert, libtorrent.piece_finished_alert):
                self.finished.append(alert.piece_index)
            elif type(alert).__name__ in ("torrent_log_alert", "peer_log_alert", "log_alert"):
                self.logs.append(
                    {"t": round(time.monotonic() - self.t0, 3), "type": type(alert).__name__, "message": alert.message()}
                )

def refresh(handle, cursor: int, applied: set[int], anchor: bool, file_end: int, prio: bool = False) -> set[int]:
    """The product's ``upstream`` window: 0 ms for the current piece, 2000 + 1000*d for the rest."""
    wanted = set(range(cursor, min(cursor + WINDOW, file_end)))
    if anchor:
        nxt = cursor + WINDOW
        if nxt < file_end:
            wanted.add(nxt)
    for piece in applied - wanted:
        handle.reset_piece_deadline(piece)
        if prio and not handle.have_piece(piece):
            handle.piece_priority(piece, 0)
    for piece in sorted(wanted):
        distance = piece - cursor
        deadline = 60000 if piece >= cursor + WINDOW else (0 if distance == 0 else 2000 + distance * 1000)
        if prio:
            handle.piece_priority(piece, 7)
        handle.set_piece_deadline(piece, deadline)
    return wanted


async def run_cycle(
    ses: libtorrent.session,
    handle,
    idle,
    endpoints: list[tuple[str, int]],
    *,
    anchor: bool,
    reconnect: bool,
    recover: bool,
    prio: bool = False,
    pause_resume: bool = False,
    connect_once: bool = False,
    clear_peers: bool = False,
    clear_connect: bool = False,
    wake: str = "",
    lifecycle: str = "",
) -> dict:
    tele = Telemetry()
    # Peers arrive through the announce URL carried by both torrents; connect_peer is not used
    # (this libtorrent build rejects both list and tuple endpoints).

    idle_seeding = False
    for _ in range(100):
        if idle.status().is_seeding:
            idle_seeding = True
            break
        await asyncio.sleep(0.05)
    print("  idle seeding checked", flush=True)
    idle_peak = idle.status().num_connections

    applied: set[int] = set()
    cursor = 0
    started = time.monotonic()
    next_tick = started + PLAY_INTERVAL
    holding = False
    hold_at = None
    jumped = False
    jump_at = None
    ep2_wait = None
    ep2_snapshots: list[dict] = []
    ep2_had_32_before_jump = False
    finished_transitions = 0
    was_finished = False
    handled_disc = 0
    last_reannounce_at = 0.0
    idle_final = 0
    recovery_calls = 0
    last_beat = 0.0
    done_pause = False
    life_done = False
    life: dict = {}
    applied = refresh(handle, 0, applied, anchor, EP1_PIECES, prio)

    while time.monotonic() - started < MAX_S:
        now = time.monotonic()
        tele.pump(ses)
        snap = snapshot(handle)
        if now - last_beat >= 5.0:
            last_beat = now
            print(
                f"t={now - started:.1f}s cursor={cursor} pieces={snap['pieces']} "
                f"peers={snap['num_peers']} fin={snap['is_finished']} hold={holding} jump={jumped}",
                flush=True,
            )
        if snap["is_finished"] and not was_finished:
            finished_transitions += 1
        was_finished = snap["is_finished"]
        idle_final = idle.status().num_connections
        idle_peak = max(idle_peak, idle_final)
        if not holding and not jumped and cursor >= EP1_PIECES - 1:
            holding = True
            hold_at = now
        elif holding and not jumped and now - hold_at >= HOLD_S:
            jumped = True
            jump_at = now
            ep2_had_32_before_jump = handle.have_piece(EP1_PIECES)
            if wake == "file_priority":
                handle.file_priority(1, 4)
            cursor = EP1_PIECES
            applied = refresh(handle, cursor, applied, anchor, TOTAL_PIECES, prio)
            ep2_snapshots.append({"at_s": 0.0, "snap": snap})
        elif not holding and not jumped and now >= next_tick:
            cursor += 1
            next_tick = now + PLAY_INTERVAL
            applied = refresh(handle, cursor, applied, anchor, EP1_PIECES, prio)
        if jumped:
            elapsed = time.monotonic() - jump_at
            for mark in (1.0, 5.0, 15.0, 25.0):
                if elapsed >= mark and not any(s["at_s"] == mark for s in ep2_snapshots):
                    ep2_snapshots.append({"at_s": mark, "snap": snapshot(handle)})
            if ep2_wait is None and handle.have_piece(EP1_PIECES):
                ep2_wait = round(elapsed, 3)
            if (ep2_wait is not None and elapsed >= 5.0) or elapsed >= EP2_WAIT_S:
                break
        if jumped and not done_pause and time.monotonic() - jump_at >= 1.0:
            done_pause = True
            if snap["num_peers"] == 0:
                if pause_resume:
                    handle.pause()
                    handle.resume()
                if connect_once:
                    for h, p in endpoints:
                        handle.connect_peer((h, p))
            if clear_peers and snap["num_peers"] == 0:
                if hasattr(handle, "clear_peers"):
                    handle.clear_peers()
                if clear_connect:
                    for h, p in endpoints:
                        handle.connect_peer((h, p))
                else:
                    handle.force_reannounce(0, -1, libtorrent.reannounce_flags_t.ignore_min_interval)
            if wake and snap["num_peers"] == 0:
                if wake == "ip_filter":
                    handle.unset_flags(libtorrent.torrent_flags.apply_ip_filter)
                    await asyncio.sleep(0.2)
                    handle.set_flags(libtorrent.torrent_flags.apply_ip_filter)
                elif wake == "upload_mode":
                    handle.set_upload_mode(True)
                    await asyncio.sleep(0.2)
                    handle.set_upload_mode(False)
                elif wake == "max_conns":
                    handle.set_max_connections(49)
                    await asyncio.sleep(0.2)
                    handle.set_max_connections(50)
        if lifecycle and jumped:
            el = time.monotonic() - jump_at
            if lifecycle == "S1" and snap["is_finished"] and snap["pieces"] >= 36 and not life_done:
                life_done = True
                ses.apply_settings({"close_redundant_connections": True, "seeding_outgoing_connections": True})
                await asyncio.sleep(1.0)
                at1 = (handle.status().num_connections, idle.status().num_connections)
                await asyncio.sleep(2.0)
                at3 = (handle.status().num_connections, idle.status().num_connections)
                after = None
                if at3[0] > 0:
                    handle.pause()
                    await asyncio.sleep(0.2)
                    handle.resume()
                    await asyncio.sleep(1.0)
                    after = handle.status().num_connections
                life["S1"] = {"at1": at1, "at3": at3, "after_pause_resume": after}
            if lifecycle == "S2" and not life_done and el >= 1.0:
                life_done = True
                t0 = time.monotonic()
                handle.force_recheck()
                life["S2"] = {"recheck_s": round(time.monotonic() - t0, 3)}
                await asyncio.sleep(1.0)
                life["S2"]["cc_after"] = handle.status().connect_candidates
            if lifecycle == "S3" and not life_done and el >= 1.0:
                life_done = True
                t0 = time.monotonic()
                ti = handle.torrent_file()
                handle.save_resume_data(libtorrent.save_resume_flags_t.flush_disk_cache)
                resume_bytes = None
                for _ in range(60):
                    for a in list(ses.pop_alerts()):
                        if isinstance(a, libtorrent.save_resume_data_alert):
                            rd = libtorrent.write_resume_data(a.params)
                            for k in (b"peers", b"peers6", b"banned_peers", b"banned_peers6"):
                                rd.pop(k, None)
                            resume_bytes = libtorrent.bencode(rd)
                    if resume_bytes is not None:
                        break
                    await asyncio.sleep(0.05)
                dur = round((time.monotonic() - t0) * 1000, 1)
                before_pieces = handle.status().num_pieces if handle.is_valid() else -1
                ses.remove_torrent(handle)
                for _ in range(20):
                    if any(isinstance(a, libtorrent.torrent_removed_alert) for a in list(ses.pop_alerts())):
                        break
                    await asyncio.sleep(0.05)
                atp = libtorrent.read_resume_data(resume_bytes)
                atp.ti = ti
                atp.flags &= ~(libtorrent.torrent_flags.auto_managed | libtorrent.torrent_flags.paused)
                handle = ses.add_torrent(atp)
                handle.prioritize_pieces([PRIO_0] * TOTAL_PIECES)
                for d, piece in enumerate(range(EP1_PIECES, EP1_PIECES + 4)):
                    handle.set_piece_deadline(piece, 0 if d == 0 else 2000 + d * 1000)
                life["S3"] = {"reload_ms": dur, "pieces_before": before_pieces}
        if reconnect:
            for event in tele.disconnected[handled_disc:]:
                if "finished" in event["message"].lower() and now - last_reannounce_at >= 1.0:
                    last_reannounce_at = now
                    recovery_calls += 1
                    handle.force_reannounce(0, -1, libtorrent.reannounce_flags_t.ignore_min_interval)
            handled_disc = len(tele.disconnected)
        if recover and snap["num_peers"] == 0 and not handle.have_piece(cursor) and now - last_reannounce_at >= 2.0:
            last_reannounce_at = now
            recovery_calls += 1
            handle.force_reannounce(0, -1, libtorrent.reannounce_flags_t.ignore_min_interval)
        await asyncio.sleep(0.05)

    tele.pump(ses)
    snap = snapshot(handle)
    return {
        "seconds": round(time.monotonic() - started, 3),
        "pieces_walked": cursor,
        "ep2_piece32_wait_s": ep2_wait,
        "ep2_had_32_before_jump": ep2_had_32_before_jump,
        "is_finished_transitions": finished_transitions,
        "ep2_snapshots": ep2_snapshots,
        "alert_counts": tele.alert_counts,
        "final": snap,
        "peers_at_end": peers_brief(handle),
        "redundant_disconnects": sum(1 for e in tele.disconnected if "finished" in e["message"].lower()),
        "disconnect_codes": sorted({e["code"] for e in tele.disconnected}),
        "disconnect_texts": sorted({e["text"] for e in tele.disconnected})[:4],
        "disc_timeline": tele.disc_timeline,
        "internal_logs": [l for l in tele.logs if l["t"] >= 10.0][:500],
        "handle_methods": sorted(m for m in dir(handle) if not m.startswith("_")),
        "lifecycle": life,
        "handle_has": {"clear_peers": hasattr(handle, "clear_peers"), "connect_peer": hasattr(handle, "connect_peer")},
        "tracker_replies": tele.tracker[:12],
        "tracker_errors": tele.tracker_errors[:3],
        "recovery_calls": recovery_calls,
        "idle_torrent": {
            "seeding": idle_seeding,
            "peak_connections": idle_peak,
            "final_connections": idle_final,
        },
    }
ARMS: tuple[tuple[str, dict, dict], ...] = (
    ("BASE", {}, {}),
    ("R-A_anchor_deadline", {}, {"anchor": True}),
    ("R-B_min_reconnect_time_1", {"min_reconnect_time": 1}, {}),
    ("R-C_reconnect_on_disconnect", {}, {"reconnect": True}),
    ("R-D_close_redundant_off_CONTROL", {"close_redundant_connections": False}, {}),
    ("R-E_background_prio1_CONTROL", {"background": 1}, {}),
    ("R-F10_max_failcount_10", {"max_failcount": 10}, {}),
    ("R-F0_max_failcount_0", {"max_failcount": 0}, {}),
    ("R-G_active_stream_recovery", {}, {"recover": True}),
    ("R-H_piece_priority", {}, {"prio": True}),
    ("R-I_piece_priority_plus_reannounce", {}, {"prio": True, "recover": True}),
    ("BASE_diag", {}, {}),
    ("F0_unique_peer_id", {}, {}),
    ("R-J_pause_resume", {}, {"pause_resume": True}),
    ("R-K_connect_peer", {}, {"connect_once": True}),
    ("R-L_clear_peers", {}, {"clear_peers": True}),
    ("R-M_clear_and_connect", {}, {"clear_peers": True, "clear_connect": True}),
    ("R-O_toggle_ip_filter", {}, {"wake": "ip_filter"}),
    ("R-P_toggle_upload_mode", {}, {"wake": "upload_mode"}),
    ("R-Q_toggle_max_conns", {}, {"wake": "max_conns"}),
    ("R-R_file_priority", {}, {"wake": "file_priority"}),
    ("R-S_no_seed_out_CONTROL", {"close_redundant_connections": False, "seeding_outgoing_connections": False}, {}),
    ("S1_rs_idle_teardown", {"close_redundant_connections": False, "seeding_outgoing_connections": False}, {"lifecycle": "S1"}),
    ("S2_cold_return_recheck", {}, {"lifecycle": "S2"}),
    ("S3_cold_return_fastresume_readd", {}, {"lifecycle": "S3"}),
)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out")
    parser.add_argument("--arms", default=None)
    parser.add_argument("--log-alerts", action="store_true")
    args = parser.parse_args()
    extra_mask = 0
    if args.log_alerts:
        for name in ("torrent_log", "session_log"):
            extra_mask |= getattr(libtorrent.alert_category, name, 0)
    selected = set(args.arms.split(",")) if args.arms else None
    arms = [a for a in ARMS if selected is None or a[0] in selected]

    import tempfile

    import faulthandler

    faulthandler.dump_traceback_later(90, repeat=True, file=sys.stderr)

    result: dict = {
        "id": "g1-seed-retention-probe-v1",
        "is_measurement": False,
        "kind": "G1 functional probe (TODO-01 Stage 1); not gate data",
        "native_version": libtorrent.__version__,
        "piece_size": PIECE,
        "episodes": 2,
        "episode_bytes": EPISODE,
        "pieces_per_file": PIECES_PER_FILE,
        "seed": {
            "peers": PEERS,
            "addresses": [f"127.0.0.{i + 1}:{PORT_BASE}" for i in range(PEERS)],
            "listen": "127.0.0.99:0",
            "rate_bytes_per_s_per_peer": RATE,
            "latency_s": LATENCY,
            "tracker_interval": TRACKER_INTERVAL,
            "process": "one child process per peer, fresh per arm",
        },
        "window_pieces": WINDOW,
        "play_interval_s": PLAY_INTERVAL,
        "arms": {},
    }

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for arm_idx, (name, overrides, cycle) in enumerate(arms):
            print(f"ARM {name} start", flush=True)
            save = work / f"arm_{name}"
            save.mkdir(parents=True, exist_ok=True)
            (save / "Show-Idle.mkv").write_bytes(bytes(PIECE))
            announce = f"http://127.0.0.1:{7100 + arm_idx}/announce"
            procs, endpoints = await launch_seeds(work, name, arm_idx)
            print(f"  seeds {name}", flush=True)
            overrides = dict(overrides)
            background = overrides.pop("background", PRIO_0)
            ses = libtorrent.session(product_settings(extra_mask=extra_mask, **overrides))
            params = libtorrent.add_torrent_params()
            params.ti = libtorrent.torrent_info(
                build_multi("Show.mkv", PIECE, [EPISODE, EPISODE], announce).torrent_bytes
            )
            params.save_path = str(save)
            params.flags &= ~(libtorrent.torrent_flags.auto_managed | libtorrent.torrent_flags.paused)
            handle = ses.add_torrent(params)
            handle.prioritize_pieces([background] * TOTAL_PIECES)

            idle_params = libtorrent.add_torrent_params()
            idle_params.ti = libtorrent.torrent_info(build("Show-Idle.mkv", PIECE, PIECE, announce).torrent_bytes)
            idle_params.save_path = str(save)
            idle_params.flags &= ~(libtorrent.torrent_flags.auto_managed | libtorrent.torrent_flags.paused)
            idle = ses.add_torrent(idle_params)
            idle.prioritize_pieces([4])

            kwargs = {"anchor": False, "reconnect": False, "recover": False, "prio": False, "pause_resume": False, "connect_once": False, "clear_peers": False, "clear_connect": False, "wake": "", "lifecycle": ""}
            kwargs.update(cycle)
            try:
                arm = await asyncio.wait_for(run_cycle(ses, handle, idle, endpoints, **kwargs), timeout=70)
            except asyncio.TimeoutError:
                arm = {"timeout": True}
            arm["session_overrides"] = overrides
            arm["background_priority"] = background
            print(f"  cycle {name} done", flush=True)
            ses.pause()
            if handle.is_valid():
                ses.remove_torrent(handle)
            ses.remove_torrent(idle)
            del handle, idle
            del ses
            print(f"  ses {name} closed", flush=True)
            for proc in procs:
                proc.terminate()
            print(f"  seeds {name} stopping", flush=True)
            await asyncio.gather(
                *(asyncio.wait_for(proc.wait(), 5) for proc in procs), return_exceptions=True
            )
            for proc in procs:
                if proc.returncode is None:
                    proc.kill()
            print(f"  seeds {name} stopped", flush=True)
            arm["seed_stats"] = seed_stats(work, name)
            result["arms"][name] = arm
            if args.out:
                Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
            print(f"ARM {name} done", flush=True)

    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


asyncio.run(main())
