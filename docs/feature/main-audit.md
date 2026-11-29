---
doc_id: "feature-main-audit"
title: "Main teljesítményaudit — streamlista-feloldás és event loop"
kind: "audit"
status: "audit-with-fixes"
audience: ["developer", "ai-agent"]
tags: ["PA01-PA11", "performance", "event-loop", "cooperative", "series-parser", "stream-list"]
source_commit: "b9271843"
baseline: "main@b6ffb925 (PR and measurement B); s4pp1/stremhu-source@8c99c7d (feature origin)"
verification: "source at source_commit; backend Ruff, basedpyright and full pytest (932 passed); offline benchmark scripts/benchmark_pa_stream_list.py, B (main@b6ffb925) vs C, rotated B,C,C,B, 7 reps, on Windows and in local Docker (--network none, 2 CPU / 2 GiB); output fingerprints identical over 12 runs; offline Docker smoke test of the C image; 2026-11-28"
structure_reviewed: "2026-11-28"
related_docs: ["docs/feature/stream-performance.md", "docs/feature/stability-and-optimization.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/common/async_utils.py", "server/app/modules/torrent_streams/service.py", "server/app/modules/torrent_streams/utils/series_parser.py", "server/app/modules/stremio/service.py", "server/tests/test_stream_list_cooperative.py", "scripts/benchmark_pa_stream_list.py"]
---

# Main teljesítményaudit — streamlista-feloldás és event loop

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Audit javításokkal a `perf/main-audit` ágon (`b9271843`), a `main`-be még nincs beolvasztva. A PA01–PA04 javítva és mérve, a PA05, PA06 és PA10 nyitott, a PA07–PA09 mérve, de nem módosítva.

