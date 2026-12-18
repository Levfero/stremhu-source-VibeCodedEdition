---
doc_id: "feature-next-episode-prefetch"
title: "Okos, azonos torrenten belüli következő-epizód előtöltés"
kind: "feature-reference"
status: "active"
audience: ["developer", "ai-agent"]
tags: ["prefetch", "relay", "playback", "next-episode", "H&R", "G0", "SP"]
source_commit: "f5e49b16"
baseline: "origin/main@f5e49b16 (PR-baseline); s4pp1/stremhu-source@8c99c7d (upstream funkcióeredet)"
verification: "Ruff tiszta; basedpyright 0 hiba; teljes pytest 1030 passed / 64 snapshot (25 prefetch-teszt); Docker Desktop C0/C1 phase1only bizonyíték (stremhu-source:ne@sha256:a5cd281dc186a36470ff30cc6d3ace2d69982923c90acd6cc4d5a634a4912518: C0 0 ep-2 darab, C1/0 pontosan 32-34 + 63); a continuous/chunked kapu ekkor még blokkolva volt a libtorrent seed-bontási viselkedése miatt; 2026-12-15 (a blokkolót a #40 oldotta fel, 2026-12-16)"
structure_reviewed: "2026-12-15"
related_docs: ["docs/feature/relay-seed-retention.md", "docs/feature/stream-performance.md", "docs/feature/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/config.py", "server/app/modules/relay/entities.py", "server/app/modules/relay/service.py", "server/app/modules/stream/router.py", "server/app/modules/torrent_streams/utils/next_episode_resolver.py", "server/tests/test_next_episode_prefetch.py", "scripts/benchmark_sp_next_episode.py"]
---

# Okos, azonos torrenten belüli következő-epizód előtöltés

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md) · [Feature-katalógus](README.md)

