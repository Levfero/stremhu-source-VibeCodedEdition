---
doc_id: "feature-pa09-lazy-token-is-video"
title: "PA09 — lusta tokenaláírás és O(1) videó-ellenőrzés"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["PA09", "performance", "token", "is_video", "content_types", "stream-list", "cooperative"]
source_commit: "5e87f31c"
baseline: "origin/main@8ebef10a (PR- és teljesítménybaseline A); s4pp1/stremhu-source@8c99c7d (upstream funkcióeredet)"
verification: "5e87f31c: Ruff tiszta; basedpyright 0 hiba; pytest 1005 passed / 64 snapshot; Docker Desktop A/B (stremhu-source:pa-a vs stremhu-source:pa-b, --network none, 2 CPU / 2 GiB, rotált A,B,B,A, 5 ismétlés, 3 eset, cold/next_episode, normál + --cut), ujjlenyomat minden futásban azonos; offline Docker smoke (health 200, register 201, manifest 401, docker stop exit 0); 2026-12-15"
structure_reviewed: "2026-12-15"
related_docs: ["docs/feature/main-audit.md", "docs/feature/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/modules/torrent_streams/schemas.py", "server/app/modules/torrent_streams/service.py", "server/app/modules/torrent_streams/utils/resolver_helpers.py", "server/app/common/torrent_info.py", "server/app/modules/relay/entities.py", "scripts/benchmark_pa_stream_list.py", "server/tests/test_pa09_lazy_signing.py"]
---

# PA09 — lusta tokenaláírás és O(1) videó-ellenőrzés

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md) · [Feature-katalógus](README.md)

