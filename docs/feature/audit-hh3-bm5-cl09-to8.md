---
doc_id: "feature-audit-hh3-bm5-cl09-to8"
title: "Audit-javítások (HH-3, BM-5, CL-09, TO-8) — users-perzisztencia, header-normalizálás, CSRF-döntés, scheduler-tesztek"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["HH-3", "BM-5", "CL-09", "TO-8", "users", "api-key", "headers", "csrf", "scheduler", "audit"]
source_commit: "e0ec6007"
baseline: "origin/main@e0ec6007 (PR-baseline); s4pp1/stremhu-source@8c99c7d (upstream funkcióeredet)"
verification: "HH-3/BM-5/CL-09/TO-8 (fix/audit-hh3-bm5-cl09-to8, baseline e0ec6007): Ruff `All checks passed!`, basedpyright `0 errors, 0 warnings, 0 notes`, teljes pytest 1082 passed (57,20 s); kétlépcsős review (SPEC-REVIEW-1, REVIEW-1) VERDICT: APPROVED (1. kör); 2026-12-17. A BM-5 workaround megtartása utáni ellenőrzés: Ruff `All checks passed!`, basedpyright `0 errors, 0 warnings, 0 notes`, teljes pytest 1079 passed (56,32 s); 2026-12-17"
structure_reviewed: "2026-12-17"
related_docs: ["docs/feature/audit-high-impact.md", "docs/feature/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/modules/users/service.py", "server/app/modules/stream/router.py", "server/app/main.py", "server/app/common/session_origin.py", "server/app/common/session_cookie.py", "server/tests/test_manual_tls.py", "server/tests/test_users_update_persistence.py", "server/tests/test_stream_header_normalization.py", "server/tests/test_scheduler.py"]
---

