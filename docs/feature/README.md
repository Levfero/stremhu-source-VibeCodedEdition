---
doc_id: "feature-readme"
title: "Feature-katalógus"
kind: "navigation"
status: "navigation"
audience: ["developer", "ai-agent"]
tags: ["feature", "catalog", "reference"]
source_commit: null
baseline: null
verification: "structure-only"
structure_reviewed: "2026-11-03"
related_docs: ["docs/AI-INDEX.md", "docs/templates/feature.md"]
source_paths: []
---

# Feature-katalógus

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Navigációs oldal; a hivatkozott dokumentum státusza és forráscommitja külön ellenőrizendő.

**Kapcsolódó:** [AI-INDEX.md](../AI-INDEX.md) · [feature.md](../templates/feature.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Funkciók és kanonikus dokumentumok](#doc-funkciok-es-kanonikus-dokumentumok)
- [Történeti munkák és azonosítók](#doc-torteneti-munkak-es-azonositok)
- [Új feature dokumentálása](#doc-uj-feature-dokumentalasa)

</details>

<!-- doc-nav:end -->

A dokumentumok az egyes funkciók eredetét és technikai összefüggéseit mutatják. A régebbi feature-referenciák nem kaptak most új működési/tesztigazolást. A jelenlegi implementációt a mellettük megjelölt forrásból ellenőrizd.

<!-- doc-anchor:doc-funkciok-es-kanonikus-dokumentumok -->
<a id="doc-funkciok-es-kanonikus-dokumentumok"></a>
## Funkciók és kanonikus dokumentumok

| Téma | Kanonikus dokumentum | Kulcsfogalmak | Forrás belépési pont |
|---|---|---|---|
| Anime és többféle médiaazonosító | [Anime / TVDB / Kitsu](anime-tvdb-kitsu-support.md) | IMDb, TVDB, Kitsu, MAL, abszolút epizódszám, alias, resolver | [tvdb_resolver.py](../../server/app/modules/stremio/tvdb_resolver.py), [stream_file_resolver.py](../../server/app/modules/torrent_streams/utils/stream_file_resolver.py) |
| Címkeresés, TMDB és több-trackeres találatok | [Search / filter / TMDB / TVDB](search-filter-tmdb-tvdb.md) | fallback, dedup, info_hash, seeders, évadcsomag | [torrent_streams/service.py](../../server/app/modules/torrent_streams/service.py), [indexers/service.py](../../server/app/modules/indexers/service.py) |
| Katalógus és meta | [Stremio catalog search](stremio-catalog-search.md) | catalog, meta, movie, series, névkeresés | [catalogs_service.py](../../server/app/modules/stremio/catalogs_service.py) |
| Külső torrentfelirat | [Torrent subtitles](torrent-subtitles.md) | SRT, ASS, SSA, VTT, active playback, fallback, Range, feliratforrás jelölése (`Mellékelt` / `Másik forrásból`) | [stream/router.py](../../server/app/modules/stream/router.py), [subtitles.py](../../server/app/modules/stream/utils/subtitles.py) |
| Hangsáv- és feliratattribútum | [Audio/subtitle detection](audio-subtitle-detection.md) | Tech Info, NFO, MediaInfo, japán hangsáv, magyar felirat | [tech_info_parser.py](../../server/app/modules/media_attributes/tech_info_parser.py) |
| Stabilitás és biztonsági audit | [Branch-összefoglaló](stability-and-optimization.md) → [munkacsomag](stability-and-optimization/README.md) | CR01–CR19, auth, TLS, cache, WAL, cancellation | Implementálva, a `main`-ben (#9); nyitott: CR09 natív klienspróba; [aktuális végrehajtás](stability-and-optimization.md#execution-status) |
| Torrent-VPN (Proton WireGuard) | [Branch-összefoglaló](vpn-integration.md) → [dokumentumtérkép](vpn-integration/README.md) → [terv](vpn-integration/implementation-plan.md); felhasználói útmutató: [VPN-beállítás](../vpn-beallitas.md) | wireproxy, SOCKS5, kill switch, hálózati szabály, G1–G6 kapuk | [vpn/](../../server/app/modules/vpn/), [network_policy.py](../../server/app/modules/relay/network_policy.py); beolvasztva a `main`-be (#17, 2026-11-28) |
| Streamgyorsítás | [Branch-összefoglaló](stream-performance.md) → [munkacsomag](stream-performance/README.md) | SP01–SP10, előtöltési ablak, TTFB, tracker-időkorlát, Tech Info, trackercache | Kész, mért kapukkal, beolvasztva a `main`-be (#11, 2026-11-11); [végrehajtási állapot](stream-performance.md#execution-status) |
| Admin naplónéző és diagnosztika | [Feature-referencia](admin-log-viewer.md) | napló, log, diagnosztika, akadásfigyelő, event loop, GC-szünet, admin | [log_buffer.py](../../server/app/common/log_buffer.py), [loop_diagnostics.py](../../server/app/common/loop_diagnostics.py), [diagnostics/](../../server/app/modules/diagnostics/); beolvasztva a `main`-be (`b5fdeefa`, #31) |
| Main teljesítményaudit | [Audit és branch-referencia](main-audit.md) | PA01–PA11, event loop, kooperatív streamlista-feloldás, `SeriesParser` eredménytár, N+1, `StreamProfile` (a megosztott lekérés Session nélkül), kooperatív katalóguskeresés | [async_utils.py](../../server/app/common/async_utils.py), [torrent_streams/service.py](../../server/app/modules/torrent_streams/service.py), [torrent_streams/profile.py](../../server/app/modules/torrent_streams/profile.py), [stremio/catalogs_service.py](../../server/app/modules/stremio/catalogs_service.py); PA01–PA06, PA09 (#38) és PA10 (#28) a `main`-ben |
| Legutóbb használt forrás | [Feature-referencia](last-used-torrent.md) | legutóbb használt, last-used, `playback_histories`, streamlista sorrend, évadcsomag, cache-invalidálás | [playback_histories/repository.py](../../server/app/modules/playback_histories/repository.py), [torrent_streams/service.py](../../server/app/modules/torrent_streams/service.py), [stremio/schemas.py](../../server/app/modules/stremio/schemas.py); beolvasztva a `main`-be (`36837493`, #34) |
| P1/P5/P6/P10 optimalizációk | [Feature-referencia](p1-p5-p6-p10.md) | `torrent_bytes` defer, `create_many_snapshots`, statikus Cache-Control, lodash-mentes bundle, `total_size` cache | [torrent_files/isolated_service.py](../../server/app/modules/torrent_files/isolated_service.py), [common/spa_static_files.py](../../server/app/common/spa_static_files.py), [relay/schemas.py](../../server/app/modules/relay/schemas.py), [shared/lib/text.ts](../../client/src/shared/lib/text.ts); beolvasztva a `main`-be (`8ebef10a`, #37) |
| PA09 — lusta tokenaláírás és O(1) videó-ellenőrzés | [Feature-referencia](pa09-lazy-token-is-video.md) | lusta tokenaláírás, `ensure_urls`, `copy_play_url_from`, `StreamSignSpec`, `has_video_extension`, `VIDEO_EXTENSIONS` | [torrent_streams/schemas.py](../../server/app/modules/torrent_streams/schemas.py), [torrent_streams/service.py](../../server/app/modules/torrent_streams/service.py), [common/torrent_info.py](../../server/app/common/torrent_info.py), [relay/entities.py](../../server/app/modules/relay/entities.py); beolvasztva a `main`-be (`f5e49b16`, #38) |
| Következő-epizód előtöltés (azonos torrent) | [Feature-referencia](next-episode-prefetch.md) | next-episode prefetch, head-only, H&R, G0 priority restore, `playback_id` nyomkövetés, 30 s grace, TODO-03, TODO-05 | [relay/entities.py](../../server/app/modules/relay/entities.py), [torrent_streams/utils/next_episode_resolver.py](../../server/app/modules/torrent_streams/utils/next_episode_resolver.py), [stream/router.py](../../server/app/modules/stream/router.py); a `main`-ben aktív (#39, default-on #41, 30 s ablak + TODO-03/05 #43; `NEXT_EPISODE_PREFETCH=false` kikapcsolja) |
| Relay seed-retention (TODO-01) | [Feature-referencia](relay-seed-retention.md) | `is_finished` seed-dobás, `connect_candidates == 0`, `close_redundant_connections`, `seeding_outgoing_connections`, fastresume-újratöltés | [relay/service.py](../../server/app/modules/relay/service.py), [stream/service.py](../../server/app/modules/stream/service.py), [config.py](../../server/app/config.py); a `main`-ben aktív (#40, default-on #41; `RELAY_PEER_RETENTION=false` kikapcsolja) |
| Audit-javítások (HH-1, HH-2, HH-4) | [Feature-referencia](audit-high-impact.md) | 401 interceptor, single-flight átirányítás, NaN/tartomány-védelem, X-Request-ID, RequestIDLogFilter | [source-client-instance.ts](../../client/src/shared/lib/source/source-client-instance.ts), [logger.py](../../server/app/common/logger.py), [main.py](../../server/app/main.py); beolvasztva a `main`-be (`4ed3174d`, #46) |
| Audit-javítások (HH-3, BM-5, CL-09, TO-8) | [Feature-referencia](audit-hh3-bm5-cl09-to8.md) | users perzisztencia, `regenerate_api_key`, header-normalizálás, CSRF-döntés, SameSite, scheduler-tesztek | [users/service.py](../../server/app/modules/users/service.py), [stream/router.py](../../server/app/modules/stream/router.py), [main.py](../../server/app/main.py), [scheduler.py](../../server/app/scheduler.py); beolvasztva a `main`-be (`140844ff`, #48) |
| Igazolt audithibák javítása | [Feature-referencia](audit-confirmed-bugs.md) | teljes letöltés átállítása, BitHUmen H&R, kijelentkezés, évtartomány, utolsó admin, M1, M2, M4, M6, M8, M13, M30, H2, H3, H6 | [indexers/service.py](../../server/app/modules/indexers/service.py), [users/service.py](../../server/app/modules/users/service.py), [logout.tsx](../../client/src/routes/logout.tsx) |

<!-- doc-anchor:doc-torteneti-munkak-es-azonositok -->
<a id="doc-torteneti-munkak-es-azonositok"></a>
## Történeti munkák és azonosítók

- **M01–M18:** [archív eredeti terv](stability-and-optimization/archive/m01-m18-implementation-plan.md) és [2026-10-30-i állapotjelentés](implementation-progress.md). A dokumentumokban rögzített eredmények történetiek; nem az aktuális HEAD tesztjegyzőkönyvei.
- **CR01–CR19:** [független audit](stability-and-optimization/audit.md) és [részletes terv](stability-and-optimization/implementation-plan.md). A terv minden tételt újraértékel, és egyes változtatásokat mérési kapu mögé tesz.

<!-- doc-anchor:doc-uj-feature-dokumentalasa -->
<a id="doc-uj-feature-dokumentalasa"></a>
## Új feature dokumentálása

A [feature-sablon](../templates/feature.md) használható. A cél, modulok, invariánsok, diffbaseline, hibautak és ellenőrzési bizonyíték kapjon helyet; nagyobb munkához alárendelt audit/terv külön fájlban tartható. A meglévő névkonvenciót és bejövő linkeket őrizd meg.
