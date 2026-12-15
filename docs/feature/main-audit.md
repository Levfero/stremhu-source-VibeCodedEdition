---
doc_id: "feature-main-audit"
title: "Main teljesítményaudit — streamlista-feloldás és event loop"
kind: "audit"
status: "audit-with-fixes"
audience: ["developer", "ai-agent"]
tags: ["PA01-PA11", "performance", "event-loop", "cooperative", "series-parser", "stream-list", "stream-profile", "n-plus-one", "catalog-search"]
source_commit: "45d24602"
baseline: "main@b6ffb925 (PA01-PA04 PR and measurement B); perf/main-audit@831e6df0 (PA05/PA06 PR and before-measurement); main@249bde35 (PA10 PR and before-measurement); s4pp1/stremhu-source@8c99c7d (feature origin)"
verification: "PA01-PA04 (b9271843): Ruff, basedpyright, pytest 932 passed; benchmark B (main@b6ffb925) vs C, rotated B,C,C,B, 7 reps, Windows and local Docker (--network none, 2 CPU / 2 GiB), fingerprints identical over 12 runs; offline Docker smoke; 2026-11-28. PA05/PA06 (d1e8b97d, squashed into perf/main-audit as source_commit 1883af3a with identical server and script trees): Ruff, basedpyright, pytest 936 passed; PA06 reproduced on 831e6df0 and its regression test fails there; benchmark 831e6df0 vs d1e8b97d, rotated, 7 reps, Windows and local Docker, fingerprints identical over 8 runs; offline Docker smoke; 2026-11-29. PA10 (source_commit): Ruff, basedpyright, pytest 937 passed; catalog benchmark scripts/benchmark_pa_catalog_search.py, main@249bde35 vs source_commit, rotated, 7 reps, Windows and local Docker, fingerprints identical over 8 runs; the new cooperative catalog test fails on 249bde35; offline Docker smoke; 2026-11-29"
structure_reviewed: "2026-11-29"
related_docs: ["docs/feature/stream-performance.md", "docs/feature/stability-and-optimization.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/common/async_utils.py", "server/app/modules/torrent_streams/service.py", "server/app/modules/torrent_streams/profile.py", "server/app/modules/torrent_streams/utils/series_parser.py", "server/app/modules/stremio/service.py", "server/app/modules/stremio/catalogs_service.py", "server/tests/test_stream_list_cooperative.py", "server/tests/test_stream_profile.py", "scripts/benchmark_pa_stream_list.py", "scripts/benchmark_pa_catalog_search.py"]
---

