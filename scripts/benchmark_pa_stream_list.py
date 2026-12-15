"""Stream-list resolution benchmark (main audit, PA01–PA04): Stremio stream request end to end, offline.

Run from ``server/`` (it imports ``app`` and ``tests/helpers.py``)::

    .venv/Scripts/python.exe ../scripts/benchmark_pa_stream_list.py --json out.json

Inside an image (``tests/`` is not in the image; mount the helper and this script)::

    docker run --rm --network none --cpus 2 --memory 2g -e HOST_IP=10.255.255.1 \
      -v <scripts>:/bench:ro -v <out>:/out -v <server/tests/helpers.py>:/app/tests/helpers.py:ro \
      --entrypoint python <image> /bench/benchmark_pa_stream_list.py --json /out/result.json

What one sample is: one IMDb stream request after the cache check, i.e. the stream-profile read
(``TorrentStreamsService.read_stream_profile`` in a worker thread, PA05/PA06; on older code there
is none and the user's relationships load lazily later) plus ``StremioService._get_streams_uncached``,
with
- a throwaway SQLite DB: default preferences and attributes, one user with a full preference
  order and two exclusions (so filtering and sorting do their real DB reads);
- stubbed tracker, relay, settings and TVDB resolver (no network, no live tracker);
- synthetic sources: 300 movie torrents (4 files), 300 series packs (11 episodes, 11 subtitles,
  sample, nfo), 100 anime batches (100 files); names are unique per torrent.

Cases: ``cold`` (name caches cleared) and ``next_episode`` (caches cleared, then the previous
episode is requested once, not sampled). Per request: wall time, the longest event-loop gap seen
by a ticker coroutine (``--ticker-interval``; 0 disables it), the SQL statement count on the
request session and the GC collections. The JSON also holds an output fingerprint per case
(stream token payload without the random playback id, name, description, behaviour hints,
subtitles without URL; SHA-256, the full list with ``--full-fingerprints``) to prove that a
change keeps the result identical. No secrets: the
signing value below is a throwaway constant for decoding the benchmark's own tokens.
"""

import argparse
import asyncio
import gc
import hashlib
import importlib
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("HOST_IP", "10.255.255.1")
os.environ["STREMHU_LOAD_DOTENV"] = "false"
os.environ["SESSION_SECRET"] = "benchmark-only-throwaway-signing-value-0123456789"
sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
# Every ORM model must be registered before the test helper builds seed models.
importlib.import_module("app.main")

from helpers import create_torrent_source  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.common.async_utils import owned_to_thread  # noqa: E402
from app.common.database import Base  # noqa: E402
from app.modules.attribute_exclusions.models import AttributeExclusionModel  # noqa: E402
from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES  # noqa: E402
from app.modules.preference_definitions.models import (  # noqa: E402
    PreferenceDefinitionAttributeModel,
    PreferenceDefinitionModel,
)
from app.modules.preferences.dependencies import create_preferences_service  # noqa: E402
from app.modules.preferences.seeds import DEFAULT_PREFERENCES  # noqa: E402
from app.modules.roles.models import RoleModel  # noqa: E402
from app.modules.stream.utils.stream_token import parse_stream_token  # noqa: E402
from app.modules.stremio.schemas import ImdbStreamId  # noqa: E402
from app.modules.stremio.service import StremioService  # noqa: E402
from app.modules.torrent_streams.schemas import SeriesInfo  # noqa: E402
from app.modules.torrent_streams.service import TorrentStreamsService  # noqa: E402
from app.modules.user_preference_definitions.models import UserPreferenceDefinitionModel  # noqa: E402
from app.modules.users.models import UserModel  # noqa: E402

QUALITIES = ["2160p.WEB-DL.DDP5.1.Atmos.HDR.DV.H.265", "1080p.BluRay.REMUX.TrueHD.Atmos.7.1.AVC",
             "1080p.WEB-DL.DD5.1.H.264", "720p.HDTV.x264", "2160p.UHD.BluRay.x265.10bit.HDR.DTS-HD.MA.7.1",
             "1080p.AMZN.WEB-DL.DDP5.1.H.264"]
LANGS = ["HUN", "HUN.ENG", "ENG"]
API_KEY = "0" * 32
# The same script measures the code before and after the stream-profile change (PA05/PA06).
HAS_STREAM_PROFILE = hasattr(TorrentStreamsService, "read_stream_profile")


def series_sources(count: int):
    rnd = random.Random(7)
    out = []
    for i in range(count):
        q, lang = rnd.choice(QUALITIES), rnd.choice(LANGS)
        files = [f"Show.Name.S02E{e:02d}.{q}.{lang}-GRP{i}.mkv" for e in range(1, 12)]
        files += [f"Subs/Show.Name.S02E{e:02d}.hun.srt" for e in range(1, 12)] + ["sample.mkv", "info.nfo"]
        out.append(create_torrent_source("ncore", "nCore", f"s{i}", f"Show.Name.S02.{q}.{lang}-GRP{i}",
                                         files=files, seeders=rnd.randint(0, 300)))
    return out


