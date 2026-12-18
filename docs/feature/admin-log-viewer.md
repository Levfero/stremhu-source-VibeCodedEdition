---
doc_id: "feature-admin-log-viewer"
title: "Admin naplónéző és ideiglenes akadásfigyelő"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["logs", "diagnostics", "event-loop", "gc", "admin", "plug-and-play"]
source_commit: "ae664758"
baseline: "main@249bde35 (PR); s4pp1/stremhu-source@8c99c7d (feature origin)"
verification: "source at source_commit; backend Ruff, basedpyright and full pytest (949 passed / 64 snapshots); frontend vitest 28 passed, lint, prettier check, build; offline Docker probe of the built image (admin API, no-store, verbose buffer vs console); monitor overhead on the stream-list benchmark, rotated off/on/on/off, 5 reps, Windows; UI not checked in a browser (self-signed certificate offline); 2026-11-29"
structure_reviewed: "2026-11-29"
related_docs: ["docs/feature/main-audit.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/common/log_buffer.py", "server/app/common/loop_diagnostics.py", "server/app/common/logger.py", "server/app/modules/diagnostics/", "server/app/common/sensitive_responses.py", "server/app/main.py", "server/tests/test_diagnostics.py", "client/src/routes/_protected/dashboard/system/logs/", "client/src/shared/queries/diagnostics.ts"]
---

