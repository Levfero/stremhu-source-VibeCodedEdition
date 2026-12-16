"""Next-episode prefetch gate client (feature/next-episode-prefetch).

Phase 1 watches episode N (file 0) of a two-file synthetic torrent, paced at the
configured bitrate with a playback clock + TCP backpressure (like benchmark_sp_playback.py),
so it lasts realistically past ``min_seconds`` and crosses the 80% threshold. A startup
tail probe is issued first to prove no false trigger. Phase 2 requests episode N+1
(file 1) with a BOUNDED read (8-12 MiB) plus a tail probe and measures real
``time_to_start_s``. ``--phase1-only`` stops after Phase 1 (zero-Ep-2-piece proof).
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

TICK = 0.05

_PROG: Path | None = None


def note(msg: str) -> None:
    if _PROG is not None:
        _PROG.parent.mkdir(parents=True, exist_ok=True)
        with _PROG.open("a", encoding="utf-8") as handle:
            handle.write(msg + "\n")


async def read_range(client, url, headers, limit=None, pace_bps=None, stop=None):
    total = 0
    marks = {}
    last = None
    stalls = 0
    stall_s = 0.0
    started = time.monotonic()
    async with client.stream("GET", url, headers=headers) as response:
        marks["headers"] = time.monotonic()
        marks["status"] = response.status_code
        marks["content_range"] = response.headers.get("content-range")
        async for chunk in response.aiter_raw(65536):
            now = time.monotonic()
            if "first_byte" not in marks:
                marks["first_byte"] = now
            if last is not None and now - last > 0.5:
                stalls += 1
                stall_s += now - last
            last = now
            total += len(chunk)
            if pace_bps:
                due = started + total / pace_bps
                delay = due - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
            if stop is not None and stop.is_set():
                break
            if limit is not None and total >= limit:
                break
    marks["bytes"] = total
    marks["stalls"] = stalls
    marks["stall_s"] = round(stall_s, 3)
    marks["done"] = time.monotonic()
    return marks


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--targets", required=True)
    parser.add_argument("--target-id", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--bitrate-mbit", type=float, default=30.0)
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--chunk-mib", type=int, default=0)
    parser.add_argument("--tail-mib", type=int, default=1)
    parser.add_argument("--ep2-mib", type=int, default=8)
    parser.add_argument("--buffer-s", type=float, default=20.0)
    parser.add_argument("--phase1-only", action="store_true")
    args = parser.parse_args()

    global _PROG
    _PROG = Path(args.out).with_suffix(".progress")
    if _PROG.exists():
        _PROG.unlink()

    data = json.loads(Path(args.targets).read_text(encoding="utf-8"))
    target = next(t for t in data["targets"] if t["id"] == args.target_id)
    episodes = target["episodes"]
    url_a = f"{args.base}/api/{data['api_key']}/stream/{episodes[0]['token']}"
    url_b = f"{args.base}/api/{data['api_key']}/stream/{episodes[1]['token']}"
    pace = args.bitrate_mbit * 1000 * 1000 / 8
    result: dict = {"target": args.target_id, "bitrate_mbit": args.bitrate_mbit, "errors": []}
    timeout = httpx.Timeout(300.0, connect=30.0)
    async with httpx.AsyncClient(verify=False, trust_env=False, timeout=timeout, http2=False) as client:
        # Startup tail probe (must not trigger prefetch).
        probe = await read_range(client, url_a, {"Range": f"bytes=-{args.tail_mib * 1024 * 1024}"})
        result["tail_probe"] = {"status": probe.get("status"), "bytes": probe.get("bytes")}
        print(f"PHASE-PROBE done {result['tail_probe']}", file=sys.stderr, flush=True)
        note(f"PROBE {result['tail_probe']}")
        size = None
        t1 = time.monotonic()
        if args.chunk_mib:
            delivered = 0
            chunk = args.chunk_mib * 1024 * 1024
            first_marks = None
            while True:
                headers = {"Range": f"bytes={delivered}-{delivered + chunk - 1}"} if delivered else {"Range": f"bytes=0-{chunk - 1}"}
                try:
                    marks = await read_range(client, url_a, headers, pace_bps=pace)
                except Exception as exc:  # noqa: BLE001 - chunked gate must survive one bad chunk
                    result["errors"].append(f"{type(exc).__name__}: {str(exc)[:200]}")
                    break
                if first_marks is None:
                    first_marks = marks
                if size is None and marks.get("content_range"):
                    size = int(marks["content_range"].rsplit("/", 1)[1])
                got = marks.get("bytes", 0)
                if got and size is not None and got < chunk and delivered + got < size:
                    result["errors"].append(f"short read {got} < {chunk}")
                delivered += got
                if got == 0 or (size and delivered >= size) or delivered > 4 * 1024 * 1024 * 1024:
                    break
            result["phase1_chunked_bytes"] = delivered
            result["file_size"] = size
            result["t_start_monotonic"] = t1
            result["start"] = {
                "bytes_received": delivered,
                "ttfb_s": round(first_marks["first_byte"] - t1, 3) if first_marks and first_marks.get("first_byte") else None,
                "time_to_start_s": round(first_marks["first_byte"] - t1, 3) if first_marks and first_marks.get("first_byte") else None,
                "stalls": 0,
                "stall_s": 0.0,
            }
        else:
            # Valódi lejátszó-puffer modell: full speed amíg a buffer tele, utána playback-óra.
            max_buffer_bytes = int(args.buffer_s * pace)
            buffered = 0
            marks = {"bytes": 0, "stalls": 0, "stall_s": 0.0, "first_byte": None, "done": None}
            async with client.stream("GET", url_a, headers={"Range": "bytes=0-"}) as response:
                marks["headers"] = time.monotonic()
                marks["status"] = response.status_code
                marks["content_range"] = response.headers.get("content-range")
                last = None
                async for chunk in response.aiter_raw(65536):
                    now = time.monotonic()
                    if marks["first_byte"] is None:
                        marks["first_byte"] = now
                    if last is not None and now - last > 0.5:
                        marks["stalls"] += 1
                        marks["stall_s"] += now - last
                    last = now
                    buffered += len(chunk)
                    marks["bytes"] += len(chunk)
                    if buffered >= max_buffer_bytes:
                        await asyncio.sleep(len(chunk) / pace)
                        buffered -= len(chunk)
                marks["done"] = time.monotonic()
            if marks.get("content_range"):
                size = int(marks["content_range"].rsplit("/", 1)[1])
            result["phase1_bytes"] = marks["bytes"]
            result["file_size"] = size
            result["t_start_monotonic"] = t1
            result["start"] = {
                "bytes_received": marks["bytes"],
                "ttfb_s": round(marks["first_byte"] - t1, 3) if marks["first_byte"] else None,
                "time_to_start_s": round(marks["first_byte"] - t1, 3) if marks["first_byte"] else None,
                "stalls": marks["stalls"],
                "stall_s": round(marks["stall_s"], 3),
            }
        if not args.phase1_only:
            print(f"PHASE-1 done bytes={result.get('phase1_bytes') or result.get('phase1_chunked_bytes')}", file=sys.stderr, flush=True)
            note(f"PHASE1 bytes={result.get('phase1_bytes') or result.get('phase1_chunked_bytes')}")
            # Phase 2: BOUNDED ep-2 read + tail probe FULL socket speed (no pacing floor).
            t2 = time.monotonic()
            ep2_bytes = args.ep2_mib * 1024 * 1024
            try:
                m2, probe2 = await asyncio.gather(
                    read_range(client, url_b, {"Range": "bytes=0-"}, limit=ep2_bytes),
                    read_range(client, url_b, {"Range": f"bytes=-{args.tail_mib * 1024 * 1024}"}),
                )
            except Exception as exc:  # noqa: BLE001 - Phase 2 must not crash the client
                result["errors"].append(f"{type(exc).__name__}: {str(exc)[:200]}")
                m2, probe2 = {"bytes": 0}, {"bytes": 0}
                m2.setdefault("done", time.monotonic())
                probe2.setdefault("done", time.monotonic())
            result["next_episode"] = {
                "status": m2.get("status"),
                "headers_s": round(m2["headers"] - t2, 3) if "headers" in m2 else None,
                "ttfb_s": round(m2["first_byte"] - t2, 3) if "first_byte" in m2 else None,
                "bytes": m2.get("bytes"),
                "tail_bytes": probe2.get("bytes"),
                "time_to_start_s": round(max(m2["done"], probe2["done"]) - t2, 3),
            }
            print(f"PHASE-2 done {result['next_episode']}", file=sys.stderr, flush=True)
            note(f"PHASE2 {result['next_episode']}")
    Path(args.out).write_text(json.dumps(result), encoding="utf-8")
    print(json.dumps({"target": args.target_id, "errors": result["errors"],
                      "next_ttfb_s": (result.get("next_episode") or {}).get("ttfb_s")}))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 - diagnostics only
        note(f"EXC {type(exc).__name__}: {str(exc)[:200]}")
        raise