# Audit-javítások (HH-3, BM-5, CL-09, TO-8)

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Beolvasztva a `main`-be (`140844ff`, #48, 2026-12-17); eredeti ág: `fix/audit-hh3-bm5-cl09-to8` (baseline `e0ec6007`). Egyik tétel sem változtat a viselkedésen: a HH-3 magyarázó kommenteket és tesztet kapott, a BM-5 workaroundja megmaradt, és teszt rögzíti, a CL-09 egy döntést dokumentál, a TO-8 pedig kizárólag teszteket ad hozzá.

**Kapcsolódó:** [Audit-javítások (HH-1, HH-2, HH-4)](audit-high-impact.md) · [Feature-katalógus](README.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és hatókör](#doc-cel)
- [HH-3 — a UsersService frissítésének és az api_key újragenerálásának perzisztenciája](#doc-hh3)
- [BM-5 — nagy kezdőbetűs stream-headerek: szándékos upstream kompatibilitási workaround, megtartva](#doc-bm5)
- [CL-09 — döntés a CSRF-tokenről](#doc-cl09)
- [TO-8 — determinisztikus scheduler-tesztek](#doc-to8)
- [Érintett fájlok](#doc-fajlok)
- [Kritikus invariánsok](#doc-invariansok)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és hatókör

A 2026-12-17-i teljes audit négy munkacsomagjának lezárása: HH-3 (a felhasználók mentési viselkedésének rögzítése), BM-5 (döntés a headernevek nagybetűsítéséről: a workaround marad), CL-09 (formális döntés arról, hogy nem kell CSRF-token) és TO-8 (a scheduler lefedése determinisztikus tesztekkel). A branch baseline-ja `e0ec60074d66dc041996d55c475de9aa0950a1d1` (`origin/main`). A felhasználó számára látható viselkedés nem változott, ezért a README 1.1-es funkcionális táblázatát ez nem érinti.

<!-- doc-anchor:doc-hh3 -->
<a id="doc-hh3"></a>
## HH-3 — a UsersService frissítésének és az api_key újragenerálásának perzisztenciája

**Megállapítás:** a `UsersService.update` és a `regenerate_api_key` a végén a `UsersRepository.create` metódust hívja (add + flush), ami egy már perzisztens példánynál ismételt beszúrásnak tűnhet. Perzisztens példánynál ez biztonságos, mert a flush nem hoz létre második sort, ezért a viselkedés **megmaradt**; a `server/app/modules/users/service.py` két hívási helye magyarázó kommentet kapott.

**Rögzítés:** a `server/tests/test_users_update_persistence.py` új regressziós tesztjei ellenőrzik, hogy

- az egymást követő frissítések mind megmaradnak;
- az `api_key` újrageneráláskor ténylegesen megváltozik, és az új érték mentésre kerül;
- a jelszó módosításának mellékhatásai megtörténnek: `bump_session_epoch`, `db.expire`, `mark_stream_cache_dirty`.

<!-- doc-anchor:doc-bm5 -->
<a id="doc-bm5"></a>
## BM-5 — nagy kezdőbetűs stream-headerek: szándékos upstream kompatibilitási workaround, megtartva

A `server/app/modules/stream/router.py` `_apply_capitalized_headers` segédfüggvényét az upstream karbantartója a `dd1cee67` commitban („Stream headers felülírása”, az `upstream/main` része) vezette be, hogy a lejátszókkal kompatibilis maradjon a szerver: a `Content-Length`, `Content-Range`, `Accept-Ranges`, `Cache-Control` és `Content-Type` headerek neve nagy kezdőbetűkkel kerül a hálózatra. A `34226e63` commit feleslegesnek ítélte és eltávolította a függvényt, de végül a **megtartása** mellett döntöttünk: a `38b21a08` revert visszaállította. Az új, ASGI-szintű regressziós teszt (`server/tests/test_stream_header_normalization.py`) rögzíti, hogy a stream HEAD- és Range-es GET-válaszaiban, valamint a feliratválaszokban a nyers `http.response.start` üzenet pontosan ilyen írásmóddal tartalmazza ezeket a headerneveket.

<!-- doc-anchor:doc-cl09 -->
<a id="doc-cl09"></a>
## CL-09 — döntés a CSRF-tokenről

**Típus:** döntés. **Státusz:** megvalósult / elfogadva.

Döntés: **nem vezetünk be CSRF-tokent.** A meglévő védelem elegendő:

- a `stremhu.source` session cookie `SameSite=Lax` + `HttpOnly` + `Secure`; a `Secure` jelző alól egyetlen kivétel van, a MANUAL mód közvetlen címe (lásd lent);
- a CORS `allow_credentials=False`;
- a cookie-val hitelesített, állapotmódosító kéréseknél a szerver az engedélyezett Origin-listát is ellenőrzi (`server/app/common/session_origin.py`).

A döntést a `server/app/main.py` kommentje rögzíti a `SessionCookieMiddleware` felett. A frontendet nem kellett módosítani.

**Újraértékelés (2026-12-18, `fix/manual-tls` ág):** a felület MANUAL módban azt ígéri, hogy hibás fordított proxy esetén a szerver a `http://<HOST_IP>:<port>` címen elérhető. Ott eddig nem lehetett belépni: az Origin-szabály 403-as választ adott, és a böngésző a `Secure` sütit sem tárolta volna. Mostantól ez az egy cím kivétel, a következő feltételekkel:

- a mentett hálózati mód MANUAL, és a proxyt nem a `REVERSE_PROXY_DOMAIN` környezeti változó adja meg;
- az Origin pontosan a `http://<HOST_IP>:<port>`, és a kérés ugyanerre a címre érkezik (`Host`), vagyis a titkosítatlan oldal a proxy `https://` címére nem küldhet kérést.

A `Secure` jelző csak ilyen kérésnél marad el (`server/app/common/session_cookie.py`). Fordított proxy mögött a böngésző `https://` origint küld, ezért ott a süti védett marad, akkor is, ha a proxy HTTP-n beszél a szerverrel. A `SameSite=Lax` és az Origin-ellenőrzés a közvetlen címen is érvényes, ezért CSRF-token továbbra sem kell.

A kivétel célja, hogy aki tévedésből választja a „Reverse Proxy” módot, vagy rossz domaint ad meg, ne zárja ki magát a felületről. A közvetlen címen belépve visszaválthat helyi módra; ezután a titkosítatlan cím kivétele azonnal megszűnik.

<!-- doc-anchor:doc-to8 -->
<a id="doc-to8"></a>
## TO-8 — determinisztikus scheduler-tesztek

Új tesztfájl: `server/tests/test_scheduler.py`, 7 determinisztikus teszttel:

1. az időzített feladat a megadott időközönként ismétlődően lefut;
2. ugyanaz a feladat soha nem fut egyszerre két példányban (`max_instances=1`);
3. egy elakadt feladat után a kimaradt futások nem indulnak el tömegesen;
4. a `stop_admission` után új feladat már nem vehető fel, és a `start` is hibát dob;
5. az `aclose` megszakítja a futó feladatot, és többször is gond nélkül meghívható;
6. a feladat hibája `ScheduledWorkError`-ba csomagolva jelenik meg, az eredeti hibaüzenet kiszivárgása nélkül;
7. a `CancelledError` csomagolás nélkül megy tovább.

A `scheduler.py` forrása **nem változott**. A tesztek saját, csak a tesztfájlban létező `FastIntervalTrigger`-t használnak, mert az APScheduler 3.11.3 `IntervalTrigger` osztálya nem kezel ezredmásodperces időközt.

<!-- doc-anchor:doc-fajlok -->
<a id="doc-fajlok"></a>
## Érintett fájlok

| Fájl | Változás |
|---|---|
| `server/app/modules/users/service.py` | magyarázó komment a `UsersRepository.create` két hívási helyén (HH-3) |
| `server/app/modules/stream/router.py` | az `_apply_capitalized_headers` megmaradt (a `34226e63` visszavonva); ASGI-szintű regressziós teszt rögzíti (BM-5) |
| `server/app/main.py` | a döntést rögzítő komment a `SessionCookieMiddleware` felett (CL-09) |
| `server/app/common/session_cookie.py`, `server/app/common/session_origin.py` | a MANUAL mód közvetlen címének kivétele (CL-09, 2026-12-18) |
| `server/tests/test_users_update_persistence.py` | új regressziós teszt (HH-3) |
| `server/tests/test_stream_header_normalization.py` | új ASGI-szintű regressziós teszt (BM-5) |
| `server/tests/test_scheduler.py` | új tesztfájl 7 teszttel (TO-8) |

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Kritikus invariánsok

- A felhasználók frissítésének viselkedése nem változott; a flush-alapú mentés megmaradt, és most már dokumentált.
- A stream- és feliratválaszokban az öt megnevezett header (`Content-Length`, `Content-Range`, `Accept-Ranges`, `Cache-Control`, `Content-Type`) neve nagy kezdőbetűkkel kerül a hálózatra (upstream `dd1cee67` workaround); a Starlette normalizálása ezt önmagában nem biztosítja.
- A HEAD-válasz törzse üres marad; a Range 200/206 szemantika változatlan.
- A session-cookie policy (SameSite/HttpOnly/Secure) és az Origin allowlist csak a CL-09 újraértékelésében leírt közvetlen címen tér el; CSRF-token továbbra sincs.
- A `scheduler.py` forrása érintetlen; a tesztek csak a meglévő viselkedést rögzítik.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

A `fix/audit-hh3-bm5-cl09-to8` ágon 2026-12-17-én lefuttatott ellenőrzések:

- Ruff: `All checks passed!` (exit 0);
- basedpyright: `0 errors, 0 warnings, 0 notes` (exit 0);
- teljes pytest: **1082 passed** (exit 0, 57,20 s).

A frontend nem érintett, ezért npm-parancs nem futott. Docker nem indult (a feladat hatóköre nem kérte). Kétlépcsős review: a SPEC-REVIEW-1 és a REVIEW-1 eredménye egyaránt `VERDICT: APPROVED` (1. kör).

Ellenőrzés a BM-5 workaround visszaállítása után (2026-12-17, ugyanazon a branchen): a `34226e63` eltávolítását a `38b21a08` visszavonta, és elkészült az új ASGI-szintű regressziós teszt:

- Ruff: `All checks passed!` (exit 0);
- basedpyright: `0 errors, 0 warnings, 0 notes` (exit 0);
- teljes pytest: **1079 passed** (exit 0, 56,32 s).

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- Dockeres funkcionális teszt és mérés nem készült (a módosítás nem érinti a teljesítményt).
- Frontend-ellenőrzés nem futott (a frontend nem érintett).
- A MANUAL mód közvetlen `http://` címén a jelszó és a süti titkosítatlanul halad, ezért ez a cím csak megbízható helyi hálózaton, a proxy javításáig használható.
- Ha ugyanarra az IP-címre a böngésző korábban `Secure` sütit kapott (önaláírt tanúsítvánnyal futó LOCAL mód), a titkosítatlan címen nem írhatja felül; ilyenkor a régi sütit törölni kell.
- A CL-09 döntés a meglévő cookie-/CORS-/Origin-védelemre épül; ha az Origin-szabály vagy a cookie-beállítások változnak, a döntést újra kell értékelni.
- A TO-8 tesztek az APScheduler 3.11.3-at feltételezik; a `FastIntervalTrigger` csak a tesztfájlban használt segédosztály.