> **Státusz:** Mérve és beolvasztva a `main`-be (`f5e49b16`, #38, 2026-12-15); eredeti ág: `perf/pa09-lazy-token-is-video` (`5e87f31c`).

**Kapcsolódó:** [Main teljesítményaudit (PA09)](main-audit.md#pa09) · [Feature-katalógus](README.md) · [AI-index](../AI-INDEX.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és összefoglaló](#doc-cel)
- [Változtatások](#doc-valtozasok)
- [Diffmátrix](#doc-diffmatrix)
- [Érintett modulok és kritikus invariánsok](#doc-invariansok)
- [Mérés (Docker Desktop A/B)](#doc-meres)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok és visszaállás](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és összefoglaló

A [main teljesítményaudit](main-audit.md#pa09) két kisebb, korábban már kimért, de eddig nem optimalizált CPU-tételt hagyott nyitva a streamlista-feloldásban:

1. **PA09/a — Mohó tokenaláírás (a feloldás ~5–8%-a):** a `TorrentStream.from_imdb_id()` minden feloldott streamhez és minden illesztett magyar felirathoz azonnal generált egy `playback_id`-t és aláírta a tokeneket (`itsdangerous` / HMAC) — azoknál a találatoknál is, amelyeket a kizárások, a duplikátum-összevonás vagy az okos szűrő utólag kidobott.
2. **PA09/b — Fájlonkénti `content_types` hívás (a feloldás ~4%-a):** a videófájl-felismerés fájlonként futtatta a `content_types.get_content_type()` teljes szövegelemzését, ami nagy sorozat- és animecsomagoknál (akár 10 000 fájl/kérés) felesleges többletmunkát okozott.

**Eredmény:** a kimenet és a sorrend bájtra azonos marad (minden futásban egyező SHA-256 ujjlenyomat), az event-loop-kimaradás a PA01 5 ms-os kooperatív keretén belül marad (~6–9 ms), a szűrt (`--cut`) streamlistákon pedig ismételhetően gyorsul a válaszidő (pl. film hideg 49,2 → 42,4 ms, következő epizód 49,1 → 35,8 ms, sorozat következő epizód 106,3 → 86,1 ms, anime hideg 388,8 → 349,6 ms).

<!-- doc-anchor:doc-valtozasok -->
<a id="doc-valtozasok"></a>
## Változtatások

### PA09/a — Lusta tokenaláírás a service-határon

- **Halasztott aláírás (`server/app/modules/torrent_streams/schemas.py`):** a `TorrentStream.from_imdb_id()` feloldáskor nem generál `playback_id`-t és nem hívja a `generate_stream_token()` függvényt. A szükséges aláírási adatok `slots=True` beállítású `StreamSignSpec` és `SubSignSpec` adatosztályokba (`PrivateAttr`) kerülnek, így nincs példányonkénti szótárallokáció és nincs Python `__init__`-csomagolás sem.
- **Aláírás csak a megmaradó streamekre (`server/app/modules/torrent_streams/service.py`):** a `TorrentStreamsService.find_by_imdb()` a szűrés, a rendezés, a duplikátum-összevonás és az okos szűrő **után**, közvetlenül a visszatérés előtt hívja meg a `torrent_stream.ensure_urls()` metódust minden megmaradó streamre. Így a service-ből soha nem kerül ki aláíratlan (`play_url=""`) objektum, a levágott streamek és felirataik pedig egyáltalán nem írnak alá.
- **Kooperatív átadás (PA01 invariáns):** az aláírási ciklus minden elem után meghívja az `await cooperative.checkpoint()` pontot, így nagy (pl. 300 streames) listánál a HMAC-számítás sem blokkolja egyben az event loopot.
- **`playback_id` és memóriatisztítás:** az `ensure_urls()` egyetlen `uuid.uuid4()` értéket állít elő a streamhez (eredetileg a feliratokhoz is ezt használta; azok a `feature/borrowed-subtitle-label` óta [állandó azonosítót](torrent-subtitles.md#doc-6-felirat-forrasa-es-azonositoja) kapnak), majd a sikeres aláírás után törli a belső `_sign` / `_sub_sign` hivatkozásokat.
- **Duplikátum-összevonás korai aláírás nélkül:** a `_deduplicate_torrent_streams()` a `primary.play_url = stream.play_url` helyett a `primary.copy_play_url_from(stream)` metódust hívja, amely a belső aláírási specifikációt (a `file_index`-szel együtt) adja át anélkül, hogy idő előtt aláírást indítana.
- **Változatlan `from_torrent_id()`:** a közvetlen torrent-alapú út nem végez szűrést vagy okos szűrést, ezért ott az aláírás szándékosan mohó maradt.

```mermaid
flowchart LR
    A["from_imdb_id(): feloldás és attribútumok"] --> B["StreamSignSpec / SubSignSpec rögzítése (0 aláírás)"]
    B --> C["Szűrés és rendezés"]
    C --> D["Összevonás (copy_play_url_from, 0 aláírás)"]
    D --> E["Okos szűrő (felesleges streamek eldobása)"]
    E --> F["ensure_urls() + cooperative.checkpoint()"]
    F --> G["Kész TorrentStream lista (aláírt URL-ek)"]
```

### PA09/b — O(1) kiterjesztés-alapú videó-ellenőrzés

- **Közös segédfüggvény a `common/` rétegben (`server/app/common/torrent_info.py`):** a `content_types.EXTENSION_TO_CONTENT_TYPE` táblából induláskor felépül a `VIDEO_EXTENSIONS: frozenset[str]` halmaz. Az új `has_video_extension()` megőrzi a korábbi `#`, `?` és szóköz karaktercserét (`sanitize_filename_for_content_type`), majd az utolsó pont utáni kiterjesztést O(1) művelettel ellenőrzi.
- **Egységes használat, fordított függőség nélkül:** a `has_video_extension()` függvényt használja a `parse_torrent_info()` (`common/torrent_info.py`), a `resolver_helpers.is_video()` (`modules/torrent_streams/utils/resolver_helpers.py`) és a `relay/entities.py` (`File.__init__`) is. Így az `app/common/` réteg nem importál vissza a feature-modulokból, és a `#`/`?` karaktereket tartalmazó (pl. anime-) fájlnevek a `.torrent` feldolgozásakor is következetesen videónak minősülnek.
- **Miért nincs fájlnév-LRU?** A `content_types` csak a fájlkiterjesztést vizsgálja; teljes fájlnévre épülő gyorsítótárnál a hideg, egyedi fájlneveken 0% lenne a találati arány, nagy animecsomagoknál pedig felesleges memóriát és kiszorítást okozna.

### Mérőszkript-bővítés

- **`scripts/benchmark_pa_stream_list.py` (`--cut` kapcsoló):** az alapértelmezett benchmark-felhasználónál az okos szűrő ki van kapcsolva és a kizárások nem vágnak le találatokat (300/300 stream eljut a formázásig). A `--cut` mód bekapcsolja az okos szűrőt (`enable_smart_filter=True`, `smart_filter_limit=1`) és felveszi a `720p` kizárást, így valós vágási terhelésen mérhető a lusta aláírás haszna, míg a meglévő normál esetek regresszió-ellenőrzésként maradnak meg.

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Diffmátrix

Az upstream funkcióeredet-baseline (`s4pp1/stremhu-source@8c99c7d`) helyben ellenőrizve. A PR-diff és a teljesítménymérés baseline-ja az `origin/main@8ebef10a`.

| Terület | Upstream `8c99c7d` | Fork `origin/main@8ebef10a` | `perf/pa09-lazy-token-is-video` |
|---|---|---|---|
| Tokenaláírás (`from_imdb_id`) | Mohó, feloldáskor (`generate_stream_token`) | Mohó, feloldáskor (stream + magyar felirat-tokenek) | Lusta (`StreamSignSpec`/`SubSignSpec`), aláírás csak a `find_by_imdb()` végén a túlélőkre, kooperatív `checkpoint()`-tal |
| Tokenaláírás (`from_torrent_id`) | Mohó | Mohó | Változatlan (mohó; nincs szűrési szakasz) |
| `playback_id` generálása | Mohó (`uuid4` minden forrásra) | Mohó | Lusta (`ensure_urls()` állítja elő; a feliratoké azóta állandó) |
| Deduplikáció `play_url` átvétele | Nincs összevonás (fork-funkció) | `primary.play_url = stream.play_url` | `primary.copy_play_url_from(stream)` (korai aláírás nélkül) |
| Videó-ellenőrzés | `content_types.get_content_type()` fájlonként | Ugyanez (`torrent_info.py`, `relay/entities.py`, `resolver_helpers.py` szanitizációval) | Közös O(1) `has_video_extension()` (`VIDEO_EXTENSIONS` frozenset) a `common/torrent_info.py`-ban, egységes szanitizációval |

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Érintett modulok és kritikus invariánsok

| Fájl / szimbólum | Változás | Megőrzött szerződés |
|---|---|---|
| [`server/app/common/torrent_info.py`](../../server/app/common/torrent_info.py) | `VIDEO_EXTENSIONS`, `sanitize_filename_for_content_type()`, `has_video_extension()`, `parse_torrent_info()` | Ugyanaz a kiterjesztéskészlet, mint a `content_types` videó-MIME listája; egységes `#`/`?`/szóköz kezelés |
| [`server/app/modules/torrent_streams/utils/resolver_helpers.py`](../../server/app/modules/torrent_streams/utils/resolver_helpers.py) | `is_video()` a közös `has_video_extension()`-re delegál | Változatlan visszatérési érték és feloldási viselkedés |
| [`server/app/modules/relay/entities.py`](../../server/app/modules/relay/entities.py) | `File.__init__` a `has_video_extension()` segédet hívja | Változatlan `File.is_video` szemantika, felesleges szövegelemzés nélkül |
| [`server/app/modules/torrent_streams/schemas.py`](../../server/app/modules/torrent_streams/schemas.py) | `StreamSignSpec`, `SubSignSpec`, `ensure_url()`, `ensure_play_url()`, `ensure_urls()`, `copy_play_url_from()`, lusta `from_imdb_id()` | `play_url` és `url` valódi Pydantic-mezők maradnak (`playUrl` alias, `model_dump()`, közvetlen konstrukció változatlan); `from_torrent_id()` mohó marad |
| [`server/app/modules/torrent_streams/service.py`](../../server/app/modules/torrent_streams/service.py) | `find_by_imdb()` végén kooperatív `ensure_urls()` ciklus; `_deduplicate_torrent_streams()` → `copy_play_url_from()` | A service kifelé mindig aláírt `TorrentStream`-eket ad vissza; a PA01 5 ms-os kooperatív időszelet megmarad |
| [`scripts/benchmark_pa_stream_list.py`](../../scripts/benchmark_pa_stream_list.py) | Opcionális `--cut` mód (`enable_smart_filter=True` + `720p` kizárás) | Alapértelmezett futás változatlan |
| [`server/tests/test_pa09_lazy_signing.py`](../../server/tests/test_pa09_lazy_signing.py) | 15 célzott viselkedési teszt | Valós kódutak (`from_imdb_id`, `find_by_imdb`, `_deduplicate_torrent_streams`, Pydantic validáció, `has_video_extension`) |

**Kritikus invariánsok:**
- **Bájtazonos kimenet:** a streamlista tartalma, sorrendje, feliratai és dekódolt tokenmezői (a véletlen `playback_id`-tól eltekintve) változatlanok.
- **`playback_id`:** a lejátszási token keresésenként egyedi. A felirattokenek eredetileg ugyanezt kapták; a `feature/borrowed-subtitle-label` óta állandó `SUBTITLE_PLAYBACK_ID`-t használnak ([részletek](torrent-subtitles.md#doc-6-felirat-forrasa-es-azonositoja)).
- **Service-határ:** a `TorrentStreamsService.find_by_imdb()` visszatérésekor minden megmaradó stream és felirat URL-je alá van írva; aláíratlan üres URL nem szivárog ki a hívókhoz (Stremio, Kodi).
- **Event-loop válaszkészség (PA01):** a halasztott aláírási ciklus `CooperativeSlice` checkpointtal adja át a vezérlést, így nagy listánál sem okoz több tíz milliszekundumos akadást.
- **Pydantic-kompatibilitás:** a `TorrentStream(play_url=...)`, `TorrentStream(playUrl=...)`, `TorrentStreamSubtitle(url=...)` és a `model_dump()` / `model_dump(by_alias=True)` változatlanul működik.

<!-- doc-anchor:doc-meres -->
<a id="doc-meres"></a>
## Mérés (Docker Desktop A/B)

- **Környezet:** helyi Docker Desktop (`--network none --cpus 2 --memory 2g`), Linux, Python 3.12.16.
- **Összevetés:** A = `origin/main@8ebef10a` (`stremhu-source:pa-a`), B = ez a branch (`stremhu-source:pa-b`). Upstream A ebben a mérőben `N/A`, mert a fork bővebb feloldóját és API-jait használja; a változtatás előtti/utáni kontrollt a pinelt `origin/main` vs branch pár adja.
- **Pinolt image-digestek (SHA256):**
  - **A (`stremhu-source:pa-a`):** `sha256:1365967e77c29122e01799e8811b0123bce43316650a786f20029744fc792ae0`
  - **B (`stremhu-source:pa-b`):** `sha256:324502f588c07ab7ba0ea4a9028d50b50dd868f96047bddd949c4804da333d8c`
- **Módszer és fixture:** [`scripts/benchmark_pa_stream_list.py`](../../scripts/benchmark_pa_stream_list.py), szekvenciálisan, rotált `A, B, B, A` sorrendben, futásonként 5 ismétléssel (`1 ms` ticker), külön hideg (`cold`) és következő epizód (`next_episode`) esetekkel. Szintetikus források: 300 film (4 fájl), 300 sorozat-évadcsomag (24 fájl), 100 anime-batch (100 fájl).
- **Nyers eredményfájlok:** [`main-audit/results/`](main-audit/results/) (`n4-*.json` normál mód, `c4-*.json` `--cut` mód).

A táblázat a két-két futás mediánjának mediánját mutatja (ms):

| Eset / mód | Falióra A → B (ms) | Loop-kimaradás A → B (ms) | GC-gyűjtés max. A → B | SQL A → B |
|---|---:|---:|---:|---:|
| film, hideg (`--cut`, 300 → 1 stream) | 49,2 → **42,4** | 6,4 → 7,8 | 8 → 9 | 6 → 6 |
| film, következő (`--cut`, 300 → 1 stream) | 49,1 → **35,8** | 6,3 → 6,6 | 7 → 7 | 6 → 6 |
| sorozat, hideg (`--cut`, 300 → 1 stream) | 246,8 → **226,9** | 6,7 → 8,1 | 30 → 32 | 6 → 6 |
| sorozat, következő epizód (`--cut`, 300 → 1 stream) | 106,3 → **86,1** | 6,3 → 6,5 | 6 → 8 | 6 → 6 |
| anime, hideg (`--cut`, 100 → 1 stream) | 388,8 → **349,6** | 9,5 → 8,1 | 42 → 42 | 6 → 6 |
| anime, következő epizód (`--cut`, 100 → 1 stream) | 63,5 → **59,6** | 6,2 → 6,2 | 3 → 3 | 6 → 6 |
| film, hideg (normál, 300 → 300 stream) | 71,8 → 76,9 | 8,6 → 8,2 | 12 → 14 | 6 → 6 |
| film, következő (normál, 300 → 300 stream) | 60,1 → 64,4 | 8,2 → 8,1 | 10 → 11 | 6 → 6 |
| sorozat, hideg (normál, 300 → 300 stream) | 313,2 → 315,9 | 10,2 → 8,3 | 34 → 36 | 6 → 6 |
| sorozat, következő epizód (normál, 300 → 300 stream) | 118,2 → 118,7 | 8,8 → 8,2 | 11 → 12 | 6 → 6 |
| anime, hideg (normál, 100 → 100 stream) | 365,4 → **362,3** | 8,6 → 8,5 | 43 → 42 | 6 → 6 |
| anime, következő epizód (normál, 100 → 100 stream) | 74,6 → **67,2** | 6,7 → 7,1 | 4 → 4 | 6 → 6 |

**Kiértékelés:**
- **Helyesség:** a kimeneti SHA-256 ujjlenyomat és az SQL-utasítások száma (6) minden futásban, mindkét karon megegyezik.
- **Event loop:** a leghosszabb kimaradás mediánja minden esetben ~6–9 ms maradt (a PA01 kooperatív invariáns teljesül).
- **Vágási esetek (`--cut`):** mind a 6 esetben gyorsult a B kar — legerősebben ott, ahol sok streamet és magyar feliratot vág le a szűrő (film következő epizód −27%, sorozat következő epizód −19%, sorozat hideg −8%, anime hideg −10%).
- **Normál esetek (0 levágott stream):** a sorozat változatlan, az anime kissé gyorsabb (a 10 000 fájlos O(1) `has_video_extension` miatt). A normál filmnél látható +4–5 ms eltérés és a +1–2 GC-gyűjtés a futások közötti zajjal (pl. film `n4-b` 73,7 vs `n4-b2` 80,1 ms; `n4-a` 73,0 vs `n4-a2` 70,6 ms) és a streamenkénti `StreamSignSpec`/`SubSignSpec` allokációval együtt értelmezendő.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

A futtatott ellenőrzések (`5e87f31c`):
- **Ruff:** hibátlan (`All checks passed!`).
- **basedpyright (teljes repó):** `0 errors, 0 warnings, 0 notes`.
- **pytest (`server/tests`):** **1005 passed** / 64 snapshot.
- **Új viselkedési tesztek ([`server/tests/test_pa09_lazy_signing.py`](../../server/tests/test_pa09_lazy_signing.py), 15 teszt):**
  - `has_video_extension()` és `is_video()`: videó és nem-videó kiterjesztések, kis-/nagybetű-függetlenség, kiterjesztés nélküli név, valamint `#`, `?` és szóköz karakterek (pl. `Anime #01.mkv`, `What?.mkv`);
  - `TorrentStream.from_imdb_id()`: feloldáskor 0 `generate_stream_token()` hívás, majd `ensure_urls()` után pontosan `1 + feliratok száma` aláírás (a felirat állandó `playback_id`-val);
  - `TorrentStreamsService.find_by_imdb()`: `enable_smart_filter=True` és `720p` kizárás mellett kizárólag a megmaradó stream és felirata ír alá, a levágott találat nem;
  - `_deduplicate_torrent_streams()`: összevonás közben 0 aláírás, majd a győztes stream `ensure_urls()` hívásakor a győztes `torrent_id`-val történik az aláírás;
  - Pydantic-szerződés: `TorrentStream(..., playUrl=...)` alias validáció és `model_dump()` / `model_dump(by_alias=True)`.
- **Helyi offline Docker füstteszt (`stremhu-source:pa-b`, `--network none`, eldobható kötet):**
  - `health`: 200;
  - regisztráció: 201;
  - manifest érvénytelen API-kulccsal: 401;
  - `docker stop`: rendezett leállás, kilépési kód 0.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok és visszaállás

**Korlátok:**
- A Docker füsttesztben a film-/sorozat-stream végpont 200-as válasza friss, konfigurált indexerfiók nélküli adatbázison nem lett külön lejátszva (ezt a szintetikus benchmark és az integrációs pytest-tesztek fedik le).
- A `parse_torrent_info()` függvényhez nem készült külön bencode-olt `.torrent` unit teszt; a mögötte lévő `has_video_extension()` viselkedését a célzott tesztek ellenőrzik.
- Normál (szűrés nélküli, 300 → 300) filmkérésnél a streamenkénti `StreamSignSpec`/`SubSignSpec` objektumok +1–2 GC-gyűjtéssel járnak; a mérhető falióra-nyereség akkor jelentkezik, amikor a szűrők, a kizárások, az összevonás vagy az okos szűrő ténylegesen vágnak a találati listából, illetve sokfájlos sorozat-/animecsomagoknál.
- A mérések szintetikus forrásokkal, helyi Docker Desktop környezetben készültek; éles szerveren nem futottak.

**Visszaállás:**
- A változtatás önálló, sémamigrációt, új konfigurációs kulcsot és külső API-változást nem tartalmaz; a branch commitjának visszavonása teljes, tiszta visszaállást ad.
