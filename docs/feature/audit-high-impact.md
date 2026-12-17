---
doc_id: "feature-audit-high-impact"
title: "Audit-javítások (HH-1, HH-2, HH-4) — 401 interceptor, űrlapvalidáció, X-Request-ID korreláció"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["HH-1", "HH-2", "HH-4", "401", "interceptor", "form-validation", "X-Request-ID", "correlation", "logging", "request-id"]
source_commit: "b0642cef"
baseline: "fix/audit-high-impact@b0642cef (HH-1/HH-2 e78ad55e, HH-4 b0642cef); s4pp1/stremhu-source@8c99c7d (feature origin)"
verification: "HH-1/HH-2 (e78ad55e): Vitest 8 fájl / 33 teszt (5 új interceptor-eset), lint, format, build sikeres; 2026-12-17. HH-4 (b0642cef): Ruff, basedpyright 0 hiba, pytest 1064 passed (6 új eset a test_request_id.py-ban, test_diagnostics assertion-ok igazítva); 2026-12-17"
structure_reviewed: "2026-12-17"
related_docs: ["docs/full-audit-2026-12-17.md", "docs/feature/admin-log-viewer.md", "docs/AI-INDEX.md"]
source_paths: ["client/src/shared/lib/source/source-client-instance.ts", "client/src/shared/lib/source/source-client-instance.test.ts", "client/src/features/smart-filter/smart-filter-settings.tsx", "client/src/routes/_protected/relay/settings/-features/speed.tsx", "server/app/common/logger.py", "server/app/main.py", "server/tests/test_request_id.py", "server/tests/test_diagnostics.py"]
---

# Audit-javítások (HH-1, HH-2, HH-4)

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Implementálva a `fix/audit-high-impact` ágon (`e78ad55e`, `b0642cef`); a `main`-be még nincs beolvasztva. A tételek a [2026-12-17-i teljes audit](../full-audit-2026-12-17.md) lezárt pillanatképéből származnak.

