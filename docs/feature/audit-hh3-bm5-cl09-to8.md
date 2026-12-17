---
doc_id: "feature-audit-hh3-bm5-cl09-to8"
title: "Audit-javítások (HH-3, BM-5, CL-09, TO-8) — users perzisztencia, header-normalizálás, CSRF-döntés, scheduler-tesztek"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["HH-3", "BM-5", "CL-09", "TO-8", "users", "api-key", "headers", "csrf", "scheduler", "audit"]
source_commit: "e0ec6007"
baseline: "origin/main@e0ec6007 (PR-baseline); s4pp1/stremhu-source@8c99c7d (upstream funkcióeredet)"
verification: "HH-3/BM-5/CL-09/TO-8 (fix/audit-hh3-bm5-cl09-to8, baseline e0ec6007): Ruff `All checks passed!`, basedpyright `0 errors, 0 warnings, 0 notes`, teljes pytest 1082 passed (57,20 s); két lépcsős review (SPEC-REVIEW-1, REVIEW-1) VERDICT: APPROVED (1. kör); 2026-12-17. BM-5 workaround-megtartás follow-up: Ruff `All checks passed!`, basedpyright `0 errors, 0 warnings, 0 notes`, teljes pytest 1079 passed (56,32 s); 2026-12-17"
structure_reviewed: "2026-12-17"
related_docs: ["docs/feature/audit-high-impact.md", "docs/feature/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/modules/users/service.py", "server/app/modules/stream/router.py", "server/app/main.py", "server/app/common/session_origin.py", "server/tests/test_users_update_persistence.py", "server/tests/test_stream_header_normalization.py", "server/tests/test_scheduler.py"]
---

# Audit-javítások (HH-3, BM-5, CL-09, TO-8)

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Implementálva a `fix/audit-hh3-bm5-cl09-to8` ágon (baseline `e0ec6007`, `origin/main`). A négy tétel viselkedésváltozása nincsen; HH-3 és BM-5 magyarázó komment/egyszerűsítés, CL-09 döntés-rögzítés, TO-8 tisztán teszt.

