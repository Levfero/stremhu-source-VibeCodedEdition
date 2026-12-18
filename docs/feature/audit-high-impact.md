---
doc_id: "feature-audit-high-impact"
title: "Audit-javítások (HH-1, HH-2, HH-4) — 401 interceptor, űrlapvalidáció, X-Request-ID korreláció"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["HH-1", "HH-2", "HH-4", "401", "interceptor", "form-validation", "X-Request-ID", "correlation", "logging", "request-id"]
source_commit: "b0642cef"
baseline: "fix/audit-high-impact@b0642cef (HH-1/HH-2 e78ad55e, HH-4 b0642cef); s4pp1/stremhu-source@8c99c7d (feature origin)"
verification: "HH-1/HH-2 (e78ad55e): Vitest 8 fájl / 33 teszt (5 új interceptor-eset), lint, format, build sikeres; 2026-12-17. HH-4 (b0642cef): Ruff, basedpyright 0 hiba, pytest 1064 passed (6 új eset a test_request_id.py-ban, a test_diagnostics ellenőrzései igazítva); 2026-12-17"
structure_reviewed: "2026-12-17"
related_docs: ["docs/full-audit-2026-12-17.md", "docs/feature/admin-log-viewer.md", "docs/AI-INDEX.md"]
source_paths: ["client/src/shared/lib/source/source-client-instance.ts", "client/src/shared/lib/source/source-client-instance.test.ts", "client/src/features/smart-filter/smart-filter-settings.tsx", "client/src/routes/_protected/relay/settings/-features/speed.tsx", "server/app/common/logger.py", "server/app/main.py", "server/tests/test_request_id.py", "server/tests/test_diagnostics.py"]
---