**Kapcsolódó:** [Teljes audit 2026-12-17](../full-audit-2026-12-17.md) · [Admin naplónéző](admin-log-viewer.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és hatókör](#doc-cel)
- [HH-1 — 401-válasz interceptor](#doc-hh1)
- [HH-2 — Űrlapvalidáció (NaN és tartomány)](#doc-hh2)
- [HH-4 — X-Request-ID middleware és naplókorreláció](#doc-hh4)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és hatókör

A [2026-12-17-i teljes audit](../full-audit-2026-12-17.md) három nagy hatású, alacsony kockázatú tétele ez a dokumentum írja le:

- **HH-1:** axios 401-interceptor a kliensben (`e78ad55e`);
- **HH-2:** NaN- és tartományvalidáció a smart-filter és a relay sebesség űrlapjában (`e78ad55e`);
- **HH-4:** `X-Request-ID` korrelációs middleware és nem mutáló naplószerkesztő a szerveren (`b0642cef`).

Ez a referencia a jelenlegi implementációt írja le; az audit maga a lezárt pillanatkép, az aktuális forrás dönt.

<!-- doc-anchor:doc-hh1 -->
<a id="doc-hh1"></a>
## HH-1 — 401-válasz interceptor

Hely: [client/src/shared/lib/source/source-client-instance.ts](../../client/src/shared/lib/source/source-client-instance.ts).

A közös `AXIOS_INSTANCE` response-interceptora váratlan 401-re egyszeri teljes navigációt hajt végre a `/login`ra. Invariánsok:

- **Single-flight:** a `redirectPending` zászló miatt egy oldalon csak egy átirányítás indul;
- **Kihagyások:** az `/api/auth/` előtagú végpontok (pl. a login maga) és a már `/login` oldalon tartózkodó felhasználó nem indít új átirányítást;
- **Mindig re-reject:** az interceptor a hibát mindig továbbadja, így a toastok és a query-hibállapotok változatlanul működnek.

<!-- doc-anchor:doc-hh2 -->
<a id="doc-hh2"></a>
## HH-2 — Űrlapvalidáció (NaN és tartomány)

- [client/src/features/smart-filter/smart-filter-settings.tsx](../../client/src/features/smart-filter/smart-filter-settings.tsx): a limit `Number.isFinite` őrzetssel, `[1, 50]` tartományra szorítva kerül a mezőbe (`Math.min(50, Math.max(1, val))`), így NaN és a határokon kívüli érték nem jut a beállításba.
- [client/src/routes/_protected/relay/settings/-features/speed.tsx](../../client/src/routes/_protected/relay/settings/-features/speed.tsx): az `onSubmit` nem véges letöltési/feltöltési értéket detektál, magyar hiba-toastot ad (`'Érvénytelen sebességérték. Kérlek ellenőrizd a beállításokat.'`), és **nem hívja meg** az `updateSetting`-et; a null értéket 0-nak képezi (korlát nélkül), a szorzó `125_000` maradt.

<!-- doc-anchor:doc-hh4 -->
<a id="doc-hh4"></a>
## HH-4 — X-Request-ID middleware és naplókorreláció

Hely: [server/app/main.py](../../server/app/main.py) (`RequestIDMiddleware`), [server/app/common/logger.py](../../server/app/common/logger.py) (`REQUEST_ID_VAR`, `resolve_request_id`, `RequestIDLogFilter`).

- **Tiszta ASGI middleware** (nincs `BaseHTTPMiddleware`), így a streamelt média/felirat-válaszok nem bufferződnek. A legkülső user-middlewaresorént fut.
- **Azonosító-feloldás:** a bejövő `X-Request-ID` csak a szigorú `^[A-Za-z0-9._-]{1,64}$` mintának eleget téve kerül újrahasznosításra; egyébként 12 hex karakteres fallback (`secrets.token_hex(6)`).
- **Terjedés:** a `REQUEST_ID_VAR` ContextVar-t az egész downstream stackra beállítja, `finally`-ben visszaállítja; az `owned_to_thread` változatlanul terjeszti.
- **Visszafelfestés:** a `http.response.start` headerlistájából a kis-névű egyezést kiszedi, majd felfesti a kanonikus `x-request-id`-t. Ha a downstream a válasz megkezdése előtt kivételt dob, a middleware egy minimális 500-ast bocsát ki a korrelációs azonosítóval, majd újradobja.
- **Naplózás:** a `RequestIDLogFilter` minden record-ra ráteszi a `record.request_id`-t (kérésen kívül `-`), **nem mutál** semmit: a `msg`-t, `args`-t és `exc_info`-t sem; a `[req=...]` prefix kizárólag a formátumból jön (console: `[req=%(request_id)s] %(message)s`).
- **Soringi szerződés:** a filtert a `SensitiveNetworkLogFilter` **mögé** kell fűzni, hogy soha ne stringeljen újra olyan kivételt, amit a safety filter még nem vizsgált/kicserélt.
- **Admin log-buffer:** csak `record.getMessage()`-t renderel, ezért ott a `[req=...]` prefix nem látszik (elfogadott kompromisszum; a `msg` mutálása nem érdemes).

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

- HH-1/HH-2 (`e78ad55e`): 5 új Vitest-eset az interceptorhoz; teljes vitest 8 fájl / 33 teszt, `lint`, `format`, `build` sikeres (2026-12-17).
- HH-4 (`b0642cef`): 6 új pytest-eset a [test_request_id.py](../../server/tests/test_request_id.py)-ban, a [test_diagnostics.py](../../server/tests/test_diagnostics.py) assertion-jei igazítva; Ruff tiszta, basedpyright 0 hiba, teljes pytest **1064 passed** (2026-12-17).
- Docker A/B mérés nem futott; a tételek funkcionális javítások, nincs méréskapus.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- A `redirectPending` zászló az oldal újratöltéséig marad; ez szándékos (egy kérés-csoportra egy átirányítás).
- A fallback azonosító nem garancia a globális egyediségre, csak korrelációra ugyanazon kérés-láncán belül.
- Az admin log-bufferben a `[req=...]` prefix hiánya tudott viselkedés, nem hiba.