**Kapcsolódó:** [Streamgyorsítás (SP01–SP10)](stream-performance.md) · [Stabilitási munkacsomag (CR01–CR19)](stability-and-optimization.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és eredmény](#doc-cel)
- [Hatókör és módszer](#doc-hatokor)
- [Diffmátrix](#doc-diffmatrix)
- [Megállapítások](#doc-megallapitasok)
- [Futási út](#doc-futasi-ut)
- [Érintett modulok és kritikus invariánsok](#doc-invariansok)
- [Mérés](#doc-meres)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok és nyitott pontok](#doc-korlatok)
- [Visszaállás](#doc-visszaallas)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és eredmény

**Cél:** a `main` mélyreható teljesítményauditja, mért javítással ott, ahol a kimenet változatlan marad. A korábbi SP- és CR-munkát (indulás, relay, trackerkeresés, cache, WAL) az audit nem ismétli meg.

**Fő megállapítás:** a Stremio-streamlista feloldása egyetlen szinkron blokkban futott az event loopon. Ez forrásonként névtisztítást (kb. 50 attribútumminta egymás után), fájlfaépítést, feliratillesztést és tokenaláírást jelentett. Egy 300 találatos sorozatlistánál a loop kb. 300 ms-ig semmi mást nem szolgált ki, a futó streamek darabküldését sem. Ugyanez történik a lejátszó „következő epizód” előtöltésénél is, lejátszás közben.

**Eredmény (B = `main@b6ffb925`, C = ez az ág):**

| | Windows (fejlesztői gép) | Docker, 2 CPU / 2 GiB |
|---|---|---|
| Az event loop leghosszabb kimaradása, medián | 62–452 ms → **7–10 ms** | 57–340 ms → **6–9 ms** |
| Falióraidő, hideg kérés | −13% … +1% | −11% … +1% |
| Falióraidő, következő epizód | sorozat −12%, anime **−85%** | sorozat −13%, anime **−80%** |
| SQL-utasítás kérésenként | 21 → 21 | 21 → 21 |
| Kimenet | bájtra azonos (ujjlenyomat, 12 futás) | ugyanaz |

<!-- doc-anchor:doc-hatokor -->
<a id="doc-hatokor"></a>
## Hatókör és módszer

- **Átnézett utak:**
  - streamlista: `StremioService.get_streams` → `TorrentStreamsService.find_by_imdb` → `TorrentStream.from_imdb_id` → `StreamFileResolver`, `SeriesParser`, `parse_torrent_name`;
  - utófeldolgozás: szűrés, rendezés, összevonás, okos szűrő, Stremio-formázás;
  - stream-kiszolgálás (`stream/router.py`, `relay/entities.py`, `relay/service.py`), katalóguskeresés.
- **Profilozás:** offline, cProfile-lal, valódi eldobható SQLite-adatbázissal (alapértelmezett preferenciák és attribútumok, teljes preferenciasorrend, két kizárás). A tracker, a relay, a beállítások és a TVDB csonkolva, hálózat és élő tracker nélkül.
- **Mérés:** [`scripts/benchmark_pa_stream_list.py`](../../scripts/benchmark_pa_stream_list.py), a módszer a szkript fejlécében. Szintetikus források, nevük torrentenként egyedi:
  - film: 300 torrent, 4 fájl;
  - sorozat: 300 évadcsomag (11 epizód, 11 felirat, minta, nfo);
  - anime: 100 batch (100 fájl).
- **Esetek:**
  - `cold`: üres névgyorsítótár;
  - `next_episode`: az előző epizód kérése után, amely nem számít bele a mintába.
- **Kérésenkénti metrikák:**
  - falióraidő;
  - a loop leghosszabb kimaradása (1 ms-onként ébredő ticker);
  - SQL-utasítások száma;
  - GC-gyűjtések;
  - kimeneti ujjlenyomat SHA-256-tal (tokentartalom a véletlen playback ID nélkül, név, leírás, behaviourHints, feliratok URL nélkül).

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Diffmátrix

| Viselkedés | Upstream `8c99c7d` | Fork `main@b6ffb925` | Ez az ág |
|---|---|---|---|
| Streamlista-feloldás | szinkron ciklus az event loopon | ugyanaz (bővebb feloldóval: anime, tartalékkeresés, feliratillesztés) | kooperatív, 5 ms-os időszeletekben, az event loopon |
| `SeriesParser` névtisztítása | konstruktorban, mohón | ugyanaz; a `clean_torrent_name` 4096-os LRU-val | lusta; a `parse()` eredménye 16 384-es LRU-ban |
| Összevonás kulcsa | — (fork-funkció) | minden streamre tisztított név | tisztított név csak info hash nélkül (az egyetlen eset, ahol kulcs) |
| Stremio-formázás | szinkron lista | szinkron lista | kooperatív ciklus |
| Szűrés, rendezés | event loopon | event loopon, 21 SQL (N+1) | változatlan; a szakaszhatárokon kooperatív átadás |

A PR-diff baseline-ja a `main` (`b6ffb925`). A funkcióeredet baseline-ja az upstream `8c99c7d`: ott ugyanez a szinkron minta él, így a javítás elve upstreamre is átvihető, a fork bővebb feloldója miatt azonban nem egy az egyben.

<!-- doc-anchor:doc-megallapitasok -->
<a id="doc-megallapitasok"></a>
## Megállapítások

<!-- doc-anchor:pa01 -->
<a id="pa01"></a>
### PA01 — A streamlista-feloldás egyben fut az event loopon (javítva)

- **Bizonyíték:** a B-n a loop leghosszabb kimaradása megegyezik a kérés falióraidejével: Windowson 62–452 ms, Dockerben 57–340 ms. A profil szerint a kérés idejének 60–97%-a a `resolve_streams` ciklus.
- **Javítás:** a két feloldó ciklus (IMDb és név szerinti tartalék), a szűrés/rendezés/összevonás szakaszhatárai és a Stremio-formázás közös `CooperativeSlice`-on át, 5 ms-onként adja át a loopot.
  - Az átadás 0 s-os időzítőn át történik, nem `sleep(0)`-lal. A `sleep(0)` a folytatást rögtön sorba állítja, ezért a közben I/O vagy időzítő által felébresztett taskok (pl. egy streamküldő) csak a következő szelet után futnának. Mérve: így a ticker csak minden második szeletnél futott, kb. 18 ms helyett 9 ms-onként.
  - Egy szelet legfeljebb a keret és egy forrás feloldási ideje. Ez lassabb gépen is korlátos, mert az idő- és nem elemszám-alapú.
- **Miért nem munkaszál?** Lásd [PA08](#pa08): a szálas változat aktív loop mellett GIL-váltásokkal pazarolt. A DB-munka pedig a [PA06](#pa06) miatt nem mehet szálra.

<!-- doc-anchor:pa02 -->
<a id="pa02"></a>
### PA02 — A `SeriesParser` minden fájlnevet újratisztít (javítva)

- **Bizonyíték:**
  - A `clean_torrent_name` nevenként kb. 35 µs: 51 attribútumminta egymás utáni `sub`-ja. Ez a profilban sorozatnál az idő 44%-a, animénél 59%-a.
  - A meglévő 4096-os cache nagy listánál (100 × 100 fájl) kiürül, ezért az anime következő epizódja ugyanolyan lassú volt, mint a hideg kérés: 447 ms.
- **Javítás:** a `parse()` eredménye a (név, kontextusévadok, standalone jelző) hármas tiszta függvénye.
  - A modulszintű LRU legfeljebb 16 384 bejegyzést tart; a tisztítás csak gyorsítótár-tévesztéskor fut (`cached_property`).
  - A hívó mindig friss listát kap.
  - Mért memória teljes kapacitáson kb. 5–5,6 MiB a nevek nélkül (310–356 B/bejegyzés); a nevekkel együtt legfeljebb kb. 8 MiB.
- **Hatás:** az anime következő epizódja 450 → 67 ms (Windows), a sorozaté 137 → 120 ms. A katalóguskeresés is ugyanezt a tárat használja ([PA10](#pa10)).

<!-- doc-anchor:pa03 -->
<a id="pa03"></a>
### PA03 — Az összevonás feleslegesen tisztít nevet (javítva)

- **Bizonyíték:** a `_deduplicate_torrent_streams` minden streamre kiszámolta a tisztított fájlnevet, de az csak info hash nélkül kulcs. A cProfile szerint a hideg filmlistánál 17 ms.
- **Javítás:** a tisztított név csak hash nélküli streamnél készül. Pontosan ugyanaz az eredmény, mert a `clean_torrent_name` tiszta függvény. A hideg filmlista falióraideje ettől −13%.

<!-- doc-anchor:pa04 -->
<a id="pa04"></a>
### PA04 — A Stremio-formázás egyben fut (javítva)

- **Bizonyíték:** a `from_imdb_torrent_stream` 300 streamre a cProfile szerint 37 ms. A formázás névtisztítást, címkézést és behaviourHints-építést jelent.
- **Javítás:** a ciklus ugyanazzal az időszelettel ad át. A kimenet változatlan.

<!-- doc-anchor:pa05 -->
<a id="pa05"></a>
### PA05 — 21 SQL-utasítás kérésenként, N+1 betöltéssel (nyitott)

- **Bizonyíték:** az SQL-számláló kérésenként 21 utasítást mutat, mind az event loopon. Ebből:
  - a felhasználói preferenciadefiníciók lusta betöltése: 1 + 2 × 9;
  - a kizárások: 1;
  - a preferencialista: 1.

  Közvetlen mérés (sorozat, Windows): szűrés 3,6 ms, rendezés 5,3 ms, ebből `preferences.get_list` 1,1 ms.
- **Döntés:** ebben az ágban nem módosul, csak a szakaszhatárokon ad át a loop.
  - Az előtöltés (`selectinload`) minden API-kulcsos kérés felhasználó-betöltését megváltoztatná.
  - A munkaszálra helyezés a PA06 miatt kockázatos.
  - Külön, mért módosításként érdemes elővenni.

<!-- doc-anchor:pa06 -->
<a id="pa06"></a>
### PA06 — A megosztott streamlekérés a kezdeményező kérés Sessionjét használja (nyitott, statikus hipotézis)

- **Megfigyelés:**
  - A `Singleflight` a streamlekérést shieldelt háttértaskként futtatja, amely a kezdeményező kérés megszakadása után is fut.
  - Közben a kezdeményező kérés Sessionjét használja: a szűrés és a rendezés lusta betöltései, a beállításolvasás.
  - A kérés függőség-lezárása (`get_db`) eközben bezárhatja a Sessiont.
- **Ma ez a gyakorlatban védett:** a szinkron DB-munka az event loopon fut, ezért a lezárás nem indulhat el közben.
- **Bizonyítottság:** nem reprodukált.
- **Következmény és javaslat:**
  - DB-munkát ezen az úton csak akkor szabad szálra tenni, ha a megosztott task saját, izolált Sessiont kap.
  - Ugyanez a biztonságos javítás, ha a hiba egyszer előjönne.

<!-- doc-anchor:pa07 -->
<a id="pa07"></a>
### PA07 — A névtisztítás 51 egymás utáni regexe (mérve, elvetve)

- **Mikromérés:**
  - A minták költsége egyenletes, mintánként kb. 0,7–1 µs, vagyis főleg hívási többlet.
  - Kisbetűs szövegre kis-nagybetű-érzékeny mintákkal csak −17%.
  - Az egyetlen alternációba vont minták nem azonos szemantikájúak: a sorrendi csere más egymást átfedő találatokat törölne.
- **Döntés:** pontos (eredményt nem változtató) gyorsítás itt nincs, ezért helyette a gyorsítótár ([PA02](#pa02)) és a felesleges hívások elhagyása ([PA03](#pa03)) készült.

<!-- doc-anchor:pa08 -->
<a id="pa08"></a>
### PA08 — Munkaszálas kiszervezés (mérve, elvetve)

- **Kipróbált változat:** a feloldás, az összevonás és a formázás `owned_to_thread`-del, session nélküli pillanatképpel.
- **Mérés:** ugyanazzal a terheléssel készült, a munkajegyzet korábbi mérőjével (nem a commitolt szkripttel).
  - Az event loop kimaradása 9–12 ms lett.
  - Aktív loop mellett a falióraidő nőtt. Windowson +3,5…+7%. Linux-konténerben 1 ms-os tickerrel: film +40% (+31 ms), sorozat +11%, anime +8%. 10 ms-os tickerrel a film +17%.
  - Ticker nélkül a falióraidő azonos maradt.
  - A többlet CPU-kvóta nélkül is ugyanakkora volt.
- **Ok:** GIL-konvoj. Minden loop-ébredés kényszerített GIL-váltás a CPU-igényes szál és a loop között.
- **Döntés:** a kooperatív megoldás ugyanazt (vagy jobbat) adja többlet nélkül, és a Session sem hagyja el a loopot. A kódbázis feliratkonverziója (`ass_to_vtt_cooperative`) ugyanezt a mintát követi.

<!-- doc-anchor:pa09 -->
<a id="pa09"></a>
### PA09 — Kisebb tételek (mérve, nem módosítva)

- Az `is_video` (`content_types`) fájlonként fut, a feloldás kb. 4%-a.
- A tokenaláírás (itsdangerous, HMAC) a feloldás kb. 5–8%-a.
- A token azokra a streamekre is elkészül, amelyeket az okos szűrő később levág.
- A tételek kicsik; a lusta tokenkészítés a `TorrentStream` szerkezetét érintené.

<!-- doc-anchor:pa10 -->
<a id="pa10"></a>
### PA10 — Katalóguskeresés az event loopon (nyitott, nem mérve)

- A `catalogs_service` névkeresése torrentenként és videófájlonként `SeriesParser`-t hív az event loopon.
- A [PA02](#pa02) tára itt is segít, a kooperatív átadás azonban még nincs bekötve.
- Csak bekapcsolt katalóguskeresésnél fut; külön mérendő.

<!-- doc-anchor:pa11 -->
<a id="pa11"></a>
### PA11 — Stream-kiszolgálás és relay (átnézve, nincs új megállapítás)

- A stream-végpont a DB-olvasást, a torrentlétrehozást és a playback-előzményt már munkaszálon vagy háttérben végzi (CR- és SP-munka).
- A relay prioritásfrissítése `owned_to_thread`-del fut, a darabolvasás egyesített taskokkal, a küldés 1 MiB-os szeletekben.
- Statikus átnézés, futtatás nélkül; az SP- és CR-mérések érvényesek.

<!-- doc-anchor:doc-futasi-ut -->
<a id="doc-futasi-ut"></a>
## Futási út

```mermaid
sequenceDiagram
    participant L as Event loop (kérés-task)
    participant O as Más taskok (streamküldés, kérések)
    participant DB as Kérés Session
    L->>L: trackerforrások (async, prefetch)
    loop forrásonként
        L->>L: from_imdb_id (tisztítás LRU-ból, fájlfa, felirat, token)
        L-->>O: 5 ms után átadás (0 s-os időzítő)
    end
    L->>L: Tech Info dúsítás (async)
    L-->>O: átadás, ha letelt a keret
    L->>DB: szűrés (preferenciák, kizárások)
    L-->>O: átadás, ha letelt a keret
    L->>DB: rendezés (lusta preferenciabetöltés)
    L-->>O: átadás, ha letelt a keret
    L->>L: összevonás (tisztított név csak hash nélkül), okos szűrő
    loop streamenként
        L->>L: Stremio-formázás
        L-->>O: 5 ms után átadás
    end
```

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Érintett modulok és kritikus invariánsok

| Modul | Változás |
|---|---|
| [`app/common/async_utils.py`](../../server/app/common/async_utils.py) | `CooperativeSlice`: idő alapú keret, átadás 0 s-os időzítőn át |
| [`torrent_streams/service.py`](../../server/app/modules/torrent_streams/service.py) | kooperatív feloldás és tartalékfeloldás, átadás a szakaszhatárokon, lusta összevonási kulcs |
| [`torrent_streams/utils/series_parser.py`](../../server/app/modules/torrent_streams/utils/series_parser.py) | `parse()` eredménytár, lusta `name_lower` |
| [`stremio/service.py`](../../server/app/modules/stremio/service.py) | kooperatív Stremio-formázás |

**Invariánsok:**
- **Egyezés:** a kimenet és a sorrend bájtra azonos; ezt a mérés ujjlenyomata minden futásban ellenőrzi.
- **Szál nélkül:** minden munka az event loopon fut, szál nélkül. A kérés Sessionje és a felhasználó ORM-kapcsolatai nem kerülnek másik szálra ([PA06](#pa06)).
- **Megszakítás:** az átadási pontokon a task megszakítható. Megszakításkor a részeredmény eldobódik, cache-be nem kerül, mert a `put_if_revision` csak kész eredménnyel fut.
- **Gyorsítótár-kulcs:** a `parse()` kulcsa a (név, kontextus vagy `None`, jelző). A `None` és a `[]` külön kulcs, a visszaadott lista mindig friss másolat.
- **Korlátok:** az LRU mérete rögzített (16 384), a szeletkeret 5 ms.

<!-- doc-anchor:doc-meres -->
<a id="doc-meres"></a>
## Mérés

- **Környezet:**
  - fejlesztői gép: 8 magos asztali CPU, Windows 11, Python 3.12.10;
  - helyi Docker Desktop, internet nélkül: `--network none --cpus 2 --memory 2g`, Python 3.12.16;
  - csomagok: pydantic 2.14.4, SQLAlchemy 2.1.9, itsdangerous 2.2.0, content-types 0.5.7.
- **Image-ek** (`--pull`-lal, friss alapképpel):
  - B: `main@b6ffb925`;
  - C: ez az ág.
- **Futtatás:** B, C, C, B sorrendben, futásonként 7 ismétlés esetenként. A táblázat a futásmediánok mediánja.
- **Eredményfájlok:** [`main-audit/results/`](main-audit/results/).
- **Zaj:** a változatlan B ismételt futása 1–3%.

**Windows, 1 ms-os ticker:**

| Eset | Falióra B → C | Loop-kimaradás B → C (C max.) |
|---|---|---|
| film, hideg | 87,2 → 75,7 ms (−13,2%) | 87,0 → 8,9 ms (38,4) |
| film, következő | 62,6 → 63,0 ms (+0,6%) | 62,4 → 8,9 ms (9,6) |
| sorozat, hideg | 296,2 → 295,6 ms (−0,2%) | 296,1 → 8,8 ms (39,9) |
| sorozat, következő epizód | 136,6 → 119,7 ms (−12,4%) | 136,3 → 6,7 ms (10,4) |
| anime, hideg | 452,7 → 456,8 ms (+0,9%) | 452,4 → 9,7 ms (10,2) |
| anime, következő epizód | 450,3 → 67,0 ms (−85,1%) | 450,1 → 8,5 ms (9,2) |

**Docker, 2 CPU / 2 GiB, 1 ms-os ticker:**

| Eset | Falióra B → C | Loop-kimaradás B → C (C max.) |
|---|---|---|
| film, hideg | 75,8 → 67,8 ms (−10,5%) | 75,8 → 7,2 ms (39,3) |
| film, következő | 57,3 → 57,9 ms (+1,0%) | 57,2 → 7,2 ms (8,4) |
| sorozat, hideg | 245,4 → 244,2 ms (−0,5%) | 245,4 → 7,8 ms (41,2) |
| sorozat, következő epizód | 133,6 → 116,0 ms (−13,2%) | 133,5 → 8,2 ms (10,5) |
| anime, hideg | 339,5 → 343,4 ms (+1,2%) | 339,4 → 8,7 ms (45,1) |
| anime, következő epizód | 338,1 → 66,0 ms (−80,5%) | 338,1 → 6,1 ms (8,7) |

**Mellékhatás-jellemzés** (Docker, egy-egy futás, falióra B → C):
- **10 ms-os ticker:**
  - film −9%;
  - sorozat −1% (hideg), −13% (következő epizód);
  - anime +4% (hideg), −80% (következő epizód).
- **Ticker nélkül:** film −7% / +5%, sorozat +1% / −16%, anime +4% / −80%.
- **Egyszeri futás zaja:** kb. ±5%.

**Elfogadás:**
- A kimenet és az SQL-szám azonos.
- A loop-kimaradás a mérési zajon messze túl csökkent (kb. 10–50×).
- A falióra-romlás legfeljebb a zaj nagyságrendje. Az egyetlen tartós többlet az anime hideg eset +1…+4%-a (kb. 4–14 ms): a 10 000 bejegyzéses első feltöltés adminisztrációja.
- A ritka, kb. 40–45 ms-os maximum a gen2 GC; mindkét image-en jelen van, B-n a 340 ms-os blokkon belül.

**A/B/C:**
- **A (upstream):** erre az útra N/A. A feloldó más, és a mérő a fork API-jait használja.
- **B:** ugyanaz a commit, mint a C előtte-mérése (`main@b6ffb925`).

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

- [`tests/test_stream_list_cooperative.py`](../../server/tests/test_stream_list_cooperative.py):
  - **gyorsítótár:** a kontextus és a jelző nem keveredik, a visszaadott listák függetlenek;
  - **átadási sorrend:** az átadás után a közben felébresztett task fut előbb (`sleep(0)`-lal elbukna);
  - **kooperativitás:** a feloldás és a formázás 30 × 15 ms-os elemnél sem állítja meg a loopot 100 ms-nál tovább. A javítás előtti kódon 0,467 s egybefüggő kimaradással bukik el.
- **Backend:** Ruff hibátlan, basedpyright 0 hiba, teljes `pytest tests` **932 passed** / 64 snapshot.
- **Helyi Docker** (C image, `--network none`, eldobható kötet):
  - health, regisztráció, manifest, film- és sorozat-streamkérés: mind 200;
  - nincs traceback vagy unhandled hiba;
  - `docker stop` rendezetten, exit 0.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok és nyitott pontok

- **Szerveren nem mérve.** A felhasználó szerverének régebbi laptop-CPU-ján a B blokkjai várhatóan 2–3× hosszabbak; ez hipotézis. A C kimaradása időkeret-alapú, így ott is kb. 5 ms és egy forrás feloldási ideje marad.
- **Hideg kérésen a CPU-munka nem lett kevesebb,** csak szét van osztva. A hideg streamlista falióraideje lényegében változatlan, a nyereség a loop válaszkészsége és a következő epizód.
- **Nyitott tételek:**
  - [PA05](#pa05): N+1 lekérdezések;
  - [PA06](#pa06): a megosztott task Sessionje;
  - [PA10](#pa10): katalóguskeresés.
- **Upstream:** a javítás elve átvihető, de a fork bővebb feloldója miatt nem egy az egyben.

<!-- doc-anchor:doc-visszaallas -->
<a id="doc-visszaallas"></a>
## Visszaállás

A `b9271843` commit visszavonása elég: nincs migráció, konfigurációváltozás vagy API-változás. A gyorsítótár csak memóriában él.
