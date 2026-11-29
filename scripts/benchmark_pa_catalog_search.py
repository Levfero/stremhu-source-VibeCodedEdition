"""Catalog name-search benchmark (main audit, PA10): ``StremioCatalogsService.get_catalog``, offline.

Run from ``server/`` (it imports ``app``, ``tests/helpers.py`` and the stream-list benchmark's
synthetic sources)::

    .venv/Scripts/python.exe ../scripts/benchmark_pa_catalog_search.py --json out.json

Inside an image, mount this directory as ``/bench`` and the test helper as in
``benchmark_pa_stream_list.py``.

What one sample is: one ``get_catalog`` name search (``extra.search`` is a title, not ``t-<id>``)
with a stubbed tracker provider that returns the synthetic sources at once (no network, no live
tracker, no DB). The same sources as the stream-list benchmark: 300 movie torrents (4 files),
300 series packs (24 files), 100 anime batches (100 files); names unique per torrent.

Cases: movie search over the movie sources, and series search over the series and the anime
sources. ``cold`` clears the name caches before every sample; ``warm`` repeats the search with
filled caches. Per request: wall time and the longest event-loop gap seen by a ticker coroutine
(``--ticker-interval``). The JSON also holds an output fingerprint per case (SHA-256 of the meta
previews) to prove that a change keeps the result identical.
"""

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Importing the stream-list benchmark sets the throwaway environment and registers the models.
import benchmark_pa_stream_list as stream_bench  # noqa: E402

from app.modules.stremio.catalogs_service import StremioCatalogsService  # noqa: E402
from app.modules.stremio.enums import MediaType  # noqa: E402
from app.modules.stremio.schemas import ParsedExtra  # noqa: E402

assert os.environ.get("STREMHU_LOAD_DOTENV") == "false"


class StubProvider:
    def __init__(self, sources):
        self.sources = sources

    async def find_by_query(self, query, media_type=None):
        return list(self.sources), []


async def one_request(sources, media_type: MediaType, ticker_interval: float):
    service = StremioCatalogsService(
        torrent_files_service=SimpleNamespace(),  # type: ignore[arg-type]
        torrent_source_provider_service=StubProvider(sources),  # type: ignore[arg-type]
        isolated_torrent_files_service=SimpleNamespace(),  # type: ignore[arg-type]
    )
    stop = False
    max_gap = 0.0

    async def ticker():
        nonlocal max_gap
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(ticker_interval)
            now = time.perf_counter()
            max_gap = max(max_gap, now - last)
            last = now

    tick = asyncio.create_task(ticker()) if ticker_interval > 0 else None
    await asyncio.sleep(0.005)
    max_gap = 0.0
    t0 = time.perf_counter()
    response = await service.get_catalog(media_type, "search", ParsedExtra(search="Title"))
    wall = time.perf_counter() - t0
    await asyncio.sleep(0.003)
    stop = True
    if tick is not None:
        await tick
    return wall, max_gap, [m.model_dump(mode="json") for m in response.metas]


async def run(args) -> dict:
    cases = {
        "movie": (stream_bench.movie_sources(args.torrents), MediaType.MOVIE),
        "series": (stream_bench.series_sources(args.torrents), MediaType.SERIES),
        "anime": (stream_bench.anime_sources(max(1, args.torrents // 3)), MediaType.SERIES),
    }
    results, fingerprints = {}, {}
    for name, (sources, media_type) in cases.items():
        if args.cases and name not in args.cases:
            continue
        await one_request(sources[:3], media_type, args.ticker_interval)  # import/compile warm-up
        for mode in ("cold", "warm"):
            samples = []
            for _ in range(args.reps):
                if mode == "cold":
                    stream_bench.clear_name_caches()
                wall, gap, metas = await one_request(sources, media_type, args.ticker_interval)
                samples.append((wall, gap, len(metas)))
                fingerprints[f"{name}/{mode}"] = metas
            walls, gaps = [s[0] for s in samples], [s[1] for s in samples]
            r = results[f"{name}/{mode}"] = {
                "torrents": len(sources),
                "metas": samples[0][2],
                "wall_ms_median": round(1000 * statistics.median(walls), 1),
                "wall_ms_min": round(1000 * min(walls), 1),
                "wall_ms_max": round(1000 * max(walls), 1),
                "loop_stall_ms_median": round(1000 * statistics.median(gaps), 1),
                "loop_stall_ms_max": round(1000 * max(gaps), 1),
            }
            print(f"{name + '/' + mode:14} torrents={r['torrents']:4} metas={r['metas']:4} "
                  f"wall={r['wall_ms_median']:7.1f} ms (min {r['wall_ms_min']:.1f}) "
                  f"stall={r['loop_stall_ms_median']:7.1f} ms (max {r['loop_stall_ms_max']:.1f})")
    digests = {case: hashlib.sha256(json.dumps(fp, sort_keys=True, default=str).encode()).hexdigest()
               for case, fp in fingerprints.items()}
    return {"torrents": args.torrents, "reps": args.reps, "ticker_interval_s": args.ticker_interval,
            "python": sys.version.split()[0], "platform": sys.platform, "results": results,
            "fingerprint_sha256": digests}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--torrents", type=int, default=300, help="movie/series torrents; anime gets a third")
    parser.add_argument("--reps", type=int, default=7)
    parser.add_argument("--cases", nargs="*", choices=["movie", "series", "anime"])
    parser.add_argument("--ticker-interval", type=float, default=0.001, help="seconds; 0 disables the loop ticker")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    report = asyncio.run(run(args))
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