# Main teljesítményaudit — streamlista-feloldás és event loop

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Audit javításokkal.
> - A PA01–PA06 a `main`-ben van (`249bde35`, #26, benne a #27):
>   - PA01–PA04: javítva és mérve (`b9271843`);
>   - PA05 és PA06: javítva és mérve (`d1e8b97d`); a PA06 a javítás előtt reprodukálva.
> - A PA10 javítva, mérve és beolvasztva a `main`-be (`b542e73c`, #28); az eredményfájlok a [`main-audit/results/`](main-audit/results/) könyvtárban találhatók (`pa10-*`).
> - A PA07–PA08 mérve, elvetve; a PA09 a `perf/pa09-lazy-token-is-video` ágon implementálva és mérve ([részletek](pa09-lazy-token-is-video.md)).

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

**Első lépés, PA01–PA04 (B = `main@b6ffb925`, C = `perf/main-audit`):**

| | Windows (fejlesztői gép) | Docker, 2 CPU / 2 GiB |
|---|---|---|
| Az event loop leghosszabb kimaradása, medián | 62–452 ms → **7–10 ms** | 57–340 ms → **6–9 ms** |
| Falióraidő, hideg kérés | −13% … +1% | −11% … +1% |
| Falióraidő, következő epizód | sorozat −12%, anime **−85%** | sorozat −13%, anime **−80%** |
| SQL-utasítás kérésenként | 21 → 21 | 21 → 21 |
| Kimenet | bájtra azonos (ujjlenyomat, 12 futás) | ugyanaz |

**Második lépés: a streamlista DB-bemenete pillanatképben ([PA05](#pa05), [PA06](#pa06)).** Előtte = `perf/main-audit@831e6df0`, utána = `d1e8b97d` (#27):

| | Windows | Docker, 2 CPU / 2 GiB |
|---|---|---|
| SQL-utasítás kérésenként | 21 → **6** (a preferenciák számától független) | 21 → **6** |
| Falióra | −0,2 … −1,7% (zajon belül) | −0,1 … −4,5% |
| Az event loop leghosszabb kimaradása, medián | 6–9 ms → 6–9 ms | 6–9 ms → 6–9 ms |
| Megszakított kezdeményezőhöz csatlakozó kérés | `DetachedInstanceError` (500) → 200 (regressziós teszt) | nem futott: a teszt a pytest része, Windowson |
| Kimenet | bájtra azonos (ujjlenyomat, 4 futás) | ugyanaz (4 futás) |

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
| Szűrés, rendezés | event loopon, lusta preferenciabetöltéssel | event loopon, 21 SQL (N+1) | `StreamProfile` pillanatképből, DB nélkül; a beolvasás 6 SQL, munkaszálon (#27) |
| Katalógus névkeresésének szűrése | nincs névkeresés, csak `t-<torrent_id>` | `SeriesParser` torrentenként és videófájlonként, egy blokkban az event loopon | kooperatív, ugyanazzal az 5 ms-os időszelettel (`perf/catalog-search-cooperative`) |
| Megosztott streamlekérés bemenete | nincs megosztott streamlekérés (Singleflight) | a kezdeményező kérés Sessionje és ORM-felhasználója | Session nélküli `StreamProfile`; csatlakozó kérés nem olvas DB-t (#27) |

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
- **Miért nem munkaszál?** Lásd [PA08](#pa08): a szálas változat aktív loop mellett GIL-váltásokkal pazarolt. A DB-munka a [PA05](#pa05)/[PA06](#pa06) javítása óta egyetlen rövid, munkaszálas olvasás a kérés élete alatt; a CPU-munka a loopon marad.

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
### PA05 — 21 SQL-utasítás kérésenként, N+1 betöltéssel (javítva)

- **Bizonyíték:** az SQL-számláló kérésenként 21 utasítást mutatott, mind az event loopon. Ebből:
  - a felhasználói preferenciadefiníciók lusta betöltése: 1 + 2 × 9;
  - a kizárások: 1;
  - a preferencialista: 1.

  Közvetlen mérés (sorozat, Windows): szűrés 3,6 ms, rendezés 5,3 ms, ebből `preferences.get_list` 1,1 ms.
- **Javítás** (#27): a streamlista teljes DB-bemenete egy beolvasással, a `StreamProfile` pillanatképbe kerül ([`torrent_streams/profile.py`](../../server/app/modules/torrent_streams/profile.py), `TorrentStreamsService.read_stream_profile`).
  - **Beolvasás:** a felhasználó kapcsolatai `selectinload`-dal jönnek (kizárások, preferenciadefiníciók három szinten), mellé a preferencialista és az app URL.
  - **Helye:** a beolvasás munkaszálon fut (`owned_to_thread`), amíg a kérés vár rá. A szűrés, a rendezés és az okos szűrő már csak a pillanatképből dolgozik.
  - **Hatókör:** az előtöltés csak a streamlista útján fut. Az API-kulcsos felhasználó-betöltés (`ApiKeyGuard`) és más kérések változatlanok.
  - **Szemantika:** a rangsor és a kizárási térképek ugyanazzal a rendezéssel és ugyanazokkal az alapértékekkel készülnek, mint korábban.
- **Hatás:**
  - 21 → 6 utasítás, a preferenciák számától függetlenül; a teszt 1 és 9 preferenciával is 6-ot vár.
  - A falióra és a loop-kimaradás a zajon belül maradt ([Mérés](#doc-meres)).
  - A kimenet bájtra azonos.

<!-- doc-anchor:pa06 -->
<a id="pa06"></a>
### PA06 — A megosztott streamlekérés a kezdeményező kérés Sessionjét használta (javítva, reprodukálva)

- **Megfigyelés:**
  - A `Singleflight` a streamlekérést shieldelt háttértaskként futtatja, amely a kezdeményező kérés megszakadása után is fut.
  - A task a kezdeményező kérés Sessionjét és ORM-felhasználóját használta: API-kulcs a token-URL-ekhez, lusta kapcsolatok a szűréshez és a rendezéshez, beállításolvasás.
- **Reprodukálva:** az audit első változatában ez még statikus hipotézis volt, és az az állítás, hogy a gyakorlatban védett, téves.
  - A FastAPI (0.165) megszakításkor is lefuttatja a függőség lezárását, shieldelt munkaszálon. A `db_session` ilyenkor visszagörget, ezért minden betöltött objektum lejár, majd bezár, ezért minden objektum leválik.
  - **Hibaút:** ugyanaz a felhasználó a keresés alatt újra kéri a címet, például visszalép, majd újra megnyitja. Az új kérés a még futó közös taskhoz csatlakozik. A task a trackerválasz után az első felhasználóolvasásnál `DetachedInstanceError`-ral elbukik: a kliens 500-at kap, és a cache sem töltődik.
  - **Kontroll:** megszakítás nélkül ugyanez a kérés 200.
  - **Szálverseny:** a lezárás és a task munkaszálas beállításolvasása (`owned_to_thread(get_app_url)`) ugyanazon a Sessionön két szálon is futhatott. A Session nem szálbiztos.
- **Javítás** (#27):
  - **Pillanatkép:** a DB-bemenet a kérés élete alatt, a `get_streams`-ben kerül `StreamProfile`-ba ([PA05](#pa05)). A közös task csak a pillanatképet kapja, Sessiont és ORM-objektumot nem.
  - **Gyártók:** a `TorrentStream` gyártói felhasználó helyett `api_key`-t kapnak.
  - **Csatlakozó kérés:** a futó azonos lekéréshez csatlakozó kérés nem olvas pillanatképet; a vizsgálat és a `run` között nincs await.
  - **Újbóli cache-vizsgálat:** a beolvasás után a kérés újra megnézi a cache-t. Két, közel egy időben érkező azonos kérés így továbbra is egyetlen keresést indít.
- **Teszt:** [`test_stream_profile.py`](../../server/tests/test_stream_profile.py), `test_request_joining_a_cancelled_initiators_search_still_gets_the_streams`.
  - Valódi FastAPI-kérés, amely a trackerkeresés közben megszakad; a második kérés csatlakozik a közös taskhoz, és 200-at kap az összes streammel.
  - A javítás előtti kódon (`831e6df0`) `DetachedInstanceError`-ral bukik el.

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

- **Branch-állapot (2026-12-15):** a `perf/pa09-lazy-token-is-video` ágon implementálva és mérve (lusta tokenaláírás a service-határon + O(1) videó-ellenőrzés); részletek és mérési eredmények a [PA09 feature-referenciában](pa09-lazy-token-is-video.md). A `main`-be még nincs beolvasztva.

- Az `is_video` (`content_types`) fájlonként fut, a feloldás kb. 4%-a.
- A tokenaláírás (itsdangerous, HMAC) a feloldás kb. 5–8%-a.
- A token azokra a streamekre is elkészül, amelyeket az okos szűrő később levág.
- A tételek kicsik; a lusta tokenkészítés a `TorrentStream` szerkezetét érintené.

<!-- doc-anchor:pa10 -->
<a id="pa10"></a>
### PA10 — Katalóguskeresés az event loopon (javítva)

- **Megfigyelés:** a `catalogs_service` névkeresése a trackerválasz után a találatokat epizódjelzés alapján szűri. A szűrő torrentenként a nevet, filmkeresésnél pedig minden videófájlt is `SeriesParser`-rel elemez. Mindez egy blokkban futott az event loopon. Csak bekapcsolt katalóguskeresésnél fut.
- **Bizonyíték** (`main@249bde35`, [`scripts/benchmark_pa_catalog_search.py`](../../scripts/benchmark_pa_catalog_search.py), Windows): 300 filmtalálat hideg névgyorsítótárral 106 ms-ig egyben megállította a loopot. 300 sorozatcsomag 15 ms, 100 anime-batch 13 ms. Meleg tárral ([PA02](#pa02)) mindhárom 1 ms alatti.
- **Javítás** (`perf/catalog-search-cooperative`): a szűrőciklus minden torrent előtt a közös `CooperativeSlice`-on át adja át a loopot, ha az 5 ms-os keret letelt. A kimenet és a sorrend változatlan.
- **Hatás:**
  - A loop-kimaradás Windowson 105,7 → 5,3 ms (film), 14,9 → 5,1 ms (sorozat), 12,5 → 5,1 ms (anime); Dockerben 79,6 → 6,3 ms, 13,8 → 6,1 ms, 9,9 → 6,2 ms.
  - A falióra hideg esetben +0,8…+1,3% (Windows), Dockerben +0,3…+3,2% (sorozatnál +0,4 ms). Meleg tárral kb. 0,1 ms többlet hívásonként.
  - A kimeneti ujjlenyomat mind a 8 futásban azonos.
- **Nem módosult:** a sorozat-metaadat (`get_meta` → `MetaDetail.from_torrent_file`) egyetlen torrent fájllistáját elemzi kérésenként. Ez a 100 fájlos anime-batchnél is néhány ms, ezért nem lett kooperatív.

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
    participant R as Kérés (event loop)
    participant W as Munkaszál
    participant DB as Kérés Session
    participant L as Megosztott task (event loop)
    participant O as Más taskok (streamküldés, kérések)
    R->>R: cache-vizsgálat, futó azonos lekéréshez azonnal csatlakozik
    R->>W: read_stream_profile (owned_to_thread)
    W->>DB: felhasználó + kapcsolatok (selectinload), preferencialista: 6 SQL
    W-->>R: StreamProfile (Session nélkül)
    R->>L: Singleflight.run(profil)
    L->>L: trackerforrások (async, prefetch)
    loop forrásonként
        L->>L: from_imdb_id (tisztítás LRU-ból, fájlfa, felirat, token)
        L-->>O: 5 ms után átadás (0 s-os időzítő)
    end
    L->>L: Tech Info dúsítás (async)
    L-->>O: átadás, ha letelt a keret
    L->>L: szűrés (profilból: kizárások, preferenciatérképek)
    L-->>O: átadás, ha letelt a keret
    L->>L: rendezés (profilból: rangsor)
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
| [`stremio/service.py`](../../server/app/modules/stremio/service.py) | kooperatív Stremio-formázás; a `get_streams` a kérés élete alatt olvassa a profilt, csatlakozó kérés nem olvas |
| [`torrent_streams/profile.py`](../../server/app/modules/torrent_streams/profile.py) | `StreamProfile`, `PreferenceRank`: a streamlista Session nélküli DB-bemenete |
| [`torrent_streams/schemas.py`](../../server/app/modules/torrent_streams/schemas.py) | a `from_imdb_id`/`from_torrent_id` `api_key`-t kap felhasználó helyett |
| [`kodi/service.py`](../../server/app/modules/kodi/service.py) | ugyanaz a profilos út (nem megosztott) |
| [`stremio/catalogs_service.py`](../../server/app/modules/stremio/catalogs_service.py) | a névkeresés szűrőciklusa kooperatív ([PA10](#pa10)) |

**Invariánsok:**
- **Egyezés:** a kimenet és a sorrend bájtra azonos; ezt a mérés ujjlenyomata minden futásban ellenőrzi.
- **Szál nélkül, egy kivétellel:** a CPU-munka az event loopon fut. Az egyetlen munkaszálas lépés a profil beolvasása a kérés Sessionjéből. A kérés közben vár rá, és az `owned_to_thread` a szál végét is megvárja, mielőtt a megszakítás továbbmenne, így a lezárással nem versenyezhet.
- **A megosztott task nem érint Sessiont és ORM-objektumot** ([PA06](#pa06)). Bemenete a `StreamProfile`; a gyorsítótár-kulcs és a felhasználó-azonosító előre kiolvasott érték.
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
  - C: `perf/main-audit` (`b9271843`).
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

**PA10 katalóguskeresés: előtte (`main@249bde35`) → utána (`perf/catalog-search-cooperative`):**
- **Módszer:** [`scripts/benchmark_pa_catalog_search.py`](../../scripts/benchmark_pa_catalog_search.py), ugyanazokkal a szintetikus forrásokkal, mint a streamlista-mérő.
  - Egy minta egy `get_catalog` névkeresés csonkolt trackerrel.
  - `cold`: üres névgyorsítótár; `warm`: feltöltött tár.
  - Futtatás előtte, utána, utána, előtte sorrendben, futásonként 7 ismétlés; a táblázat a két-két futásmedián mediánja.
- **Eredményfájlok:** `pa10-*` a [`main-audit/results/`](main-audit/results/) alatt.
- **Kimenet:** a kimeneti ujjlenyomat mind a 8 futásban azonos.

| Eset | Windows loop-kimaradás | Windows falióra | Docker loop-kimaradás | Docker falióra |
|---|---|---|---|---|
| film, hideg | 105,7 → 5,3 ms | 105,7 → 106,8 ms (+1,0%) | 79,6 → 6,3 ms | 78,4 → 78,7 ms (+0,3%) |
| film, meleg | 0,9 → 1,0 ms | 0,9 → 1,0 ms | 2,2 → 2,2 ms | 1,1 → 1,1 ms |
| sorozat, hideg | 14,9 → 5,1 ms | 14,9 → 15,1 ms (+1,3%) | 13,8 → 6,1 ms | 12,6 → 13,0 ms (+3,2%) |
| sorozat, meleg | 0,6 → 0,6 ms | 0,6 → 0,6 ms | 1,8 → 1,9 ms | 0,7 → 0,7 ms |
| anime, hideg | 12,5 → 5,1 ms | 12,5 → 12,6 ms (+0,8%) | 9,9 → 6,2 ms | 8,8 → 8,9 ms (+1,1%) |
| anime, meleg | 0,2 → 0,3 ms | 0,2 → 0,3 ms | 1,4 → 1,4 ms | 0,3 → 0,3 ms |

- **Elfogadás:** a kimenet azonos, a hideg esetek loop-kimaradása a mérési zajon messze túl csökkent (2–20×). A falióra-változás legfeljebb +0,4 ms, a zaj nagyságrendje; meleg tárral kb. 0,1 ms többlet hívásonként.
- **A/B/C:** az upstreamben nincs névkeresés (csak `t-<torrent_id>`), így A erre N/A; B = C előtte = `main@249bde35`.

**PA05/PA06: előtte (`perf/main-audit@831e6df0`) → utána (`d1e8b97d`, #27):**
- **Módszer:** ugyanaz a szkript és környezet. Egy minta most a profilbeolvasást (munkaszálon) és a `_get_streams_uncached`-et együtt méri. A javítás előtti kódon nincs profilbeolvasás; ott a kapcsolatok később, lustán töltődnek. A szkript a két API-t automatikusan felismeri (`stream_profile` a JSON-ban).
- **Futtatás:** előtte, utána, utána, előtte sorrendben, futásonként 7 ismétlés. A táblázat a két-két futásmedián mediánja.
- **Image-ek:** `--pull`-lal, Python 3.12.16.
- **Eredményfájlok:** `pa05-*` a [`main-audit/results/`](main-audit/results/) alatt.
- **Kimenet:** a kimeneti ujjlenyomat mind a 8 futásban azonos.

| Eset | Windows falióra | Windows SQL | Docker falióra | Docker SQL |
|---|---|---|---|---|
| film, hideg | 75,1 → 73,8 ms (−1,7%) | 21 → 6 | 68,0 → 67,9 ms (−0,1%) | 21 → 6 |
| film, következő | 62,2 → 61,2 ms (−1,7%) | 21 → 6 | 57,2 → 57,5 ms (+0,3%) | 21 → 6 |
| sorozat, hideg | 283,1 → 282,6 ms (−0,2%) | 21 → 6 | 252,6 → 243,2 ms (−3,7%) | 21 → 6 |
| sorozat, következő epizód | 116,7 → 115,8 ms (−0,7%) | 21 → 6 | 120,2 → 114,8 ms (−4,5%) | 21 → 6 |
| anime, hideg | 450,6 → 449,6 ms (−0,2%) | 21 → 6 | 349,7 → 346,4 ms (−0,9%) | 21 → 6 |
| anime, következő epizód | 65,2 → 64,7 ms (−0,8%) | 21 → 6 | 67,2 → 67,0 ms (−0,2%) | 21 → 6 |

- **Loop-kimaradás, medián:** mindkét oldalon 6–9 ms, Windowson és Dockerben is.
- **Maximum, Docker:** a hideg esetek 45–62 ms-os maximuma (előtte, mindkét futásban) utána legfeljebb 9,2 ms. Az ok nincs bizonyítva. Lehetséges, hogy a loopon futó lusta betöltés és a GC egy szeletbe esett.
- **Maximum, Windows:** mindkét oldalon 27–44 ms (GC).
- **Elfogadás:**
  - Az SQL-szám −71%, a kimenet azonos.
  - A falióra a zajon belül maradt, romlás nincs. A sorozatok Docker-javulása (−4%) egyetlen futáspár; nem állítom tartósnak.
  - A PA06 javítása funkcionális; a regressziós teszt igazolja.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

- [`tests/test_stream_list_cooperative.py`](../../server/tests/test_stream_list_cooperative.py):
  - **gyorsítótár:** a kontextus és a jelző nem keveredik, a visszaadott listák függetlenek;
  - **átadási sorrend:** az átadás után a közben felébresztett task fut előbb (`sleep(0)`-lal elbukna);
  - **kooperativitás:** a feloldás és a formázás 30 × 15 ms-os elemnél sem állítja meg a loopot 100 ms-nál tovább. A javítás előtti kódon 0,467 s egybefüggő kimaradással bukik el.
  - **katalóguskeresés ([PA10](#pa10)):** a névkeresés szűrése 30 filmtalálatnál, elemzésenként 15 ms mellett sem állítja meg a loopot 100 ms-nál tovább. A javítás előtti kódon (`249bde35`) 0,92 s-os kimaradással bukik el.
- [`tests/test_stream_profile.py`](../../server/tests/test_stream_profile.py):
  - **N+1-őr:** a profilbeolvasás 1 és 9 preferenciával is 6 utasítás, és ugyanazt a profilt adja, mint a lusta betöltés;
  - **PA06:** a megszakított kezdeményező közös taskjához csatlakozó kérés 200-at kap az összes streammel; a javítás előtti kódon `DetachedInstanceError`;
  - **csatlakozó kérés:** futó azonos lekéréshez profilbeolvasás nélkül csatlakozik, és egy lekérés fut.
- **Javított bizonytalan teszt:** az átadási sorrend tesztje Windowson időnként elbukott. A Python 3.12 `monotonic` órája ott 15,6 ms-os lépésű, így 5 ms CPU-munka alatt a várakozó határideje a loop szerint még nem telt le. A teszt most 40 ms-ot dolgozik.
- **Backend:**
  - PA01–PA04 (`b9271843`): Ruff hibátlan, basedpyright 0 hiba, `pytest tests` **932 passed** / 64 snapshot;
  - PA05/PA06 (`d1e8b97d`): ugyanígy, **936 passed** / 64 snapshot;
  - PA10 (`45d24602`): ugyanígy, **937 passed** / 64 snapshot.
- **Helyi Docker** (C image, majd a PA05/PA06 és a PA10 image is, `--network none`, eldobható kötet):
  - health, regisztráció, manifest, film- és sorozat-streamkérés: mind 200;
  - nincs traceback vagy unhandled hiba;
  - `docker stop` rendezetten, exit 0.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok és nyitott pontok

- **Szerveren nem mérve.** A felhasználó szerverének régebbi laptop-CPU-ján a B blokkjai várhatóan 2–3× hosszabbak; ez hipotézis. A C kimaradása időkeret-alapú, így ott is kb. 5 ms és egy forrás feloldási ideje marad.
- **Hideg kérésen a CPU-munka nem lett kevesebb,** csak szét van osztva. A hideg streamlista falióraideje lényegében változatlan, a nyereség a loop válaszkészsége és a következő epizód.
- **Nyitott tétel nincs.** A [PA10](#pa10) javítva és beolvasztva a `main`-be (`b542e73c`, #28); a sorozat-metaadat kérésenkénti fájllista-elemzése szándékosan maradt szinkron.
- **A preferencialista** (`preferences.get_list`) továbbra is a teljes attribútumlistát tölti be, bár a szűrés csak a `multiple`/`strict_exclusion` jelzőket használja. Ez egy utasítás, kb. 1 ms, munkaszálon; a szemantika (csak kiválasztható attribútumú preferenciák) miatt nem módosult.
- **Upstream:** a javítás elve átvihető, de a fork bővebb feloldója miatt nem egy az egyben.

<!-- doc-anchor:doc-visszaallas -->
<a id="doc-visszaallas"></a>
## Visszaállás

- **PA01–PA04:** a `b9271843` commit visszavonása elég.
- **PA05/PA06:** a #27 változásának (`1883af3a`) visszavonása elég.
- **PA10:** a `45d24602` commit visszavonása elég.

Egyikhez sincs migráció, konfigurációváltozás vagy külső API-változás. A gyorsítótár csak memóriában él.