# Audit-javítások (HH-1, HH-2, HH-4)

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Beolvasztva a `main`-be (`4ed3174d`, #46, 2026-12-17); eredeti ág: `fix/audit-high-impact` (`e78ad55e`, `b0642cef`). A tételek a [2026-12-17-i teljes audit](../full-audit-2026-12-17.md) lezárt pillanatképéből származnak.

**Kapcsolódó:** [Teljes audit 2026-12-17](../full-audit-2026-12-17.md) · [Admin naplónéző](admin-log-viewer.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és hatókör](#doc-cel)
- [HH-1 — a 401-es válaszok interceptora](#doc-hh1)
- [HH-2 — Űrlapvalidáció (NaN és tartomány)](#doc-hh2)
- [HH-4 — X-Request-ID middleware és naplókorreláció](#doc-hh4)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és hatókör

Ez a dokumentum a [2026-12-17-i teljes audit](../full-audit-2026-12-17.md) három nagy hatású, alacsony kockázatú tételének javítását írja le:

- **HH-1:** axios 401-interceptor a kliensben (`e78ad55e`);
- **HH-2:** NaN- és tartományellenőrzés a smart-filter és a relay-sebesség űrlapján (`e78ad55e`);
- **HH-4:** `X-Request-ID` korrelációs middleware és a naplóüzeneteket nem módosító naplószűrő a szerveren (`b0642cef`).

Ez a referencia a jelenlegi implementációt írja le; az audit maga lezárt pillanatkép, eltérés esetén az aktuális forrás a mérvadó.

<!-- doc-anchor:doc-hh1 -->
<a id="doc-hh1"></a>
## HH-1 — a 401-es válaszok interceptora

Hely: [client/src/shared/lib/source/source-client-instance.ts](../../client/src/shared/lib/source/source-client-instance.ts).

A közös `AXIOS_INSTANCE` response interceptora váratlan 401-es válasznál egyszer, teljes oldalbetöltéssel a `/login` oldalra navigál. Invariánsok:

- **Single-flight:** a `redirectPending` jelző miatt egy oldalbetöltésen belül csak egy átirányítás indul;
- **Kihagyások:** nem indul átirányítás az `/api/auth/` kezdetű végpontok (pl. maga a bejelentkezés) hibáinál, és akkor sem, ha a felhasználó már a `/login` oldalon van;
- **A hiba mindig továbbmegy:** az interceptor minden esetben továbbadja a hibát, így a toastok és a lekérdezések hibaállapotai változatlanul működnek.

<!-- doc-anchor:doc-hh2 -->
<a id="doc-hh2"></a>
## HH-2 — Űrlapvalidáció (NaN és tartomány)

- [client/src/features/smart-filter/smart-filter-settings.tsx](../../client/src/features/smart-filter/smart-filter-settings.tsx): a limit `Number.isFinite`-ellenőrzés után, az `[1, 50]` tartományra korlátozva kerül a mezőbe (`Math.min(50, Math.max(1, val))`), így sem `NaN`, sem a határokon kívüli érték nem juthat a beállításba.
- [client/src/routes/_protected/relay/settings/-features/speed.tsx](../../client/src/routes/_protected/relay/settings/-features/speed.tsx): ha a letöltési vagy a feltöltési érték nem véges szám, az `onSubmit` magyar nyelvű hibaüzenetet (toastot) jelenít meg (`'Érvénytelen sebességérték. Kérlek, ellenőrizd a beállításokat.'`), és **nem hívja meg** az `updateSetting`-et; a null értékből 0 lesz (nincs korlát), a szorzó továbbra is `125_000`.

<!-- doc-anchor:doc-hh4 -->
<a id="doc-hh4"></a>
## HH-4 — X-Request-ID middleware és naplókorreláció

Hely: [server/app/main.py](../../server/app/main.py) (`RequestIDMiddleware`), [server/app/common/logger.py](../../server/app/common/logger.py) (`REQUEST_ID_VAR`, `resolve_request_id`, `RequestIDLogFilter`).

- **Tiszta ASGI middleware** (nem `BaseHTTPMiddleware`), ezért a streamelt média- és feliratválaszokat nem puffereli. A legkülső saját middleware-ek egyikeként fut.
- **Azonosító-feloldás:** a bejövő `X-Request-ID` csak akkor marad meg, ha megfelel a szigorú `^[A-Za-z0-9._-]{1,64}$` mintának; egyébként új, 12 hexadecimális karakterből álló azonosító készül (`secrets.token_hex(6)`).
- **Terjedés:** a middleware a `REQUEST_ID_VAR` ContextVart a kérés teljes további feldolgozására beállítja, majd a `finally` ágban visszaállítja; az `owned_to_thread` módosítás nélkül átadja a munkaszálaknak.
- **Visszaadás a válaszban:** a `http.response.start` üzenet headerei közül eltávolítja a már meglévő `x-request-id`-t (kis- és nagybetűtől függetlenül), majd hozzáadja a sajátját. Ha az alkalmazás még a válasz megkezdése előtt kivételt dob, a middleware egy minimális, a kérésazonosítót is tartalmazó 500-as választ küld, majd továbbdobja a kivételt.
- **Naplózás:** a `RequestIDLogFilter` minden naplórekordon beállítja a `record.request_id` mezőt (kérésen kívül `-`), mást viszont **nem módosít**: sem a `msg`, sem az `args`, sem az `exc_info` nem változik. A `[req=...]` előtag kizárólag a formátumból jön (a konzolon: `[req=%(request_id)s] %(message)s`).
- **Kötött sorrend:** a szűrőt a `SensitiveNetworkLogFilter` **után** kell felvenni, hogy soha ne alakítson szöveggé olyan kivételt, amelyet a biztonsági szűrő még nem vizsgált meg vagy nem cserélt le.
- **Admin naplópuffer:** csak a `record.getMessage()` szövegét jeleníti meg, ezért ott a `[req=...]` előtag nem látszik (elfogadott kompromisszum; emiatt nem érdemes a `msg`-t módosítani).

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

- HH-1/HH-2 (`e78ad55e`): 5 új Vitest-eset az interceptorhoz; teljes vitest 8 fájl / 33 teszt, `lint`, `format`, `build` sikeres (2026-12-17).
- HH-4 (`b0642cef`): 6 új pytest-eset a [test_request_id.py](../../server/tests/test_request_id.py)-ban, a [test_diagnostics.py](../../server/tests/test_diagnostics.py) ellenőrzései igazítva; Ruff tiszta, basedpyright 0 hiba, teljes pytest **1064 passed** (2026-12-17).
- Docker A/B mérés nem futott; a tételek funkcionális javítások, ezért nincs hozzájuk mérési kapu.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- A `redirectPending` jelző az oldal újratöltéséig érvényben marad; ez szándékos (ha egyszerre több kérés kap 401-et, akkor is csak egy átirányítás indul).
- A generált azonosító globális egyedisége nem garantált; csak arra való, hogy az egy kéréshez tartozó naplóbejegyzések összeköthetők legyenek.
- Az admin naplópufferben a `[req=...]` előtag hiánya ismert viselkedés, nem hiba.