> **Státusz:** Aktív és alapértelmezetten bekapcsolva a `main`-ben (#39, alapérték #41, 30 s grace + TODO-03/05 #43). A `NEXT_EPISODE_PREFETCH` alapértéke **`true`** (`false`-szal azonnal kikapcsolható).

**Kapcsolódó:** [Relay seed-megtartás](relay-seed-retention.md) · [Streamgyorsítás](stream-performance.md) · [Feature-katalógus](README.md) · [AI-index](../AI-INDEX.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és összefoglaló](#doc-cel)
- [Mechanizmus és folyamat](#doc-mechanizmus)
- [Upstream diffmátrix](#doc-diffmatrix)
- [Érintett modulok és kritikus invariánsok](#doc-invariansok)
- [Konfiguráció](#doc-konfiguracio)
- [Tesztek és statikus ellenőrzés](#doc-ellenorzes)
- [Docker Desktop mérés (C0/C1 bizonyíték)](#doc-meres)
- [Korlátok, ismert blokkoló és visszaállás](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és összefoglaló

Sorozat- és anime-évadcsomagok nézése közben az epizódváltás általában több másodpercet vár, mire a következő rész eleje és a konténer záró indexe (MKV Cues / MP4 `moov`) letöltődik. A cél az, hogy a váltás közel azonnali legyen **új H&R-kockázat és fölösleges sávszélesség-pazarlás nélkül**:

- **Szigorúan azonos torrenten belül működik:** soha nem ad hozzá, nem indít el és nem tölt le másik torrentet.
- **Csak korlátos elejét + peremet + feliratot tölt elő:** a következő epizód teljes fájlját soha nem tölti le előre, csak az elejét (alapból max. 12 MiB / 48 darab), az utolsó darabot (konténerindex) és legfeljebb 6 magyar-elsőbbségű feliratdarabot.
- **Csak valódi nézés után indul:** csak akkor aktiválódik, ha a felhasználó már átlépte a nézési arányt (80%), a minimálisan kiszolgált adatmennyiséget (4 MiB) és az eltelt időt (20 s), így az induló fájlvég-próbák (`tail probe`), a `HEAD` kérések és a rövid belehallgatások nem indítanak előtöltést.

<!-- doc-anchor:doc-mechanizmus -->
<a id="doc-mechanizmus"></a>
## Mechanizmus és folyamat

```mermaid
flowchart TD
    A["HTTP Range stream (Stream._stream_inner)"] -->|"darabonként: valós fájloffszet + yielded_bytes"| B["Torrent.note_watch_progress"]
    B -->|"tail-probe szűrés + (playback_id, file_index) haladás"| C{"arány >= 0,80 ÉS bájt >= 4 MiB ÉS idő >= 20 s?"}
    C -->|"Nem / már próbálva"| Z["Nincs művelet"]
    C -->|"Igen (zár elengedve)"| D["resolve_next_episode_file + get_matched_subtitle_pieces"]
    D -->|"egyértelmű next_file azonos torrentben"| E["NextEpisodePrefetchPlan (head + utolsó darab + felirat)"]
    E --> F["Torrent.get_deadlines: have-bitfield kiéheztetés-védelmi kapu"]
    F -->|"minden aktív stream azonnali puffere megvan"| G["Alacsony sürgősségű határidők: max(aktív) + 2000 ms"]
    F -->|"bármely aktív stream puffere hiányos"| H["Előtöltési határidők kihagyva"]
    E -->|"lecsatlakozás (not has_active_streams) / célfájl elindul / kész"| I["Terv törlése + G0 prioritás-visszaállítás"]
```

- **Playback-szintű nyomkövetés (`Torrent.note_watch_progress`):** a `Stream._stream_inner` minden darab után (és darab közbeni lecsatlakozásnál is, ha `yielded_bytes > 0`) átadja a ténylegesen kiszolgált fájloffszetet és bájtszámot. Az állapot `(playback_id, file_index)` kulcson él (max. 64 bejegyzés, 6 órás TTL-takarítással), így a több rövid Range-kéréssel dolgozó (chunkolt) lejátszók haladása is összeadódik.
- **Hamis indítás elleni védelem:** a fájlvég közeli kis próbák (`<= 2 MiB` a fájlvégtől számított 2 MiB-on belül) figyelmen kívül maradnak, amíg a valódi nézés nem ért a fájlvég közelébe — akkor is, ha a próba érkezik legelső kérésként. A `HEAD` kérések eleve nem hoznak létre `Stream`-et. Félúton folytatott lejátszásnál (resume/seek) a kumulatív bájt- és időfeltétel teljesülése után folytatódik az előrehaladás.
- **Epizódfeloldás (`next_episode_resolver.resolve_next_episode_target` / `resolve_next_episode_file`):** a meglévő `StreamFileResolver`-re épül (`SeriesParser` 16 384-es LRU, mappa-évad öröklés, `Extras`/`OVA` kizárás, anime alternatív epizódszámok `+1` eltolással). Először ugyanazon évad következő részét (`E+1`) keresi; ha az nem létezik (`None`), `season >= 1`, az aktuális évadban nincs magasabb sorszámú epizód (így egy hiányzó rész nem okoz évadugrást), és ugyanabban a torrentben **pontosan egy** egyértelmű `S+1, E01` találat van, akkor évadközi átlépéssel (TODO-05) azt adja vissza (kétértelműség, évadjelzés nélküli egyévados csomag vagy önmagára mutató többepizódos fájl esetén `None`). Epizódonként legfeljebb egyszer fut le (`(playback_id, file_index)` FIFO-szótár, max. 256 kulcs).
- **Korlátos darabkészlet, almappás felirat-illesztés és indításkritikus sorrend (`NextEpisodePrefetchPlan`, `File.get_matched_subtitle_pieces`):** a következő fájl első `min(ceil(head_bytes / piece_size), max_pieces)` darabja (`next_file.end_piece_index`-ig vágva, így rövid epizódon sem fut túl), plusz az utolsó darabja (`end_piece_index`), plusz a `get_matched_subtitle_pieces(series_info=..., imdb_id=...)` által adott feliratdarabok (a magyar felirat elsőbbségével, ≤ 6 darab, ≤ 2 MiB/fájl). A `series_info` és `imdb_id` átadásával (TODO-03, kulcsozott cache-sel) mind normál lejátszáskor, mind előtöltéskor és évadváltáskor előtöltődnek az almappás / csak epizódszámos feliratok is (pl. `Subs/02.ass`, `Season 02/Subs/01.ass`). A terv darabjainak határidő-sorrendje indításkritikus: **első darab → utolsó peremdarab (MKV Cues / MP4 `moov`) → feliratdarabok → a fájl elejének többi darabja**, így lassabb rajnál is a konténerfejléc, az index és a felirat érkezik meg először.
- **Kiéheztetés-védelmi kapu és határidő-sorrend (`Torrent.get_deadlines`):** a meglévő `have` bitfielden ellenőrzi **minden** aktív, nem leállított stream azonnali lejátszási pufferét (`[current, min(end, current + critical_piece_count - 1)]`). Csak akkor ad hozzá előtöltési határidőket, ha mindegyik megvan, és azok `max(target_deadlines) + 2000` ms-től 1000 ms-os lépésekkel indulnak — vagyis szigorúan alacsonyabb prioritásúak, mint bármely aktív stream ablakdarabja. Ha minden tervdarab megérkezett, a terv automatikusan törlődik.
- **Korlátos befejezési türelmi ablak és G0 prioritás-visszaállítás (`Torrent.priority_manager`, `RelayService`):** ha a lejátszó LAN-os előrepuffereléssel (pl. Nuvio/MPV) a 80% átlépése után 1–2 mp alatt a végéig olvassa a már lemezen lévő fájlt, és lezárja a HTTP-kapcsolatot (`not self.has_active_streams`), a már rögzített, korlátos előtöltési terv még legfeljebb `NEXT_EPISODE_PREFETCH_GRACE_SECONDS` ideig (alapérték `30 s`, `0` = azonnali törlés) befejezheti a letöltést. Amint a terv minden darabja megvan, a terv azonnal lezárul, és törlődik az ébresztő időzítő; ha a 30 s lejár vagy a lejátszó másik (idegen) epizódra vált, a terv törlődik és a reset-ciklus az alapértelmezett `upstream` policy alatt is visszaállítja a be nem fejezett előtöltési darabokat `_current_piece_priority`-ra (`PRIO_0`), megakadályozva a G0 prioritás-szivárgást. Az aktív türelmi ablak alatt a `RelayService` a kapcsolati keretet és a `relay_peer_retention` védelmét is fenntartja, majd a terv lezárásakor azonnal visszaállítja.
- **Szálbiztonság:** a `_prefetch_lock` csak a rövid állapotátmeneteket védi (a névfeloldás és a feliratdarab-keresés a záron kívül fut, utána újraellenőrzéssel); a worker szálon a streamek `list(...)` pillanatképpel iterálódnak.

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Upstream diffmátrix

Az upstream funkcióeredet-baseline (`s4pp1/stremhu-source@8c99c7d`) helyben ellenőrizve. A PR-diff baseline-ja az `origin/main@f5e49b16`.

| Terület | Upstream `8c99c7d` | Fork `origin/main@f5e49b16` | `feature/next-episode-prefetch` |
|---|---|---|---|
| Következő epizód feloldása | Nincs | Nincs | `next_episode_resolver.resolve_next_episode_file()` (`StreamFileResolver` újrafelhasználásával, szigorú azonos-torrent őrökkel) |
| Nézési előrehaladás követése | Nincs | Nincs | `Torrent.note_watch_progress()` `(playback_id, file_index)` kulccsal, TTL-takarítással és tail-probe szűréssel; `Stream._stream_inner` adja át a valós fájloffszetet és `yielded_bytes`-t |
| Előtöltési terv és korlátok | Nincs | Nincs | `NextEpisodePrefetchPlan` (`frozen`, `slots`): korlátos head + záró peremdarab + ≤ 6 feliratdarab, automatikus lezárás készre éréskor vagy célfájl indulásakor |
| Darab-ütemezés (`get_deadlines`) | `upstream` ablak (`0` / `2000+1000·d`) | `edges`/`graded` + `upstream`/`window`/`focus`/`startfocus` egyetlen `have` bitfielddel | Azonnali puffer kiéheztetés-védelmi kapu minden aktív streamen; előtöltési határidők `max(aktív) + 2000` ms-től |
| G0 prioritás-visszaállítás | Nincs | Csak `window`/`focus`/`startfocus` policy-knál | Az előtöltés tulajdonában lévő, be nem fejezett darabokra az alapértelmezett `upstream` policy alatt is visszaáll `_current_piece_priority`-ra |
| Konfiguráció | Nincs | SP01–SP07 és PA09 beállítások | 6 új env-beállítás; a `NEXT_EPISODE_PREFETCH` bevezetésekor `false`, a #41 óta `true`. A hetedik beállítás (`NEXT_EPISODE_PREFETCH_GRACE_SECONDS`) a #43-mal került be |

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Érintett modulok és kritikus invariánsok

| Fájl / szimbólum | Változás | Megőrzött szerződés |
|---|---|---|
| [`server/app/config.py`](../../server/app/config.py) | 6 új `next_episode_prefetch*` beállítás | Alapérték `False`; kikapcsolva 0 viselkedésváltozás; nincs új kötelező beállítás vagy DB-migráció |
| [`server/app/modules/torrent_streams/utils/next_episode_resolver.py`](../../server/app/modules/torrent_streams/utils/next_episode_resolver.py) | Új modul: `resolve_next_episode_file()` | Kizárólag a megkapott `torrent_info.files` listában keres; filmnél, egyfájlos torrentnél, utolsó résznél vagy önmagára mutató találatnál `None` |
| [`server/app/modules/relay/entities.py`](../../server/app/modules/relay/entities.py) | `NextEpisodePrefetchPlan`, `_WatchProgress`, `note_watch_progress()`, `get_deadlines()` és `priority_manager()` bővítés, `Stream._stream_inner` hook | Nem hoz létre hamis `Stream`/`playback_id` objektumot (nem érinti a `max_concurrent_streams`-t és a lejátszási előzményeket); nem hív `_update_prioritize_pieces`-t (SP01 UX #3 `PRIO_0` szünet megmarad); VPN fail-closed változatlan |
| [`server/app/modules/stream/router.py`](../../server/app/modules/stream/router.py) | `stream_token.series_info` és `imdb_id` továbbítása a `file.stream()` felé | `HEAD` kérések továbbra is a `file.stream()` előtt visszatérnek; Range/fejlécek változatlanok |
| [`server/tests/test_next_episode_prefetch.py`](../../server/tests/test_next_episode_prefetch.py) | 25 célzott viselkedési teszt | Valós `Stream._stream_inner` async folyamat, peremfeltételek, G0-visszaállítás, feloldó-őrök, zéró `add_torrent` spy és szálbiztonsági stresszteszt |
| [`server/tests/test_relay_start_and_readahead_policy.py`](../../server/tests/test_relay_start_and_readahead_policy.py), [`server/tests/test_tvdb_streams.py`](../../server/tests/test_tvdb_streams.py) | `object.__new__(Torrent)` tesztduplák kiegészítése az új belső attribútumokkal | Meglévő policy-tesztek viselkedése változatlan |
| [`scripts/benchmark_sp_next_episode.py`](../../scripts/benchmark_sp_next_episode.py), [`scripts/benchmark_sp_playback_controller.py`](../../scripts/benchmark_sp_playback_controller.py), [`scripts/sp_app_fixture.py`](../../scripts/sp_app_fixture.py), [`scripts/sp_seed_service.py`](../../scripts/sp_seed_service.py), [`scripts/fixtures/synthetic_torrent.py`](../../scripts/fixtures/synthetic_torrent.py), [`scripts/fixtures/local_bt_seed.py`](../../scripts/fixtures/local_bt_seed.py) | Többepizódos szintetikus torrent (`build_multi`), `requested_pieces` követés és aggregálás, next-episode gate kliens | A meglévő SP-tesztprofilok alapértelmezett viselkedése változatlan |

**Kritikus invariánsok:**
- **Zéró új torrent / zéró új H&R:** az előtöltés sem DB-írást, sem trackerhívást, sem `add_torrent` hívást nem végez.
- **Szigorúan korlátos darabkeret:** a letöltött darabok száma legfeljebb `min(ceil(head_bytes / piece_size), max_pieces) + 1 + 6` (és soha nem fut túl a célfájl végén).
- **Aktív lejátszás elsőbbsége:** minden előtöltési határidő szigorúan későbbi az aktív stream darabjainál, és hiányos azonnali puffer mellett az előtöltés szünetel.
- **G0 prioritás-tisztaság:** leálláskor vagy kiéheztetés-védelmi szünetnél a be nem fejezett előtöltési darabok visszakapják a `_current_piece_priority` értéket.
- **Korlátos memóriahasználat (CR17):** minden állapot a `Torrent` példányon él (1 aktív terv/torrent, max. 64 progressz-kulcs 6 órás TTL-lel, max. 256 FIFO dedup-kulcs), és a torrent törlésével/leállásával felszabadul.

<!-- doc-anchor:doc-konfiguracio -->
<a id="doc-konfiguracio"></a>
## Konfiguráció

Minden beállítás opcionális és a `server/app/config.py`-ban él (migráció nincs):

| Környezeti változó | Alapérték | Korlátok | Jelentés |
|---|---|---|---|
| `NEXT_EPISODE_PREFETCH` | **`true`** | `bool` | Főkapcsoló; `false` mellett a funkció teljesen inaktív |
| `NEXT_EPISODE_PREFETCH_THRESHOLD` | `0.8` | `0.5 – 0.95` | Nézési arány, amelytől az előtöltés elindulhat |
| `NEXT_EPISODE_PREFETCH_HEAD_BYTES` | `12 MiB` | `> 0` | Előtölthető eleji bájtkeret |
| `NEXT_EPISODE_PREFETCH_MAX_PIECES` | `48` | `>= 4` | Előtölthető eleji darabszám felső korlátja |
| `NEXT_EPISODE_PREFETCH_MIN_BYTES` | `4 MiB` | `> 0` | Minimálisan kiszolgált bájt (próbák és rövid tekerések kiszűrése) |
| `NEXT_EPISODE_PREFETCH_MIN_SECONDS` | `20.0` | `> 0` | Minimálisan eltelt másodperc az első darabtól |
| `NEXT_EPISODE_PREFETCH_GRACE_SECONDS` | `30.0` | `>= 0` | Korlátos befejezési türelmi ablak lecsatlakozás / LAN-os EOF-pufferelés után (`0` = azonnali törlés) |

<!-- doc-anchor:doc-ellenorzes -->
<a id="doc-ellenorzes"></a>
## Tesztek és statikus ellenőrzés

- **Ruff (`ruff check .`):** `All checks passed!`
- **basedpyright:** `0 errors, 0 warnings, 0 notes`
- **Teljes pytest (`pytest tests`):** **1050 passed / 64 snapshot**, 0 hiba (ebből 35 célzott teszt a [`server/tests/test_next_episode_prefetch.py`](../../server/tests/test_next_episode_prefetch.py) fájlban).

A 35 célzott teszt lefedi:
- valós async `Stream._stream_inner` folyamatos `bytes=0-` lejátszást és darab közbeni lecsatlakozást (`yielded_bytes`);
- chunkolt Range-kérések `(playback_id, file_index)` szintű halmozását és back-to-back kegyidőt;
- elsőként és másodikként érkező tail-probe szűrését, valamint félúton folytatott (resume) nézést;
- rövid következő fájl `end_piece_index` korlátozását (`IndexError` elleni védelem);
- többstreames kiéheztetés-védelmi kaput a `have` bitfielden (0 darabonkénti natív `have_piece` hívás);
- a lecsatlakozáskori azonnali törlést `grace=0` mellett, a befejezésre adott `30 s`-os türelmi időt (befejezéskori azonnali takarítással és lejáratkori G0 prioritás-visszaállítással), az azonos fájl folytatását és az idegen fájlra váltáskori törlést, valamint a `RelayService` ébresztő időzítőjét és `relay_peer_retention` védelmét;
- a darabok indításkritikus sorrendjét (`start → tail edge → felirat → maradék head`);
- az almappás / epizódszámos feliratok (`Subs/01.ass`, `Subs/02.ass`) `SeriesInfo`-alapú előtöltését normál lejátszáskor (cache-frissítéssel) és a következő epizód előtöltésekor (TODO-03);
- az évadközi átlépést többévados csomagban (`S01E13 → S02E01`, számozott évadmappák, a `Season 02/Subs/01.ass` előtöltése), valamint azokat az eseteket, amikor szándékosan nem történik semmi (hiányzó köztes rész, évadjelzés nélküli egyévados csomag, két egyformán illeszkedő találat, `S00` különkiadás, többepizódos fájl — TODO-05);
- kész terv automatikus törlését és maratonnézéskor (Ep 1 → 2 → 3) az epizódonként egyszeri kiváltást;
- `resolve_next_episode_file` őröket és `imdb_id` továbbítást (mappa-évad, `Extras/` kizárás, anime `+1`, többepizódos fájl, film/egyfájlos no-op);
- feliratdarabok bevonását, TTL-takarítást, zéró `add_torrent` spy-t, párhuzamos szálstresszt és kikapcsolt no-op viselkedést.

<!-- doc-anchor:doc-meres -->
<a id="doc-meres"></a>
## Docker Desktop mérés (C0/C1 bizonyíték)

- **Image:** `stremhu-source:ne` (`sha256:a5cd281dc186a36470ff30cc6d3ace2d69982923c90acd6cc4d5a634a4912518`)
- **Karok:** `C0` = `NEXT_EPISODE_PREFETCH=false`, `C1` = `NEXT_EPISODE_PREFETCH=true` (azonos image, belső Docker-hálózat, 2×128 MiB többepizódos szintetikus torrent, 4 MiB darabméret, 8 szintetikus peer).
- **Tervek és nyers eredmények:** [`docs/feature/next-episode-prefetch/evidence/`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/tree/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/next-episode-prefetch/evidence)

### 1. `phase1-only` darab- és korlátbizonyíték (`ne_results_phase1only.jsonl`)

Paraméterek: `--phase1-only --bitrate-mbit 22 --buffer-s 8`, `fast` profil (`8 × 1 MB/s`, `20 ms` RTT), `tracker_interval = 10` s ([`ne_plan_phase1only.json`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/next-episode-prefetch/evidence/ne_plan_phase1only.json), [`ne_results_phase1only.jsonl`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/next-episode-prefetch/evidence/ne_results_phase1only.jsonl)):

| Futás | Kar / ism. | Kért Ep-2 darabok (összes peer uniója) | Ep-1 TTFB (s) | Ep-1 akadások (db / s) | Fel nem használt (B) | Seed elküldött (B) | App traceback |
|---|---|---|---|---|---|---|---|
| `C0-fast-4m-0-364944` | C0 / 0 | — (csak `0–31`) | 0,011 | 5 / 7,948 | 6 782 976 | 142 049 280 | 0 |
| `C1-fast-4m-0-8227e5` | C1 / 0 | **`32, 33, 34, 63`** | 3,250 | 4 / 7,605 | 22 740 992 | 158 007 296 | 0 |
| `C1-fast-4m-1-f886af` | C1 / 1 | — (csak `0–31`) | 2,086 | 6 / 8,353 | 4 784 128 | 140 050 432 | 0 |
| `C0-fast-4m-1-02f84c` | C0 / 1 | — (csak `0–31`) | 3,231 | 5 / 8,979 | 4 833 280 | 140 099 584 | 0 |

**Értékelés:**
- **C0 (mindkét ismétlés):** 0 db Ep-2 darab (`0–31`).
- **C1 / 0 (`8227e5`):** élő natív libtorrenttel igazoltan **pontosan** a 12 MiB head (`32, 33, 34`) és az 1 záró peremdarab (`63`) töltődött le, **0 db** darab a törzsből (`35–62`), az Ep-1 akadások nem romlottak (`4 / 7,605 s` vs C0 `5 / 7,948 s`), 0 app-traceback, 0 új torrent (`fixture.targets = 1`).
- **C1 / 1 (`f886af`):** a futás teljes ideje megegyezett a többi körrel (`samples = 29`, ~52 s — bőven a 20 s-os `min_seconds` felett), de a 80%-os pontra elfogytak az élő seed-kapcsolatok (lásd alább az ismert `origin/main` libtorrent-blokkolót; `tracker_announces = 1` maradt mind a 4 körben).

### 2. `continuous` és `chunked` kapu állapota (eredetileg blokkolva, azóta feloldva)

- **`continuous` ([`ne_results_continuous.jsonl`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/next-episode-prefetch/evidence/ne_results_continuous.jsonl)):** már a `C0` (`NEXT_EPISODE_PREFETCH=false`, `a8d789`) rep-0 futás is elbukott (`samples = 92`, ~160 s): Phase 1 lefutott (`134 217 728` B), majd Phase 2-ben `get_piece_data(32)` elérte a 120 s-os `relay_piece_timeout_seconds` korlátot, a stream 0 bájtnál bezárult → `RemoteProtocolError: received 0 bytes, expected 134217728`.
- **`chunked` ([`ne_results_chunked.jsonl`](https://github.com/Levfero/stremhu-source-VibeCodedEdition/blob/30f5576080be6ad6c165171f75b82649841c0193/docs/feature/next-episode-prefetch/evidence/ne_results_chunked.jsonl)):** a `C0` rep-0 futás (`82cf0d`) már Phase 1 legelején (`samples = 1`, ~1,5 s) `httpx` hibával elszállt (a chunked tesztkliens saját indulási hibája, külön vizsgálandó a kapu újraindításakor).
- **Akkori következmény:** a `NEXT_EPISODE_PREFETCH` alapértéke a seed-bontási viselkedés javításáig **`false`** maradt.
- **Blokkoló feloldva (#40):** a [relay seed-megtartás referencia](relay-seed-retention.md#doc-gate) Stage-2 Docker Desktop A/B kapuja (`RELAY_PEER_RETENTION=true`) `PASS`: a `continuous` és `chunked` futások 0 hibával és 0 tracebackkel lefutottak, a feloldott `prefetch_unblocked` kapun pedig `C1` (`NEXT_EPISODE_PREFETCH=true`) medián Ep-2 indulása **0,035 s** lett (TTFB **0,016–0,018 s**), szemben a `C0` **4,189 s**-os értékével (TTFB 0,776–2,187 s). Ezután a #41 mindkét kapcsolót alapértelmezetten bekapcsolta (TODO-02).

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok, ismert blokkoló és visszaállás

- **Megoldott blokkoló (`PRIO_0` + `is_finished` seed-bontás):** élő `/proc/net/tcp` vizsgálat igazolta egy `C0` (`NEXT_EPISODE_PREFETCH=false`) futás közben, hogy gyors 100%-seed rajon a 4 darabos `upstream` ablak idő előtti befejezésekor a libtorrent `is_finished = True` állapotba vált és `close_redundant_connections = True` miatt bontja a seedeket (`0 ESTABLISHED`, `20 TIME_WAIT` a `6900`-as porton). A javítás a #40-nel került a `main`-be ([relay seed-megtartás](relay-seed-retention.md)): a seed-kapcsolatokat csak aktív lejátszás alatt tartja meg, mert a globális `close_redundant_connections = False` a 300-as kapcsolati keret védelme miatt nem megengedett.
- **Szintetikus mérés:** valós trackerekkel és valódi kliensekkel (Stremio, Nuvio, Android TV, Kodi, VLC) történő próbakör még hátravan.
- **Hatókör-korlátok:** az animék alternatív `+1` heurisztikája nem folytonos számozásnál nem tölt elő semmit; az `ep+1` streamlista-/metaadat-előmelegítés továbbra sem része a funkciónak (a 30 perces SWR tracker-cache miatt a fájlszintű előtöltés a fő szűk keresztmetszet). Évadközi átlépés (TODO-05) kizárólag többévados csomagban, hiányzó köztes rész nélkül és pontosan egy egyértelmű `S+1, E01` találatnál történik.
- **Visszaállás:** `NEXT_EPISODE_PREFETCH=false` azonnali kikapcsolás; nincs adatbázis-migráció vagy perzisztált állapot, a branch commitja tisztán visszavonható.
