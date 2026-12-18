---
doc_id: "feature-last-used-torrent"
title: "Legutóbb használt forrás előresorolása és jelölése"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["stremio", "kodi", "stream-sorting", "playback-history", "cache-invalidation", "last-used"]
source_commit: null
baseline: "main@10b79200 (PR); s4pp1/stremhu-source@8c99c7d (feature origin)"
verification: "backend Ruff (All checks passed!), basedpyright (0 errors, 0 warnings, 0 notes), full pytest (975 passed / 64 snapshots, including 15 new tests in test_last_used_torrent.py with SQLite EXPLAIN QUERY PLAN check); no DB migration, no frontend changes; live Stremio/Nuvio client not tested; 2026-12-14"
structure_reviewed: "2026-12-14"
related_docs: ["docs/feature/downloaded-marker.md", "docs/AI-INDEX.md", "README.md"]
source_paths: ["server/app/config.py", "server/app/scheduler.py", "server/app/modules/playback_histories/repository.py", "server/app/modules/playback_histories/service.py", "server/app/modules/playback_histories/background_tasks.py", "server/app/modules/torrent_streams/schemas.py", "server/app/modules/torrent_streams/service.py", "server/app/modules/torrent_streams/dependencies.py", "server/app/modules/stremio/schemas.py", "server/tests/test_last_used_torrent.py"]
---