def anime_sources(count: int):
    rnd = random.Random(8)
    out = []
    for i in range(count):
        files = [f"[Group{i}] Anime Title - {e:03d} [1080p].mkv" for e in range(1, 101)]
        out.append(create_torrent_source("bithumen", "Bithumen", f"a{i}", f"[Group{i}] Anime Title (2019) [Batch] [1080p] [HEVC]",
                                         files=files, seeders=rnd.randint(0, 50)))
    return out


def movie_sources(count: int):
    rnd = random.Random(9)
    out = []
    for i in range(count):
        q, lang = rnd.choice(QUALITIES), rnd.choice(LANGS)
        name = f"Movie.Title.2023.{q}.{lang}-GRP{i}"
        files = [f"{name}.mkv", "sample.mkv", f"{name}.nfo", "Subs/hun.srt"]
        out.append(create_torrent_source("ncore", "nCore", f"m{i}", name, files=files, seeders=rnd.randint(0, 900)))
    return out


def build_db(path: Path, cut: bool = False):
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for pref in DEFAULT_PREFERENCES:
            db.merge(pref)
        for attr in DEFAULT_ATTRIBUTES:
            db.merge(attr)
        db.add(RoleModel(id="user", name="user"))
        db.flush()
        user = UserModel(username="bench", api_key=API_KEY, role_id="user")
        user.id = "bench-user"
        # PA09/a gate: a vágás-igényes módban a smart filter be van kapcsolva, és egy
        # a szintetikus minőségekhez illő kizárás valós streameket vág a formázás előtt.
        if cut:
            user.enable_smart_filter = True
        db.add(user)
        db.flush()
        for order, pref in enumerate(DEFAULT_PREFERENCES):
            attrs = [a for a in DEFAULT_ATTRIBUTES if a.preference_id == pref.id]
            if not attrs:
                continue
            definition = PreferenceDefinitionModel(preference_id=pref.id)
            db.add(definition)
            db.flush()
            for a_order, a in enumerate(attrs):
                db.add(PreferenceDefinitionAttributeModel(definition_id=definition.id, attribute_id=a.id, order=a_order))
            db.add(UserPreferenceDefinitionModel(user_id=user.id, definition_id=definition.id, order=order))
        excluded = [a.id for a in DEFAULT_ATTRIBUTES if a.id in ("cam", "ts", "telesync", "sd")][:2]
        if cut and any(a.id == "720p" for a in DEFAULT_ATTRIBUTES):
            excluded.append("720p")
        for a_id in excluded:
            db.add(AttributeExclusionModel(user_id=user.id, attribute_id=a_id))
        db.commit()
    return engine


class StubProvider:
    def __init__(self, sources):
        self.sources = sources

    async def find_by_imdb_id(self, imdb_id, allow_stale=True):
        return list(self.sources), []

    async def find_by_query(self, q):
        return [], []


class StubTvdb:
    async def get_episode_mappings(self, imdb_id, season, episode):
        return [], []

    async def get_alternate_imdb_ids(self, imdb_id, is_series, allow_dynamic_search):
        return None

    async def get_title_by_imdb(self, imdb_id, is_series):
        return None


STUB_TORRENTS = SimpleNamespace(is_file_downloaded=lambda **_: False)
STUB_SETTINGS = SimpleNamespace(get_app_url=lambda: "https://example.invalid")


def clear_name_caches() -> None:
    import app.modules.media_attributes.parser as parser
    import app.modules.torrent_streams.utils.resolver_helpers as helpers
    import app.modules.torrent_streams.utils.series_parser as series_parser

    for module in (parser, helpers, series_parser):
        for obj in vars(module).values():
            clear = getattr(obj, "cache_clear", None)
            if callable(clear):
                clear()


def token_payload(url: str) -> dict:
    payload = parse_stream_token(url.rsplit("/", 1)[1]).model_dump(mode="json")
    payload.pop("playback_id")
    return payload


