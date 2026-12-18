---
doc_id: "feature-relay-seed-retention"
title: "Relay seed-megtartás: aktív lejátszás alatti seed-kapcsolatok és hideg visszatérés helyreállítása"
kind: "feature-reference"
status: "active"
audience: ["developer", "ai-agent"]
tags: ["relay", "libtorrent", "seed", "H&R", "TODO-01", "peer-retention", "fastresume"]
source_commit: "9c045836"
baseline: "origin/main@9c045836 (PR-baseline); s4pp1/stremhu-source@8c99c7d (upstream funkcióeredet)"
verification: "Ruff tiszta; basedpyright 0 hiba; teljes pytest 1039 passed / 64 snapshot / 0 failed (9 új teszt); Docker Desktop A/B kapu (continuous 8, chunked 4, prefetch-unblocked 6 futás) PASS; 2026-12-16"
structure_reviewed: "2026-12-16"
related_docs: ["docs/feature/next-episode-prefetch.md", "docs/feature/stream-performance.md", "docs/feature/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/config.py", "server/app/modules/relay/service.py", "server/app/modules/stream/service.py", "server/tests/test_relay_peer_retention.py", "scripts/probe_sp_libtorrent_seed_retention.py", "scripts/benchmark_sp_next_episode.py", "scripts/benchmark_sp_playback_controller.py"]
---

# Relay seed-megtartás: aktív lejátszás alatti seed-kapcsolatok és hideg visszatérés helyreállítása

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md) · [Feature-katalógus](README.md)