# Admin naplónéző és ideiglenes akadásfigyelő

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Beolvasztva a `main`-be (`b5fdeefa`, #31, 2026-11-29); eredeti ág: `feature/admin-log-viewer` (`ae664758`).

**Kapcsolódó:** [Main teljesítményaudit](main-audit.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és használat](#doc-cel)
- [Diffmátrix](#doc-diffmatrix)
- [Működés](#doc-mukodes)
- [Érintett modulok és kritikus invariánsok](#doc-invariansok)
- [Tesztek és mérés](#doc-tesztek)
- [Korlátok](#doc-korlatok)
- [Visszaállás](#doc-visszaallas)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és használat

**Cél:** a szerver naplója és egy ideiglenes akadásfigyelő elérhető legyen az admin felületen. Ne kelljen hozzá `docker logs`, SSH, környezeti változó vagy újraindítás (plug & play). A közvetlen kiváltó ok: a felhasználó szerverén mért 51–166 ms-os event-loop akadások ([main teljesítményaudit](main-audit.md)), amelyek forrását kívülről nem lehetett azonosítani.

**Használat:** Rendszer → **Napló és diagnosztika**.
- **Napló:**
  - Az utolsó 1000 bejegyzés a legújabbal elöl, 5 másodpercenként frissül.
  - Szintszűrő: „Minden”, „Info és fölötte”, „Figyelmeztetés és fölötte”, „Csak hiba”; letöltés szövegfájlként.
  - Alapból ugyanazt mutatja, mint a konténer naplója (éles módban figyelmeztetés és hiba).
- **Akadásfigyelő kapcsoló:**
  - Ha az event loop 50 ms-nál tovább nem válaszol, a naplóba írja, melyik kódsor tartotta fel, és méri a szemétgyűjtés (GC) szüneteit.
  - 2 óra után magától kikapcsol, és újraindításkor is kikapcsolva indul.
- **Részletes napló (INFO):** csak bekapcsolt figyelővel. A streamkérések és a háttérfolyamatok sorai is a naplónézőbe kerülnek, a konténer naplója nem változik.

Példa két naplósorra:

```text
WARNING app.diagnostics: [loop-stall] 131 ms; pydantic/main.py:280 __init__ ← app/modules/x.py:12 f (3/6 minta); sqlalchemy/engine/default.py:1192 do_execute (2/6 minta)
WARNING app.diagnostics: [gc] gen2 szünet 31 ms (felszabadított objektum: 27)
```

Egy akadásnál a figyelő 10 ms-onként mintát vesz, és a két leggyakoribb helyet írja ki a minták arányával. A hely a legbelső keret, utána az alkalmazás saját keretei (`app/...`); a figyelő saját kereteit kihagyja. A GC-visszahívás közben vett minta `GC közben:` előtagot kap, és a GC-t kiváltó kódsort mutatja.

**Kapcsolódó javítás (2026-12-01):** az „Érvénytelen torrent fájl átugorva” figyelmeztetés eddig üres okkal (`()`) jelent meg, mert a feldolgozó minden hibát üzenet nélküli kivételbe csomagolt. Most megnevezi az okot: üres válasz, HTML-oldal, tömörített (gzip) adat, JSON, nem bencode adat, vagy a libtorrent hibaüzenete, a válasz méretével. A válasz tartalmát nem idézi, mert egy tracker hibaoldala vagy bejelentkező oldala személyes adatot is tartalmazhat ([`torrent_files/exceptions.py`](../../server/app/modules/torrent_files/exceptions.py), teszt: [`test_invalid_torrent_reason.py`](../../server/tests/test_invalid_torrent_reason.py)).

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Diffmátrix

| Viselkedés | Upstream `8c99c7d` | Fork `main@249bde35` | Ez az ág |
|---|---|---|---|
| Napló megtekintése | csak a konténer kimenete | csak a konténer kimenete (éles: WARNING+) | admin felület: memóriabeli, titokszűrt puffer (1000 bejegyzés) + letöltés |
| Részletesebb napló | `NODE_ENV=dev`, újraindítással | ugyanaz | ideiglenes INFO csak a pufferbe, újraindítás nélkül |
| Event-loop akadás azonosítása | nincs | nincs (csak külső mérés) | ideiglenes figyelő: mintavételes hely, időtartam, GC-szünetek |
| A diagnosztikai végpontok válasza | — | — | csak admin; `Cache-Control: no-store` |

<!-- doc-anchor:doc-mukodes -->
<a id="doc-mukodes"></a>
## Működés

```mermaid
flowchart LR
    REC["naplóbejegyzés"] --> ROOT["gyökérnapló (éles: WARNING, részletes módban INFO)"]
    ROOT --> CON["konzolkezelő: szűrők, eredeti szint"]
    ROOT --> BUF["LogBufferHandler: ugyanazok a szűrők, 1000 bejegyzés"]
    BUF --> API["GET /api/diagnostics/logs (admin, no-store)"]
    API --> UI["Napló és diagnosztika oldal"]
    UI -->|"PUT /api/diagnostics/state"| SVC["DiagnosticsService: 2 órás automatikus kikapcsolás"]
    SVC --> MON["LoopStallMonitor"]
    LOOP["event loop: 10 ms-os jel"] --> MON
    GC["gc.callbacks: szünetidő"] --> MON
    MON -->|"háttérszál: minta, napló"| ROOT
```

- **Figyelő:** a loop 10 ms-onként `call_later` jelet ad. Egy démonszál figyeli: ha a jel a küszöb + 10 ms-nál tovább elmarad, akadásnak veszi, és a helyreállásig 10 ms-onként mintát vesz a loop szálának verméről (`sys._current_frames`). A keretbejárás kézi, forrássor-olvasás és fájlrendszer-hívás nélkül, gyorsítótárazott útvonal-besorolással; egy akadásra legfeljebb 100 minta.
- **GC-mérés:** a `gc.callbacks` csak időt mér és sorba tesz, a naplózást a háttérszál végzi, nem a gyűjtő közben.
- **Részletes mód:** a gyökérnapló INFO-ra vált, a konzolkezelő szintje pedig az eredeti szintre áll. Kikapcsoláskor mindkét szint pontosan visszaáll.

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Érintett modulok és kritikus invariánsok

| Modul | Szerep |
|---|---|
| [`common/log_buffer.py`](../../server/app/common/log_buffer.py) | korlátos, szálbiztos puffer (deque), csonkolás, a `hypercorn.access` kihagyása |
| [`common/logger.py`](../../server/app/common/logger.py) | `install_log_buffer` (idempotens, a konzollal azonos szűrők), `set_verbose_buffer` |
| [`common/loop_diagnostics.py`](../../server/app/common/loop_diagnostics.py) | `LoopStallMonitor`, `describe_stack` |
| [`modules/diagnostics/`](../../server/app/modules/diagnostics/) | `DiagnosticsService` (2 órás lejárat), admin-végpontok |
| [`common/sensitive_responses.py`](../../server/app/common/sensitive_responses.py) | a `/api/diagnostics` válaszai `no-store` |
| [`main.py`](../../server/app/main.py) | a puffer bekötése a munkafolyamat importjakor; a figyelő leállítása a rendezett leállításban |
| [kliens: `dashboard/system/logs/`](../../client/src/routes/_protected/dashboard/system/logs/) | Napló és diagnosztika oldal, kártya a Rendszer oldalon |

**Invariánsok:**
- **Alapból ki:** a figyelő csak admin kapcsolásra fut, 2 óra után és leállításkor megáll. A GC-visszahívás és a szál ilyenkor eltűnik.
- **Titokszűrés:** a puffer ugyanazokat a szűrőket kapja, mint a konzol (`SensitiveNetworkLogFilter`, a Hypercorn bontási hibájának szűrője). A veremleírás fájl:sor függvényt tartalmaz, változóértéket nem.
- **Csak admin:** `SessionGuard([admin])`, és a válasz nem kerül böngésző- vagy proxycache-be.
- **Memóriakorlát:** legfeljebb 1000 bejegyzés, üzenetenként 2000, veremenként 4000 karakter; a naplózás percenként legfeljebb 60 jelzést ír, a többit számolja.
- **A konzol nem változik:** részletes módban sem kerül INFO a konténer naplójába (élő próbával ellenőrizve).
- **A loop nem blokkolódik:** a mintavétel és a naplózás a háttérszálon fut. A leállítás a loop szálán legfeljebb egy figyelési ciklusnyit (kb. 10 ms) vár a szálra.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és mérés

- **Backend:** [`tests/test_diagnostics.py`](../../server/tests/test_diagnostics.py), 13 teszt:
  - puffer: körpuffer, sorszám-, szint- és darabszűrés, csonkolás, verem;
  - titokszűrés a valódi, telepített pufferen; a hozzáférési napló kihagyása;
  - részletes mód: a konzol szintje nem változik, és pontosan visszaáll;
  - akadásfigyelő: a valódi blokkoló hívást nevezi meg mintaszámmal; tétlen loopon nincs téves jelzés;
  - veremleírás: a figyelő saját keretei kimaradnak; a GC-visszahívásban vett minta címkézve, a kiváltó sorral;
  - GC-szünet mérése és naplózása a gyűjtőn kívül;
  - automatikus kikapcsolás és teljes visszaállás;
  - végpontok: munkamenet nélkül 401/403; admin olvas és kapcsol; `no-store`.
- **Backend összesen:** Ruff hibátlan, basedpyright 0 hiba, `pytest tests` **949 passed** / 64 snapshot.
- **Frontend:** 6 új teszt (oldal: legújabb elöl, szintszűrő a szervernek, a kapcsolók viselkedése; lekérdezés-ütemezés; letöltési szöveg); `vitest` 28 passed; `npm run lint`, `npm run format`, `npm run build` sikeres.
- **Helyi Docker, offline image** (`--network none`, eldobható kötet), élő próba a konténerben:
  - munkamenet nélkül 401; első admin regisztráció 201;
  - állapot `no-store`-ral;
  - bekapcsolás részletes naplóval: a streamkérés INFO-sora a pufferben, a konténer naplójában nincs;
  - a pufferben nincs hozzáférési napló és API-kulcs;
  - kikapcsolás után a részletes mód is kikapcsol.
- **Böngésző:** a felületet vizuálisan nem ellenőriztem. Az offline konténer önaláírt tanúsítványát a beépített böngésző elutasítja (`ERR_CERT_AUTHORITY_INVALID`), ezt nem kerültem meg.
- **A bekapcsolt figyelő többlete** (streamlista-mérő, [`scripts/benchmark_pa_stream_list.py`](../../scripts/benchmark_pa_stream_list.py), ki, be, be, ki sorrendben, futásonként 5 ismétlés, Windows):

  | Eset | Falióra ki → be | Loop-kimaradás ki → be |
  |---|---|---|
  | film, hideg | 73,4 → 75,3 ms (+2,5%) | 8,6 → 7,4 ms |
  | film, következő | 61,1 → 61,7 ms (+1,0%) | 8,6 → 8,6 ms |
  | sorozat, hideg | 280,8 → 282,9 ms (+0,7%) | 7,9 → 8,1 ms |
  | sorozat, következő epizód | 115,2 → 117,6 ms (+2,1%) | 8,6 → 6,6 ms |
  | anime, hideg | 446,1 → 448,2 ms (+0,5%) | 9,2 → 9,2 ms |
  | anime, következő epizód | 64,3 → 64,8 ms (+0,7%) | 6,5 → 5,8 ms |

  A többlet +0,5…+2,4 ms kérésenként, a kimeneti ujjlenyomat mind a 4 futásban azonos. Eredményfájlok: [`admin-log-viewer/results/`](admin-log-viewer/results/). Ideiglenes diagnosztikához elfogadott; alapból ki van kapcsolva, így alapállapotban nincs többlet.
- **Valódi kódon:** a mérő saját szinkron előkészítését a figyelő 131 ms-os akadásként jelezte, pydantic-modell (3/6 minta) és SQLAlchemy-lekérdezés (2/6 minta) helyekkel, a gen2 GC-szünetekkel (23–31 ms) külön sorban.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- **Csak memória, csak munkafolyamat:** újraindításkor a napló elvész. A Hypercorn szülőfolyamatának indulási sorai (tanúsítvány, nyitóüzenet) a konténer naplójában maradnak, a pufferben nincsenek.
- **Mintavétel:** a hely a mintákból becsült. A háttérszálnak a GIL kell a mintához, ezért tisztán Python CPU-munkánál kevesebb minta jut egy akadásra (a példában 6 minta 131 ms alatt). Ha az akadás egy GIL-t tartó C-hívásban van, a hívó Python-sor látszik.
- **Titokszűrés:** a szűrő az ismert mintákat (hálózati hibák URL-jei, tokenek) fogja meg; egy váratlan hibaüzenetben elvileg maradhat érzékeny adat. Ezért csak admin láthatja, és a válasz nem cache-elhető.
- **A frissítés pollozás** (5 s, csak látható lapon). A teljes, legfeljebb 1000 bejegyzéses lista minden frissítéskor újra jön; ez admin-oldalon elfogadott.

<!-- doc-anchor:doc-visszaallas -->
<a id="doc-visszaallas"></a>
## Visszaállás

A `ae664758` commit visszavonása elég: nincs migráció és nincs új beállítás. A diagnosztika állapota csak memóriában él.