**Kapcsolódó:** [Audit-javítások (HH-1, HH-2, HH-4)](audit-high-impact.md) · [Feature-katalógus](README.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és hatókör](#doc-cel)
- [HH-3 — UsersService frissítés és api_key-regeneráció perzisztencia](#doc-hh3)
- [BM-5 — capitalizált stream-header-segéd: szándékos upstream kompatibilitási workaround, megtartva](#doc-bm5)
- [CL-09 — CSRF-token döntés](#doc-cl09)
- [TO-8 — scheduler determinisztikus tesztek](#doc-to8)
- [Érintett fájlok](#doc-fajlok)
- [Kritikus invariánsok](#doc-invariansok)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és hatókör

A 2026-12-17-i teljes audit négy munkacsomagjának lezárása: HH-3 (users perzisztencia-viselkedés rögzítése), BM-5 (redundáns header-capitalizálás eltávolítása), CL-09 (CSRF-token nélkülözésének formális döntése) és TO-8 (scheduler determinisztikus tesztlefedettsége). A branch baseline-ja `e0ec60074d66dc041996d55c475de9aa0950a1d1` (`origin/main`). Funkcionális, felhasználó-látható viselkedésváltozás nincs; a 1.1 funkcionális táblát ez nem érinti.

<!-- doc-anchor:doc-hh3 -->
<a id="doc-hh3"></a>
## HH-3 — UsersService frissítés és api_key-regeneráció perzisztencia

**Megállapítás:** a `UsersService.update` és `regenerate_api_key` a `UsersRepository.create` hívná meg a végén (add + flush), ami persistens (már azonosított) példánynál újra insertnek tűnhet. A viselkedés a persistens példányokra biztonságos — a flush nem duplikál sort —, ezért a viselkedés **megmaradt**; a két hívóhelyre magyarázó komment került a `server/app/modules/users/service.py`-ban.

**Rögzítés:** új regressziós teszt a `server/tests/test_users_update_persistence.py`-ben, amely leköti:

- soros (egymást követő) frissítások perzisztenciája;
- az `api_key`-regeneráció tényleges megváltozását;
- a jelszó-módosítás mellékhatásait: `bump_session_epoch`, `db.expire`, `mark_stream_cache_dirty`.

<!-- doc-anchor:doc-bm5 -->
<a id="doc-bm5"></a>
## BM-5 — capitalizált stream-header-segéd: szándékos upstream kompatibilitási workaround, megtartva

A `server/app/modules/stream/router.py`-ban lévő `_apply_capitalized_headers` segédet az upstream karbantartó a `dd1cee67` commitben („Stream headers felülírása”, jelen az `upstream/main`-ben) vezette be lejátszó-kompatibilitási workaroundként: a `Content-Length`, `Content-Range`, `Accept-Ranges`, `Cache-Control` és `Content-Type` header-ek nyers kulcsai capitalizált formában menjenek ki a wire-ra. A `34226e63` commit „redundáns” okból eltávolította a segédet, de a döntés a **megtartás**: a `38b21a08` revert visszaállította, és az új `server/tests/test_stream_header_normalization.py` ASGI-szintű regressziós teszt rögzíti, hogy a stream HEAD/ranged GET és a felirat-válaszok nyers `http.response.start` header-bájtjai a megnevezett header-ekre pontosan capitalizált formában mennek ki.

<!-- doc-anchor:doc-cl09 -->
<a id="doc-cl09"></a>
## CL-09 — CSRF-token döntés

**Típus:** döntés. **Státusz:** megvalósult / elfogadva.

Döntés: **nincs új CSRF-token.** Indoklás a meglévő védelem:

- a `stremhu.source` session cookie `SameSite=Lax` + `HttpOnly` + `Secure` (`https_only=True`);
- a CORS `allow_credentials=False`;
- a session-t módosító route-ok az Origin allowlist policyt érvényesítik (`server/app/common/session_origin.py`).

A döntés kommentként rögzült a `server/app/main.py`-ban a `SessionMiddleware` felett. Frontend-változtatás nem szükséges és nem történt.

<!-- doc-anchor:doc-to8 -->
<a id="doc-to8"></a>
## TO-8 — scheduler determinisztikus tesztek

Új tesztfile: `server/tests/test_scheduler.py`, 7 determinisztikus teszt:

1. interval-based firing;
2. overlap guard (`max_instances=1`);
3. missed-run nem viharzik (bound);
4. `stop_admission` / `start` elutasítás;
5. `aclose` cancellation + idempotencia;
6. `ScheduledWorkError` csomagolás üzenetszivárgás nélkül;
7. `CancelledError` passthrough.

A `scheduler.py` forrása **nem változott**. A tesztek test-lokális `FastIntervalTrigger`-t használnak, mert az APScheduler 3.11.3 `IntervalTrigger`-jének nincs milliszekundum-egysége.

<!-- doc-anchor:doc-fajlok -->
<a id="doc-fajlok"></a>
## Érintett fájlok

| Fájl | Változás |
|---|---|
| `server/app/modules/users/service.py` | magyarázó komment a két `UsersRepository.create` hívóhelyen (HH-3) |
| `server/app/modules/stream/router.py` | `_apply_capitalized_headers` megtartva (revert 34226e63); ASGI-szintű regressziós teszt rögzíti (BM-5) |
| `server/app/main.py` | döntés-komment a `SessionMiddleware` felett (CL-09) |
| `server/tests/test_users_update_persistence.py` | új regressziós teszt (HH-3) |
| `server/tests/test_stream_header_normalization.py` | új ASGI-szintű regressziós teszt (BM-5) |
| `server/tests/test_scheduler.py` | új, 7 teszt (TO-8) |

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Kritikus invariánsok

- A users-frissítés viselkedése nem változott; a flush-alapú perzisztencia megmaradt, csak dokumentált.
- A stream- és felirat-válaszok nyers header-nevei az 5 megnevezett headerre (`Content-Length`, `Content-Range`, `Accept-Ranges`, `Cache-Control`, `Content-Type`) capitalizált formában mennek ki (upstream `dd1cee67` workaround); a Starlette-normalizáció nem érvényesíti ezt a wire-szintet.
- A HEAD-válasz törzse üres marad; a Range 200/206 szemantika változatlan.
- A session-cookie policy (SameSite/HttpOnly/Secure) és az Origin allowlist változatlan; új CSRF-token nem létezik.
- A `scheduler.py` forrása érintetlen; a tesztek csak a meglévő viselkedést rögzítik.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

A 2026-12-17-i, a `fix/audit-hh3-bm5-cl09-to8` ágon lefuttatott ellenőrzések:

- Ruff: `All checks passed!` (exit 0);
- basedpyright: `0 errors, 0 warnings, 0 notes` (exit 0);
- teljes pytest: **1082 passed** (exit 0, 57,20 s).

Frontend nem érintett, ezért npm-parancs nem futott. Docker nem indult (a feladat hatókora nem kérte). Két lépcsős review: SPEC-REVIEW-1 és REVIEW-1 egyaránt `VERDICT: APPROVED` (1. kör).

BM-5 workaround-megtartás follow-up (2026-12-17, ugyanaz a branch): a `34226e63` eltávolítás revertelve (`38b21a08`), az új ASGI-szintű regressziós tesztessel együtt:

- Ruff: `All checks passed!` (exit 0);
- basedpyright: `0 errors, 0 warnings, 0 notes` (exit 0);
- teljes pytest: **1079 passed** (exit 0, 56,32 s).

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- Nincs Docker-funkcionális teszt és nincs mérésvégrehajtás (nem teljesítményváltozás).
- Nincs frontend-ellenőrzés (nem érintett).
- A CL-09 döntés a meglévő cookie-/CORS-/Origin-védelemre épül; új origin-policy vagy cookie-flag bevezetésekor a döntést felül kell értékelni.
- A TO-8 tesztek az APScheduler 3.11.3-at feltételezik; a `FastIntervalTrigger` csak test-lokális segéd.