> **Státusz:** Aktív és alapértelmezetten bekapcsolva a `main`-ben (#40, alapérték #41). A `RELAY_PEER_RETENTION` alapértéke **`true`** (`false`-szal azonnal kikapcsolható).

**Kapcsolódó:** [Következő-epizód előtöltés](next-episode-prefetch.md) · [Streamgyorsítás](stream-performance.md) · [Feature-katalógus](README.md) · [AI-index](../AI-INDEX.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és összefoglaló](#doc-cel)
- [Mechanizmus és folyamat](#doc-mechanizmus)
- [Upstream diffmátrix](#doc-diffmatrix)
- [Érintett modulok és kritikus invariánsok](#doc-invariansok)
- [Konfiguráció](#doc-konfiguracio)
- [Stage-1 natív libtorrent-diagnosztika](#doc-probe)
- [Stage-2 Docker Desktop A/B kapu](#doc-gate)
- [Tesztek és statikus ellenőrzés](#doc-ellenorzes)
- [Korlátok és visszaállás](#doc-korlatok)

</details>
<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és összefoglaló

Gyors, 100%-ban seedekből álló privát swarmon a StremHU szelektív (`PRIO_0` háttér + 4 darabos `upstream` határidő-ablak) lejátszása közben a libtorrent `2.1.3.0` olyan holtállapotba kerülhet, amely 120 másodperces darab-időtúllépéshez és 0 bájtos stream-lezáráshoz (`RemoteProtocolError`) vezet — tipikusan többepizódos évadcsomagok epizódváltásakor vagy gyors pufferelés után:

1. Amikor az aktuálisan kért darabok elkészülnek (`total_wanted == total_wanted_done`), a libtorrent `finished` (`state = 4`) állapotba lép, és az alapértelmezett `close_redundant_connections = True` miatt azonnal bontja az összes seed-kapcsolatot (`torrent finished`, code 98), a belső `connect_candidates` számláló pedig `0`-ra esik.
2. Amikor a lejátszó továbblép a következő epizódra (vagy egy még le nem töltött darabra), a libtorrent ugyan visszavált `downloading` (`state = 3`) állapotba (`RESUME_DOWNLOAD`), de **nem helyezi vissza a torrentet a `torrent_want_peers_download` listába és nem számolja újra a `connect_candidates` értékét** (`list_peers = 8, list_seeds = 8, connect_candidates = 0` marad még ismételt tracker-válaszok után is).
3. Ennek következményeként a következő darab nem töltődik le, 120 s után lejár a `relay_piece_timeout_seconds`, és a lejátszó 0 bájtnál megszakadó választ kap — ugyanez blokkolta a [következő-epizód előtöltés](next-episode-prefetch.md) `continuous` és `chunked` mérési kapuját is.

A megoldás két, egymást kiegészítő rétegből áll, szigorúan megőrizve a H&R seedelési keretet (`connections_limit = 300`, zéró idle seed-to-seed szivárgás) és az SP01 UX #3 (`PRIO_0`) szerződést:

- **1. réteg (aktív lejátszás alatti seed-megtartás + tiszta idle-visszaállítás):** aktív stream alatt (plusz `60 s` kegyidőig az utolsó stream bezárása után) a session `close_redundant_connections = False` és `seeding_outgoing_connections = False` beállítással fut — így az aktív torrent megtartja a seed-kapcsolatait, miközben a többi, üresjáratban seedelő torrent 0 kimenő seed-to-seed kapcsolatot nyit. A kegyidő lejártakor a gyári `True / True` beállítás visszaáll, és az érintett befejezett torrenteken egyetlen `pause() → 0,2 s → resume()` bontja a megmaradt seed-kapcsolatokat.
- **2. réteg (hideg visszatérés helyreállítása):** ha a felhasználó hosszabb szünet után visszatér egy még betöltött, már elengedett seedű torrent következő epizódjához, és a torrent a pontos 4-feltételes holtállapotban van (`is_finished`, `num_peers == 0`, `list_peers > 0`, `connect_candidates == 0`), a `prepare_for_stream` (`torrent_locks` alatt, aktív stream nélkül) egy fail-safe, ~50 ms-os fastresume-újratöltéssel (`peers`/`banned_peers` levágásával, a `torrent_info` megőrzésével és `PRIO_0` visszaállításával) frissíti a belső peer-listát.

<!-- doc-anchor:doc-mechanizmus -->
<a id="doc-mechanizmus"></a>
## Mechanizmus és folyamat

```mermaid
flowchart TD
    A["Aktív stream fut (has_active_streams)"] --> B["RelayService.update_peer_retention"]
    B -->|"tranzíciókor"| C["apply_settings: close_redundant=False, seeding_outgoing=False"]
    C --> D["Aktív torrent megtartja a seedeket; idle seedelő torrentek 0/0 kimenő kapcsolat"]
    D --> E{"Maradt aktív stream?"}
    E -->|"Igen"| D
    E -->|"Nem"| F["Idle grace feladat (alap: 60 s; új stream törli)"]
    F -->|"lejár, nincs új stream"| G["apply_settings: True / True"]
    G --> H["Érintett, finished, num_connections > 0 torrentekre: pause() -> 0,2 s -> resume() (finally-védett)"]

    I["Hideg visszatérés: prepare_for_stream (torrent_locks alatt)"] --> J{"flag=True, bájt hiányzik, nincs aktív stream?"}
    J -->|"Nem"| Z["Nincs művelet"]
    J -->|"Igen"| K["RelayService.recover_stalled_peer_list"]
    K --> L{"is_finished ÉS num_peers==0 ÉS list_peers>0 ÉS connect_candidates==0 ÉS cooldown>=60s?"}
    L -->|"Nem"| Z
    L -->|"Igen"| M["save_resume_data (2 s timeout) -> bdecode -> peers/banned_peers törlése"]
    M -->|"időtúllépés / hiba"| N["Fail-safe kilépés (torrentet SOHA nem törli)"]
    M -->|"sikeres"| O["remove_torrent -> torrent_removed_alert -> read_resume_data + ti + PRIO_0 -> add_torrent"]
```

- **1. réteg (`RelayService.update_peer_retention` és `_retention_idle_teardown`):**
  - A `priority_manager_loop` minden feldolgozási kör végén meghívja az `update_peer_retention()` metódust.
  - A libtorrent session beállítását csak állapotátmenetkor módosítja (nem minden ticken), és csak sikeres `apply_settings` után állítja át a `_retention_active` jelzőt.
  - A `_retention_touched_hashes` halmaz kizárólag azokat a torrenteket tartja nyilván, amelyeken ténylegesen futott aktív stream a megtartási ciklus alatt; az érintetlen H&R seedelő torrenteket az idle-visszaállítás soha nem szünetelteti.
  - A `handle.pause()` és `await asyncio.sleep(0.2)` blokk `try / finally` védelemmel fut, így ha épp a 0,2 s-os ablak közben indul új stream és a kegyidő-feladat megszakad (`CancelledError`), a `handle.resume()` akkor is garantáltan lefut.
- **2. réteg (`RelayService.recover_stalled_peer_list` + `StreamService.prepare_for_stream`):**
  - A `prepare_for_stream` a `torrent_locks(f"{indexer_id}:{torrent_id}")` zár alatt hívja, még a `Stream` létrehozása előtt — így párhuzamos HTTP Range és tail-probe kérések nem versenghetnek, és nincs aktív `read_piece` függőben.
  - A resume-adatokat a meglévő `process_alerts()` azonnal szerializálja Python `bytes`-ra a `pop_alerts()` cikluson belül (soha nem őriz meg C++ `alert.params` referenciát a következő `pop_alerts()` híváson túl, elkerülve a use-after-free hibát); a `_capture` callback kis-/nagybetű-függetlenül szűr az adott `info_hash`-re.
  - A `bdecode → pop(b"peers", b"peers6", b"banned_peers", b"banned_peers6") → bencode → read_resume_data` lánc tiszta peer-listával, a megőrzött `torrent_info`-val (`atp.ti = ti`), `downloads_dir` mentési útvonallal, `storage_mode_sparse`-szal, engedélyezett PEX-szel és az eredeti `_current_piece_priority` (`PRIO_0`) prioritással adja vissza a torrentet.
  - A `process_alerts()` új `torrent_removed_alert` ága `alert.info_hash` (vagy fallbackként `alert.handle.info_hash()`) alapján jelzi az eltávolítás végét a `_removed_waiters` várakozó future-jének.

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Upstream diffmátrix

Az upstream funkcióeredet-baseline (`s4pp1/stremhu-source@8c99c7d`) helyben ellenőrizve; a PR-diff baseline-ja az `origin/main@9c045836`.

| Terület | Upstream `8c99c7d` | Fork `origin/main@9c045836` | `fix/relay-seed-retention` |
|---|---|---|---|
| Session `close_redundant_connections` / `seeding_outgoing_connections` | Alapérték (`True` / `True`), nem módosított | Alapérték (`True` / `True`), nem módosított | Aktív stream (+ 60 s grace) alatt `False` / `False`, üresjáratban `True` / `True` + érintett finished torrenteken `pause/resume` |
| Holtállapotú peer-lista (`connect_candidates == 0`) helyreállítása | Nincs | Nincs | `RelayService.recover_stalled_peer_list()` fail-safe fastresume-újratöltés a `StreamService.prepare_for_stream`-ből (`torrent_locks` alatt) |
| `torrent_removed_alert` kezelés | Nincs | Nincs | `process_alerts()` ébreszti a `_removed_waiters` várakozót |
| Konfiguráció | Nincs | SP01–SP07, PA09, Next-Episode Prefetch | `RELAY_PEER_RETENTION` (bevezetésekor `false`, a #41 óta `true`) és `RELAY_PEER_RETENTION_GRACE_SECONDS` (`60.0`) |
| Diagnosztika és chunked mérőharness | Nincs | `benchmark_sp_next_episode.py` chunked ág `try/except` nélkül, controller 300 karakteres hibavágás | `probe_sp_libtorrent_seed_retention.py`; chunked per-chunk + Phase-2 `try/except`, `t_start_monotonic` és `start.ttfb_s`; controller 1000 karakteres hibavágás |

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Érintett modulok és kritikus invariánsok

| Fájl / szimbólum | Változás | Megőrzött szerződés |
|---|---|---|
| [`server/app/config.py`](../../server/app/config.py) | `relay_peer_retention: bool = True` (a #41 óta; előtte `False`), `relay_peer_retention_grace_seconds: float = 60.0` | Kikapcsolva (`false`) zéró viselkedésváltozás; nincs új kötelező beállítás vagy DB-migráció |
| [`server/app/modules/relay/service.py`](../../server/app/modules/relay/service.py) | `update_peer_retention()`, `_retention_idle_teardown()`, `recover_stalled_peer_list()`, `torrent_removed_alert` ág, `_delete_torrent` és `_release_native` takarítás | Stock H&R seedelés idle-ban; érintetlen seedelő torrentek nem szünetelnek; VPN fail-closed (`_network_policy is None` → no-op); CR17 korlátos állapot és `close_native()` lezárás; `on_save_resume` perzisztencia változatlan |
| [`server/app/modules/stream/service.py`](../../server/app/modules/stream/service.py) | `prepare_for_stream()` Layer-2 hívás `torrent_locks` alatt | Csak akkor fut, ha a flag aktív, a kért bájt nincs még lemezen és nincs aktív stream |
| [`server/tests/test_relay_peer_retention.py`](../../server/tests/test_relay_peer_retention.py) | 9 célzott viselkedési teszt | Flag-off no-op, egyszeri tranzíció, idle grace + érintetlen torrent védelme, `pause/resume` cancel-biztonság, `_release_native` task-törlés, Layer-2 happy-path + decoy-hash szűrés + peer-stripping + timeout/cooldown fail-safe |
| [`scripts/probe_sp_libtorrent_seed_retention.py`](../../scripts/probe_sp_libtorrent_seed_retention.py) | Stage-1 natív libtorrent `2.1.3.0` diagnosztikai szkript | Offline `--network none`, szintetikus zero-data fixture, 8 külön loopback seed-folyamat |
| [`scripts/benchmark_sp_next_episode.py`](../../scripts/benchmark_sp_next_episode.py), [`scripts/benchmark_sp_playback_controller.py`](../../scripts/benchmark_sp_playback_controller.py) | Chunked és Phase-2 hibakezelés, `t_start_monotonic`, `start.ttfb_s`, 1000 karakteres hibakivonat | Meglévő SP- és next-episode-tervekkel kompatibilis |

**Kritikus invariánsok:**
- **Zéró H&R- és kapcsolatszivárgás:** globálisan bekapcsolt `close_redundant_connections = False` egyedül **tilos** (Stage 1 `R-D` bizonyította: `6/6` nyitott kapcsolat az üresjáratú seedelő torrenten). A `seeding_outgoing_connections = False` párral aktív lejátszás közben is `0/0` az idle seedelő torrent kapcsolatszáma, lejátszás után pedig a gyári `True / True` + `pause/resume` minden érintett torrentet `0`-ra tisztít, visszaállítva a NAT mögötti kimenő H&R seedelést is.
- **SP01 UX #3 (`PRIO_0`):** sem Layer 1, sem Layer 2 nem emeli `PRIO_1`-re a háttérdarabokat; a nem kért fájlrészek szüneteltetése megmarad.
- **G0 prioritás-visszaállítás, VPN fail-closed (R10) és CR17:** a VPN-beállítások (`_NETWORK_KEYS`) érintetlenek; lezárt vagy nem kész hálózati szabály mellett mindkét réteg no-op; az egyetlen idle-grace feladat a `_release_native()`-ban tisztán leáll.
- **Fail-safe Layer 2:** ha a `save_resume_data` 2 s alatt nem érkezik meg vagy sikertelen, a függvény `False`-szal tér vissza anélkül, hogy eltávolítaná a torrentet.

<!-- doc-anchor:doc-konfiguracio -->
<a id="doc-konfiguracio"></a>
## Konfiguráció

| Környezeti változó | Alapérték | Jelentés |
|---|---|---|
| `RELAY_PEER_RETENTION` | **`true`** | Layer 1 (aktív lejátszás alatti seed-megtartás + idle-visszaállítás) és Layer 2 (hideg visszatérés fastresume-helyreállítás) főkapcsolója (`false` kikapcsolja) |
| `RELAY_PEER_RETENTION_GRACE_SECONDS` | `60.0` | Kegyidő (másodperc, `> 0`) az utolsó aktív stream lezárása után, mielőtt a session visszaáll gyári `True / True` módba és lezárja az érintett finished torrentek seed-kapcsolatait |

<!-- doc-anchor:doc-probe -->
<a id="doc-probe"></a>
## Stage-1 natív libtorrent-diagnosztika

Önálló funkcionális diagnosztika (`is_measurement: false`) a lokális Docker-image-ben (`libtorrent 2.1.3.0`, `--network none`, 2 × 128 MiB többepizódos szintetikus torrent, 4 MiB darabméret, 8 külön loopback seed-folyamat + 1 pre-seeded üresjáratú `Show-Idle.mkv` torrent): [`scripts/probe_sp_libtorrent_seed_retention.py`](../../scripts/probe_sp_libtorrent_seed_retention.py).

Mentett bizonyítékfájlok a [`docs/feature/relay-seed-retention/evidence/`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/tree/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence) könyvtárban:
- [`g1-seed-retention-probe-v1.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v1.json) (9 ág: `BASE`, `R-A`..`R-G`)
- [`g1-seed-retention-probe-v2-rh.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v2-rh.json) (`BASE`, `R-H` `piece_priority`, `R-I` `+reannounce`, `state` mező)
- [`g1-seed-retention-probe-v3-diag.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v3-diag.json) (`BASE_diag`, `F0_unique_peer_id`, `R-J` `pause/resume`, `R-K` `connect_peer`, `list_peers`/`list_seeds`)
- [`g1-seed-retention-probe-v4-log.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v4-log.json) (`R-L`/`R-M` — igazolta: `handle.clear_peers` nem létezik a `2.1.3.0` bindingban)
- [`g1-seed-retention-probe-v5-tlog.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v5-tlog.json) (`F0_unique_peer_id` tiszta `torrent_log_alert` + `handle_methods` lista)
- [`g1-seed-retention-probe-v6-wake.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v6-wake.json) (`R-O`..`R-R` per-torrent kísérletek + nyertes **`R-S`**)
- [`g1-seed-retention-probe-v7-lifecycle.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v7-lifecycle.json) és [`g1-seed-retention-probe-v7-s3fix.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/g1-seed-retention-probe-v7-s3fix.json) (`S3` fastresume-újratöltés: először `alert.params` UAF/metaadat-hiba feltárása, majd `bencode`/`read_resume_data` + `ti` fix igazolása)

| Ág | Forrás JSON | Ep-2 darab 32 várakozás (s) | `redundant_disconnects` | Összes handshake | Végső darabszám | `list_peers` / `cc` | Idle torrent peak / final | Értékelés |
|---|---|---:|---:|---:|---:|---|---|---|
| `BASE` | `v1` / `v3` | **`None`** (stall) | 7–8 | 17–21 | 32 | 8 / 0 | 0 / 0 | Baseline hiba reprodukálva |
| `F0_unique_peer_id` | `v3` / `v5` | **`None`** (stall) | 8 | 16 | 32 | 8 / 0 | 0 / 0 | 0 `duplicate peer-id` → 100% valós libtorrent-viselkedés, nem fixture-hiba |
| `R-A` anchor, `R-B` `min_reconnect=1`, `R-C` reconnect, `R-F10` `max_failcount=10`, `R-G` 15× reannounce | `v1` | `None` | 7–8 | 17–21 | 32 | — / 0 | 0 / 0 | Elvetve: `connect_candidates` végig `0` |
| `R-H` `piece_priority=7`, `R-I` `+reannounce` | `v2` | `None` | 6 | 23 | 32 | — / 0 | 0 / 0 | Elvetve: `state` átvált `downloading`-ra, de `cc = 0` marad |
| `R-J` `pause/resume`, `R-K` `connect_peer`, `R-O`..`R-R` (`ip_filter`/`upload_mode`/`max_conns`/`file_priority`) | `v3` / `v6` | `None` | 7–8 | 16–21 | 32 | 8 / 0 | 0 / 0 | Elvetve: egyik sem teszi vissza `torrent_want_peers_download`-ba |
| `R-D` (`close_redundant=False` egyedül, kontroll) | `v1` | `0,604` | 0 | 19 | 36 | — / 0 | **6 / 6 (szivárgás)** | Tiltott: üresjáratú seedelő torrent szivárogtat |
| `R-E` (`background=1`, kontroll) | `v1` | `0,000` (`had32=True`) | 7 | 21 | **64** | — / 0 | 0 / 0 | Tiltott: letölti a teljes 256 MiB-ot (SP01 UX #3 sértés) |
| **`R-S` (`close_redundant=False` + `seeding_outgoing=False`)** | `v6` | **`0,554`** | **0** | **8** | **36** | 8 / 0 | **0 / 0** | **Nyertes (Layer 1):** 1 handshake/peer, 0 idle szivárgás, SP01 UX #3 ép |
| **`S3` fastresume-újratöltés (`s3fix`)** | `v7-s3fix` | **`2,317`** (`reload 50,3 ms`) | 13 | 27 | **36** (`32 → 36`) | 8 / 0 | **0 / 0** | **Igazolt (Layer 2):** 0 újrahasselés, holtállapotból < 2,5 s helyreállás |

A `v5-tlog.json` belső libtorrent-naplója közvetlenül bizonyította a mechanizmust:
- `10.821`: `set_state() 4` → `*** UPDATE LIST [ torrent_want_peers_finished : 1 ]` (seedek bontása)
- `11.525`: `*** UPDATE LIST [ torrent_want_peers_finished : 0 ]` (`connect_candidates = 0`)
- `17.107`: Ep-2 ugrás → `set_state() 3` → `*** RESUME_DOWNLOAD` — **de soha nem követi `UPDATE LIST [ torrent_want_peers_download : 1 ]`.**

Emellett a külön `S1` idle-teardown próba igazolta, hogy lejátszás után a `True / True` visszaállítás önmagában még nyitva hagyja az aktív torrent már meglévő 8 seed-kapcsolatát (`+1 s` és `+3 s` mintán `8`), és a `pause() → 0,2 s → resume()` bontja le őket azonnal `0`-ra (`idle_torrent = 0 / 0`).

<!-- doc-anchor:doc-gate -->
<a id="doc-gate"></a>
## Stage-2 Docker Desktop A/B kapu

Valós lokális Docker Desktop környezetben (`benchmark_sp_playback_controller.py`, rotált kar-sorrend, külön izolált seed- és app-konténerek, szintetikus 2 × 128 MiB multi-file torrent, 4 MiB darabméret, `--bitrate-mbit 22`, `tracker_interval = 10` s):

- **Baseline image (`C_before`):** `stremhu-source:relay-retention-base` = `sha256:ab3fed24e1e52c511a61ce84e352f3f16f19161a3eaac13adc30e3922e53a82d` (`origin/main@9c045836` tiszta worktree-jéből építve)
- **Jelölt image (`C_after` / `C0` / `C1`):** `stremhu-source:relay-retention-test` = `sha256:d9e60fd4842e034285f3202c689c3429aeff4ea8aa6214bfaa95f4250edae8ca` (`fix/relay-seed-retention`)

### 1. Continuous Ep-1 → Ep-2 ([`rr_plan_continuous.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/rr_plan_continuous.json), [`rr_results_continuous.jsonl`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/rr_results_continuous.jsonl))

| Kar | Cella / ism. | Ep-2 indulás `time_to_start_s` (s) | Ep-2 TTFB (s) | Ep-1 akadások (db / s) | Fel nem használt (B) | App traceback | Hiba |
|---|---|---:|---:|---|---:|---:|---|
| `C_before` | `fast-4m` / 0 | **120,188** | `None` | 5 / 7,601 | 5 652 480 | **4** | `RemoteProtocolError` (0 B) |
| `C_after` | `fast-4m` / 0 | **2,210** | **0,656** | 4 / 5,708 | 17 219 584 | **0** | — |
| `C_before` | `fast-4m` / 1 | **120,187** | `None` | 5 / 6,719 | 6 324 224 | **4** | `RemoteProtocolError` (0 B) |
| `C_after` | `fast-4m` / 1 | **2,456** | **2,440** | 6 / 7,945 | 18 464 768 | **0** | — |
| `C_before` | `thin-4m` / 0 | **120,187** | `None` | 7 / 13,083 | −1 032 192 | **4** | `RemoteProtocolError` (0 B) |
| `C_after` | `thin-4m` / 0 | **7,752** | **7,737** | 7 / 13,884 | 16 515 072 | **0** | — |
| `C_before` | `thin-4m` / 1 | **120,175** | `None` | 5 / 15,100 | −1 015 808 | **4** | `RemoteProtocolError` (0 B) |
| `C_after` | `thin-4m` / 1 | **7,774** | **3,993** | 6 / 10,375 | 16 465 920 | **0** | — |

### 2. Chunked Ep-1 → Ep-2 (`--chunk-mib 2`, [`rr_plan_chunked.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/rr_plan_chunked.json), [`rr_results_chunked.jsonl`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/rr_results_chunked.jsonl))

| Kar | Cella / ism. | Ep-2 indulás `time_to_start_s` (s) | Ep-2 TTFB (s) | Fel nem használt (B) | App traceback | Hiba |
|---|---|---:|---:|---:|---:|---|
| `C_before` | `chunked-fast-4m` / 0 | **120,322** | `None` | 31 227 904 | **4** | `RemoteProtocolError` (0 B) |
| `C_after` | `chunked-fast-4m` / 0 | **3,909** | **0,641** | 55 296 000 | **0** | — |
| `C_before` | `chunked-fast-4m` / 1 | **120,180** | `None` | 18 448 384 | **4** | `RemoteProtocolError` (0 B) |
| `C_after` | `chunked-fast-4m` / 1 | **4,035** | **2,893** | 61 980 672 | **0** | — |

### 3. Feloldott `next-episode-prefetch` kapu (`RELAY_PEER_RETENTION=true` mindkét karon, [`rr_plan_prefetch_unblocked.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/rr_plan_prefetch_unblocked.json), [`rr_results_prefetch_unblocked.jsonl`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/relay-seed-retention/evidence/rr_results_prefetch_unblocked.jsonl))

| Kar | Ism. | Ep-2 indulás `time_to_start_s` (s) | Ep-2 TTFB (s) | Ep-1 akadások (db / s) | Kért Ep-2 darabok | Fel nem használt (B) | App traceback |
|---|---:|---:|---:|---|---|---:|---:|
| `C0` (`PREFETCH=false`) | 0 | 4,189 | 0,776 | 5 / 6,799 | `32–40, 63` | 34 045 952 | 0 |
| `C0` (`PREFETCH=false`) | 1 | 3,560 | 0,783 | 5 / 4,132 | `32–40, 63` | 28 999 680 | 0 |
| `C0` (`PREFETCH=false`) | 2 | 5,321 | 2,187 | 5 / 6,691 | `32–42, 63` | 42 893 312 | 0 |
| **`C1` (`PREFETCH=true`)** | 0 | **0,033** | **0,016** | 4 / 9,353 | **`32–35, 63`** | **19 562 496** | **0** |
| **`C1` (`PREFETCH=true`)** | 1 | **0,039** | **0,018** | 3 / 4,843 | **`32–34, 37, 63`** | **20 758 528** | **0** |
| **`C1` (`PREFETCH=true`)** | 2 | **0,035** | **0,017** | 2 / 5,936 | **`32–35, 63`** | **16 613 376** | **0** |

**Összesített kapu-eredmény (`PASS`):**
- `C_before` 6/6 futásban 120 s időtúllépéssel és `RemoteProtocolError`-ral (4 traceback/futás) elbukott; `C_after` 6/6 futásban **0 hibával és 0 tracebackkel** sikeres volt, az Ep-1 akadások paritásban maradtak.
- A `next-episode-prefetch` blokkolása teljesen feloldódott: `C1` medián Ep-2 indulása **4,189 s → 0,035 s (~120× gyorsulás)**, Ep-2 TTFB **0,016–0,018 s**, miközben a feleslegesen letöltött bájtmennyiség is közel a felére csökkent (`29–43 MiB` helyett `16,6–20,8 MiB`).

<!-- doc-anchor:doc-ellenorzes -->
<a id="doc-ellenorzes"></a>
## Tesztek és statikus ellenőrzés

A teljes backend ellenőrzési lánc lefutott a `server/` könyvtárból helyi, nem-loopback `HOST_IP` beállítással:
- **Ruff:** `All checks passed!`
- **basedpyright:** `0 errors, 0 warnings, 0 notes`
- **pytest:** **1039 passed, 64 snapshots passed, 0 failed** (benne a 9 új teszt a [`test_relay_peer_retention.py`](../../server/tests/test_relay_peer_retention.py) fájlban)

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok és visszaállás

- **Hideg visszatérés (Layer 2) újracsatlakozási ideje:** a fastresume-újratöltés maga ~50 ms, a tényleges újracsatlakozás azonban a tracker válaszidejétől és a swarmtól függ; per-torrent 60 s cooldown védi a trackert az ismételt `event=stopped`/`started` kérésektől.
- **Aktív lejátszás közbeni ideiglenes kimenő seed-korlát:** amíg legalább egy aktív stream fut (+ 60 s grace), a `seeding_outgoing_connections = False` miatt az üresjáratú seedelő torrentek csak bejövő leecher-kapcsolatokat fogadnak; a kegyidő lejártával azonnal visszaáll a gyári `seeding_outgoing_connections = True` (NAT mögötti kimenő H&R seedelés is zavartalan).
- **Szintetikus mérés:** a teljes kapu lokális Docker Desktopon, szintetikus swarmmal és szintetikus trackerrel futott; valós tracker- és többklienses próbakör még hátravan (TODO-07). A `RELAY_PEER_RETENTION` és a `NEXT_EPISODE_PREFETCH` ettől függetlenül a #41 óta alapértelmezetten be van kapcsolva.
- **Visszaállás:** `RELAY_PEER_RETENTION=false` azonnali, teljes kikapcsolást ad; nincs adatbázis-migráció vagy sémaváltozás, a branch commitja egy lépésben visszavonható.