# Legutóbb használt forrás előresorolása és jelölése

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Beolvasztva a `main`-be (`36837493`, #34, 2026-12-14); eredeti ág: `feature/last-used-torrent` (`main@10b79200` felett).

**Kapcsolódó:** [Letöltött jelölő](downloaded-marker.md) · [Fő README](../../README.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél](#doc-cel)
- [Diffmátrix](#doc-diffmatrix)
- [Működés](#doc-mukodes)
- [Érintett modulok és kritikus invariánsok](#doc-invariansok)
- [Tesztbizonyíték](#doc-tesztek)
- [Korlátok](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél

A meglévő `⚡ Letöltve` jelölő szándékosan csak a 100%-ban kész fájlt (vagy seedelő torrentet) teszi előre. Ha egy felhasználó félbehagy egy még nem teljesen letöltött filmet, vagy egy sorozat évadcsomagjából elindította az 1. részt és most a 2. részt nyitja meg, a korábban választott torrent nem volt megkülönböztetve a forráslistában.

A funkció külön kapcsoló és adatbázis-migráció nélkül, alapértelmezettként:
1. a felhasználó által legutóbb elindított torrentet a lista elejére teszi (de a 100%-ban letöltött példányok mindig előtte maradnak);
2. még félkész állapotban **`🕒 Legutóbb használt`** jelölést ad neki, 100%-os elkészüléskor pedig marad a **`⚡ Letöltve`** jelölés;
3. torrent-szinten (`(indexer_id, torrent_id)`) egyeztet, így sorozat-évadcsomag következő epizódjánál is felismeri a korábban elindított torrentet.

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Diffmátrix

| Terület | Upstream `@8c99c7d` | `main@10b79200` | `feature/last-used-torrent` |
|---|---|---|---|
| Letöltött forrás sorrendje | mindig előre (torrentszintű) | fájlszintű `⚡ Letöltve` előre (kikapcsolható) | változatlanul 1. hely; több letöltött között a legutóbb használt az első |
| Félkész, legutóbb használt torrent | nincs | nincs | közvetlenül a 100%-ban letöltöttek után, minden más preferencia és seeder előtt |
| Jelölés a streamlistán | `⭐` | `⚡ Letöltve` / `⚡ Helyben tárolva` | kész: `⚡ Letöltve`; félkész legutóbbi: `🕒 Legutóbb használt` + `🕒 Legutóbb használt forrás` |
| Sorozat-évadcsomag (E01 → E02) | nincs | csak kész epizód kap `⚡ Letöltve`-t | ugyanaz a `(indexer_id, torrent_id)` évadcsomag E02-nél is legutóbb használt |
| Stream-cache invalidálás lejátszáskor | nincs | 60 s TTL (nem érvénytelenedett lejátszásra) | új `playback_history` commitja / törlése érvényteleníti a tulajdonos felhasználó stream-cache-ét |
| Előzmény-megőrzés (`playback_histories`) | korlátlan | korlátlan | napi tisztítás 03:30-kor 180 nap felett (`PLAYBACK_HISTORY_RETENTION_DAYS`, `0` kikapcsolja); aktív streamek és hosszabb `keep_seed_seconds` védettek |
| DB-migráció / új beállítás | – | – | nincs DB-migráció és nincs UI-kapcsoló; opcionális `PLAYBACK_HISTORY_RETENTION_DAYS` környezeti változó |

<!-- doc-anchor:doc-mukodes -->
<a id="doc-mukodes"></a>
## Működés

```mermaid
flowchart TD
    REQ["Stremio / Kodi streamlekérés"] --> CACHE{"Stream-cache 60 s"}
    CACHE -- "találat" --> OUT["Válasz"]
    CACHE -- "nincs" --> FILTER["_filter_torrent_streams"]
    FILTER --> LOOKUP["_find_last_used_torrent<br/>owned_to_thread + shared_read_session"]
    LOOKUP --> SORT["_sort_torrent_streams<br/>0: kész+legutóbbi · 1: kész · 2: legutóbbi · 3: többi"]
    SORT --> DEDUP["_deduplicate_torrent_streams<br/>is_last_used és forrás átörökítése"]
    DEDUP --> SMART["Smart Filter / csoportosítás"]
    SMART --> RENDER{"StremioStream formázás"}
    RENDER -- "kész és Letöltve be" --> DL["⚡ Letöltve"]
    RENDER -- "legutóbbi és nincs ⚡ Letöltve" --> LU["🕒 Legutóbb használt"]
    RENDER -- "egyéb" --> PLAIN["Normál sor"]
    DL & LU & PLAIN --> OUT

    PLAY["Lejátszás indul"] --> HIST["PlaybackHistoryRepository.get_or_create"]
    HIST -- "új sor commit" --> INV["mark_stream_cache_dirty(user_id)<br/>→ invalidate_stream_cache(user_id)"]
    HIST -- "meglévő playback_id (Range/HEAD)" --> NOOP["Nincs invalidálás"]
```

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Érintett modulok és kritikus invariánsok

| Fájl | Szerep |
|---|---|
| `server/app/config.py` | `playback_history_retention_days` (alapérték `180`, `0` = kikapcsolva) |
| `server/app/scheduler.py` | napi 03:30-as `playback_histories_cleanup` feladat regisztrációja |
| `server/app/modules/playback_histories/repository.py` | `find_latest_torrent_for_user` (indexerenként csoportosítva, 400-as kötegekben, közvetlenül a kétoszlopos `ix_playback_history_indexer_torrent` indexszel); `delete_older_than`; `mark_stream_cache_dirty` csak tényleges beszúrás/törlés esetén |
| `server/app/modules/playback_histories/service.py` | `cleanup_expired` (effektív határ = `max(retention_days, max_keep_seed_seconds)`) |
| `server/app/modules/playback_histories/background_tasks.py` | `run_playback_histories_retention_cleanup` (aktív lejátszások és seedidők védelme) |
| `server/app/modules/torrent_streams/schemas.py` | `TorrentStream.is_last_used: bool = False` |
| `server/app/modules/torrent_streams/service.py` | `_find_last_used_torrent` (`owned_to_thread`), 4 szintű `relay_rank` a `_sort_torrent_streams`-ben, `is_last_used` forráskonzisztens örökítése a `_deduplicate_torrent_streams`-ben |
| `server/app/modules/torrent_streams/dependencies.py` | `find_latest_played_torrent` bekötése `shared_read_session()`-nel |
| `server/app/modules/stremio/schemas.py` | `LAST_USED_MARKER` / `LAST_USED_BANNER` megjelenítése a `from_imdb_torrent_stream`-ben |

**Kritikus invariánsok:**
- **100%-os elsőbbség és jelölés:** bekapcsolt `enable_downloaded_marker` esetén a 100%-ban letöltött források mindig a félkész legutóbb használt előtt maradnak; ha a legutóbb használt fájl maga is 100%-ban elkészült, `⚡ Letöltve` jelenik meg (soha nincs dupla jelvény).
- **Felhasználó-izoláció és egyetlen nyertes:** a lekérdezés `user_id`-ra szűr, és a jelöltek közül csak a legfrissebb (`created_at DESC, playback_id DESC`) 1 torrent kap jelölést.
- **PA06 / event loop védelem:** a `find_latest_played_torrent` nem a kérés Sessionjét használja, hanem `owned_to_thread` alatt `shared_read_session()`-ben fut; lekérdezési hiba esetén biztonságosan `None`-ra degradál.
- **CR12 / SP03 cache-szerződés:** a `mark_stream_cache_dirty` csak a tényleges DB-commit után üríti az adott felhasználó stream-cache-ét; ismételt Range/HEAD kéréseknél (meglévő `playback_id` vagy savepoint `IntegrityError`) nem érvénytelenít.
- **`behavior_hints` változatlan:** a `filename`, `binge_group` és `video_size` nem változik, így a felirat-párosítás és a lejátszói folytatás változatlan marad.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztbizonyíték

- **Új viselkedési tesztek:** `server/tests/test_last_used_torrent.py` (15 teszt):
  - félkész legutóbb használt előresorolása preferenciák és seederek elé;
  - 100%-os letöltött elsőbbsége a félkész legutóbbi előtt;
  - 100%-osra elkészült legutóbbi első helye más letöltöttek előtt, kizárólag `⚡ Letöltve` jelöléssel;
  - `🕒 Legutóbb használt` formázás változatlan `behavior_hints`-szel;
  - kikapcsolt `enable_downloaded_marker` melletti viselkedés;
  - több-trackeres deduplikáció és forrásörökítés;
  - `PlaybackHistoryRepository.find_latest_torrent_for_user`: legfrissebb választás, felhasználó-izoláció, 400 feletti kötegelés több indexeren, valamint SQLite `EXPLAIN QUERY PLAN` ellenőrzés az `ix_playback_history_indexer_torrent (indexer_id=? AND torrent_id=?)` kompozit indexre;
  - sorozat-évadcsomag E01 → E02 átvitel és Smart Filter (`limit=1`) túlélés;
  - lookup-hiba melletti kegyes degradáció;
  - commit utáni, felhasználó-szintű stream-cache invalidálás új beszúráskor és törléskor, ismételt `playback_id`-nál invalidálás nélkül;
  - végpont-szintű `StremioService.get_streams` frissülés azonnali lejátszás-rögzítés után;
  - 180 napos automatikus előzménytakarítás: lejárat feletti törlés, aktív lejátszás védelme, `0` törölt sornál nincs felesleges cache-ürítés, hosszabb `keep_seed_seconds` védelme, `PLAYBACK_HISTORY_RETENTION_DAYS=0` kikapcsolás, és `playback_histories_cleanup` scheduler-regisztráció.
- **Teljes backend ellenőrzés (2026-12-14, `HOST_IP=192.0.2.1`):**
  - `ruff check .`: `All checks passed!`
  - `basedpyright`: `0 errors, 0 warnings, 0 notes`
  - `pytest tests`: **975 passed / 64 snapshots passed**

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- **SP03 háttérírás időzítése:** alapértelmezett `PLAYBACK_HISTORY_BACKGROUND=true` mellett a lejátszási előzmény írása a háttérben fut (tipikusan pár ms); amíg ez az 1 írás nem commitol, a cache még a régi állapotot tartalmazza.
- **Katalógusból nyitott torrent (`find_by_torrent_id`):** egyetlen konkrét torrent fájllistáján minden sor ugyanahhoz a torrenthez tartozik, ezért ott csak a fájlszintű `⚡ Letöltve` jelölő szerepel.
- **Natív kliensek:** valódi Stremio/Nuvio klienssel a vizuális megjelenés nem futott; a `StremioStream` kimenetet egység- és integrációs tesztek ellenőrizték.