async def one_request(engine, sources, series, ticker_interval: float):
    stmts = 0

    def count(*_args, **_kwargs):
        nonlocal stmts
        stmts += 1

    with Session(engine) as db:
        conn = db.connection()
        event.listen(conn, "before_cursor_execute", count)
        user = db.query(UserModel).filter(UserModel.api_key == API_KEY).one()
        stmts = 0
        service = TorrentStreamsService(
            db=db, torrent_source_provider_service=StubProvider(sources), torrents_service=STUB_TORRENTS,
            settings_service=STUB_SETTINGS, preferences_service=create_preferences_service(db),
            indexer_definitions_service=None,
        )
        stremio_service = StremioService(torrent_streams_service=service, settings_service=STUB_SETTINGS,
                                         tvdb_resolver_service=StubTvdb())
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
        gc_before = sum(s["collections"] for s in gc.get_stats())
        t0 = time.perf_counter()
        stream_id = ImdbStreamId(imdb_id="tt0000001", series_info=series)
        if HAS_STREAM_PROFILE:
            profile = await owned_to_thread(service.read_stream_profile, user)
            streams = await stremio_service._get_streams_uncached(profile, stream_id)
        else:  # before PA05/PA06: the ORM user goes in, relationships load lazily on the loop
            streams = await stremio_service._get_streams_uncached(user, stream_id)
        wall = time.perf_counter() - t0
        gc_count = sum(s["collections"] for s in gc.get_stats()) - gc_before
        await asyncio.sleep(0.003)
        stop = True
        if tick is not None:
            await tick
        event.remove(conn, "before_cursor_execute", count)
        fingerprint = [
            [token_payload(s.url) if s.url else None, s.name, s.description,
             s.behavior_hints.model_dump() if s.behavior_hints else None,
             [[sub.model_dump(exclude={"url"}), token_payload(sub.url.rsplit("/", 1)[0])] for sub in (s.subtitles or [])]]
            for s in streams
        ]
        return wall, max_gap, stmts, len(streams), gc_count, fingerprint


async def run(args) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="stremhu-pa-bench-"))
    engine = build_db(tmp / "bench.db", cut=args.cut)
    cases = {
        "movie": (movie_sources(args.torrents), lambda ep: None),
        "series": (series_sources(args.torrents), lambda ep: SeriesInfo(season=2, episode=ep)),
        "anime": (anime_sources(max(1, args.torrents // 3)), lambda ep: SeriesInfo(season=1, episode=50 + ep)),
    }
    results, fingerprints = {}, {}
    for name, (sources, mk_series) in cases.items():
        if args.cases and name not in args.cases:
            continue
        await one_request(engine, sources[:3], mk_series(1), args.ticker_interval)  # import/compile warm-up
        for mode in ("cold", "next_episode"):
            samples = []
            for _ in range(args.reps):
                clear_name_caches()
                if mode == "next_episode":
                    await one_request(engine, sources, mk_series(5), args.ticker_interval)  # previous episode
                wall, gap, stmts, n_streams, gc_count, fingerprint = await one_request(
                    engine, sources, mk_series(6), args.ticker_interval)
                samples.append((wall, gap, stmts, n_streams, gc_count))
                fingerprints[f"{name}/{mode}"] = fingerprint
            walls, gaps = [s[0] for s in samples], [s[1] for s in samples]
            r = results[f"{name}/{mode}"] = {
                "torrents": len(sources),
                "streams": samples[0][3],
                "wall_ms_median": round(1000 * statistics.median(walls), 1),
                "wall_ms_min": round(1000 * min(walls), 1),
                "wall_ms_max": round(1000 * max(walls), 1),
                "loop_stall_ms_median": round(1000 * statistics.median(gaps), 1),
                "loop_stall_ms_max": round(1000 * max(gaps), 1),
                "sql_statements": sorted({s[2] for s in samples}),
                "gc_collections_max": max(s[4] for s in samples),
            }
            print(f"{name + '/' + mode:20} torrents={r['torrents']:4} streams={r['streams']:4} "
                  f"wall={r['wall_ms_median']:7.1f} ms (min {r['wall_ms_min']:.1f}) "
                  f"stall={r['loop_stall_ms_median']:7.1f} ms (max {r['loop_stall_ms_max']:.1f}) sql={r['sql_statements']}")
    engine.dispose()
    digests = {case: hashlib.sha256(json.dumps(fp, sort_keys=True, default=str).encode()).hexdigest()
               for case, fp in fingerprints.items()}
    report = {"torrents": args.torrents, "reps": args.reps, "ticker_interval_s": args.ticker_interval,
              "stream_profile": HAS_STREAM_PROFILE, "cut": args.cut,
              "python": sys.version.split()[0], "platform": sys.platform, "results": results,
              "fingerprint_sha256": digests}
    if args.full_fingerprints:
        report["fingerprints"] = fingerprints
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--torrents", type=int, default=300, help="movie/series torrents; anime gets a third")
    parser.add_argument("--reps", type=int, default=7)
    parser.add_argument("--cases", nargs="*", choices=["movie", "series", "anime"])
    parser.add_argument("--cut", action="store_true",
                        help="PA09/a gate: smart filter be + 720p kizárás, hogy streamek tényleg vagjanak")
    parser.add_argument("--ticker-interval", type=float, default=0.001, help="seconds; 0 disables the loop ticker")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--full-fingerprints", action="store_true", help="also store the full output fingerprints")
    args = parser.parse_args()
    report = asyncio.run(run(args))
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
