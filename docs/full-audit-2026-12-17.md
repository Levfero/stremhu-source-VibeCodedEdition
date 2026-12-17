# Átfogó audit riport — 2026-12-17

- **Típus:** audit (csak forrásellenőrzés, futtatás nélkül)
- **Státusz:** lezárva, a találatok forrásszinten ellenőrizve
- **Hatókör:** `server/app/` (core + modulok), `client/src/`, Docker/CI/konfiguráció, `server/tests/`, megfigyelhetőség
- **Baseline:** `2576a7072f778676f3625a91330a5ab821c39025` (`test/ai-smoke`), audit-branch: `audit-report-2026-12-17`
- **Módszer:** öt párhuzamos, szigorúan csak-olvasó reviewer vizsgálat (backend core, backend modulok, React kliens, biztonság/konfiguráció, tesztek/megfigyelhetőség), majd szintézis és kézi forrás-ellenőrzés a vitatott találatokra.

Rövidítések: **Effort** S/M/L = erőfeszítés; **[QW]** = quick win.

---

## 1. Quick win-ök (azonnal javítható, S erőfeszítés)

### AW-1 — Csendes boot-sync hiba
- **Hely:** `server/app/sync.py:14`, `sync_database_and_settings`
- **Hiba:** `Exception` elkapása, csak logolás; a hívó felé nem jelez.
- **Miért számít:** kritikus init (szerepkörök, preference-k) hibája mellett inkonzisztens állapotban fut az alkalmazás; nehezen debuggolható futásidejű hibák, potenciális engedély-eltérés.
- **Javítás:** hiba re-raise vagy állapottérítés `main.py`-nak, kontrollált leállással.
- **Effort:** S

### AW-2 — `.env` nincs kizárva a gyökér `.gitignore`-ban
- **Hely:** `.gitignore`
- **Kockázat:** véletlenszerű titok-commit.
- **Javítás:** `.env` sor a `.gitignore`-ba.
- **Effort:** S

### AW-3 — `KeyedLock` nincs unit-tesztelve
- **Hely:** `server/app/common/keyed_lock.py`
- **Miért számít:** a kritikus konkurencia-primitív (stream, torrent_source_provider) ref-counting/kioldási hibája deadlock-hoz vagy race-hez vezet.
- **Javítás:** lock-foglalás, több kulcs, párhuzamos hozzáférés, `_locks` takarítás ref-count=0 esetén unit-tesztek.
- **Effort:** S

### AW-4 — Kemény `time.sleep()` a tesztekben
- **Hely:** `server/tests/test_diagnostics.py`, `server/tests/test_stream_list_cooperative.py`, `server/tests/test_vpn_settings_store.py`
- **Miért számít:** flakiness és lassú CI változó CPU-terhelés mellett.
- **Javítás:** polling vagy `asyncio.wait_for` maximum timeouttal.
- **Effort:** S

### AW-5 — Végtelen cache-idő a rendszerállapotban
- **Hely:** `client/src/shared/queries/system.ts:18`, `getSystemStatus`
- **Hiba:** `staleTime`/`gcTime` = `Infinity`; a UI sosem frissül.
- **Javítás:** pl. 60 000 ms `staleTime`.
- **Effort:** S

### AW-6 — Token-regenerálás race
- **Hely:** `client/src/features/token-regenerate/token-regenerate.tsx:26`
- **Hiba:** a gomb nincs `isPending`-ben tiltva; egyetlen kattintás-sorozat több párhuzamos regenerálást indít.
- **Javítás:** a mutation `isPending` állapotának kötése a gomb `disabled`/spinnerstates-re.
- **Effort:** S–M

### AW-7 — Nem standard auth-hibastátusz (tesztkötött)
- **Hely:** `server/app/modules/auth/service.py:14-28`, `validate`
- **Hiba:** rossz loginra HTTP 404 megy (401 helyett).
- **Ellenőrzés:** a viselkedést a `server/tests/test_auth_rate_limits.py:109, 122, 164` asserteli; a kliensben nincs 404-ág, tehát a frontend nem függ tőle.
- **Javítás:** egységes `401` user-not-found és jelszó-eltérés esetén, **a három tesztassertot módosításával együtt**.
- **Effort:** S

---

## 2. Magas hatású találatok

### HH-1 — Hiányzó 401 response-interceptor
- **Hely:** `client/src/shared/lib/source/source-client-instance.ts:4`
- **Hiba:** nincs 401-kezelés; session-lejárat után a felhasználó elavult védett oldalon marad.
- **Javítás:** axios response interceptor, amely 401-re `/login`-ra irányít (refresh-queue-val).
- **Effort:** M

### HH-2 — NaN-verziók a formokban
- **Hely:** `client/src/features/smart-filter/smart-filter-settings.tsx:83` (`parseInt` NaN-ellenőrzés nélkül), `client/src/routes/relay/settings/-features/speed.tsx:74, 81` (`Number(x) * multiplier` validáció nélkül)
- **HIBA:** érvénytelen input esetén `NaN` megy a backendnek → 400 vagy hibás állapot.
- **Javítás:** zod- vagy számhatár-validáció mielőtt művelet/history.
- **Effort:** S–M

### HH-3 — Repository-ambiguitás update-nél
- **Hely:** `server/app/modules/users/service.py:137`, `update`
- **Hiba:** `create(user)` van használva update-re; ha a repository nem upsert, elsődleges-kulcs-ütközés lehetséges.
- **Javítás:** explicit update vagy upsert-biztosítás.
- **Effort:** M *(Confidence: közepes — a repository implementációját ellenőrizni kell.)*

### HH-4 — Nincs correlation/request ID
- **Hely:** `server/app/main.py`, `server/app/common/logger.py`
- **Miért számít:** egy kérés és a háttérfeladatai/relay-műveletei nincsenek összefűzve; konkurens hibakeresés szinte lehetetlen.
- **Javítás:** middleware + `ContextVar` request_id, amely minden log-recordba bekerül.
- **Effort:** M

### HH-5 — `AbortSignal` nincs továbbítva a query-kben
- **Hely:** `client/src/shared/queries/*.ts`
- **Miért számít:** unmount után is futó hálózati kérések (erőforrás-pazarlás).
- **Javítás:** a `signal` átadása az Orval-generált API-függvényeknek.
- **Effort:** M *(Confidence: közepes.)*

---

## 3. Közepes / alacsony hatású találatok

| # | Azonosító | Hely | Probléma → Javítás | Effort |
|---|---|---|---|---|
| 1 | BC-2 | `server/app/common/auth_rate_limit.py:76`, `admit` | Eviction O(B) scan; 4096 kulcs mellett elfogadható, de egyedi-identitás-burst alatt CPU-spike az auth-útvonalon → timestamp-alapú eviction-sor/LRU. | M |
| 2 | BM-2 | `server/app/modules/stream/router.py:186` | Subtitle-cache process-lokális → multi-worker alatt szorzódó memória, alacsony találati arány → Redis-külső cache, csak horizontális skálázásnál. | L |
| 3 | BM-5 | `server/app/modules/stream/router.py:568` | Kézi header-kapitalizáció törékeny Starlette-verzióváltáskor → Starlette normalizációra bízni. | S |
| 4 | CL-07 | `client/src/shared/queries/system.ts:52` | `fetchQuery` helyett `invalidateQueries` a mutáció után. | S |
| 5 | CL-08 | `client/src/routes/-features/dialogs/dialogs-store.ts:65` | Lebegő `setTimeout` dialog-takarítás → timer-leak esély; store-resetnél clear. | S |
| 6 | CL-09 | `client/src/shared/lib/source/source-client-instance.ts` | CSRF-header hiánya *(feltételezés: a cookie-auth `SameSite`-tel jelenleg nem igényel CSRF-tokent — ellenőrizendő)*. | M |
| 7 | CFG-01 | `Dockerfile` | `apt-get upgrade -y` → nem reprodukálható build; verziózott csomagok vagy stabil base image. | S |
| 8 | CFG-02 | `.github/workflows/reusable-server-test-build.yaml` | Hardcoded `HOST_IP` → workflow input/env. | S |
| 9 | BC-4 | `server/app/common/database.py:33` | `tzlocal` osztály-szintű lekérdezés; `TZ=UTC` envvel megkerülhető. *(Confidence: alacsony.)* | S |

---

## 4. Tesztlefedettség és megfigyelhetőség

| # | Azonosító | Terület | Hiány → Javítás | Effort |
|---|---|---|---|---|
| 1 | TO-4 | Kliens | Nagyon ritka frontend-tesztlefedettség (auth, token-regen, dashboard) → Vitest/Playwright. | L |
| 2 | TO-5 | `modules/playback_histories/background_tasks.py` | Shutdown-drain/failures nincs tesztelve → integrációs teszt. | M |
| 3 | TO-6 | (globális) | Nincs load/terheléses harness (Relay, Indexers, VPN, Singleflight) → locust/k6 baseline. | L |
| 4 | TO-7 | `modules/diagnostics/` | Csak reaktív diagnosztika; nincs `/metrics` (queue depth, latencia, hibaarány) → prometheus-client. | L |
| 5 | TO-8 | `server/app/scheduler.py` | A scheduler magja nincs tesztelve (interval-pontosság, overlap-gátlás). | M |
| 6 | TO-9 | `server/tests/conftest.py` | Globálisan singlethon állapot (`diagnostics_service`, `log_buffer`) fixture-szigetelési kockázata. | M |
| 7 | TO-10 | `modules/vpn/proxy_supervisor.py` | Proxy-lifecycle (process-halál, port-ütközés) nincs tesztelve. *(Confidence: alacsony.)* | M |

---

## 5. Ellenőrzött, korrigált vagy visszavont találatok

- **BM-1 — visszavonva (fals pozitív).** `server/app/modules/vpn/service.py:137-142`: valóban `token_hex(4)`, de a `while config_id in ids:` ciklus ütközésvédelmet biztosít, serta a `MAX_VPN_CONFIGS` limit 400-cal elutasítja a túllépést — konfig-felülírás nem lehetséges.
- **BC-1 — méréskötött, nem quick win.** `server/app/common/database.py:111-114` kommentje szerint a `BoundedSemaphore(1)` szándékos tervezési döntés (hivatkozás: `cr17d-pool-diagnostic-v1`): korlát nélkül a megosztott singleflight-olvasások telítenék a QueuePoolt és folyamatos overflow-kapcsolatnyitást/-zárást (memória) okoznának; az olvasások milliszekundumosak. **Csak mérés után** emelendő a kapacitás (párhuzamos keresési latencia + pool-observáció); ha a jelenlegi 1 nem szűk keresztmetszet, megmarad.
- **BM-3 — valós, de tesztkötött:** lásd AW-7.

## 6. Pozitív megerősítések (documenting-worthy)

- `session_epoch` alapú azonnali session-revocatio (`modules/auth/dependencies.py`).
- Atomikus `session_secret` generálás `0600` joggal (`config.py`).
- `SensitiveNetworkLogFilter` URL-szűrés a httpx logokban (`common/log_safety.py`).
- `Cache-Control: no-store` érzékeny API-útvonalakon (`common/sensitive_responses.py`).
- Multi-scope auth rate limiting (forrás- és account-alapú).
- Race-biztos first-admin bootstrap SQLite-ban.
- Route-szintű code splitting a kliensben (Vite/TanStack Router).

## 7. Explicit feltételezések

- HH-3: a `UsersRepository.create` upsert-magatartása nem ellenőrzött.
- CL-09: a CSRF-igény a backend cookie-scope-jától függ.
- TO-10, BC-4: alacsony confidence, csak jelzés.
- Dependency-sebezhetőségek: CVE-lista nem volt behúzva (audit-futtatás nélkül); a `package-lock.json` jelenléte rendben.

---

## 8. Prioritási terv

**Azonnali (quick win-ök):** AW-1 … AW-7.

**Rövid táv (1–2 hét):** HH-1 (401-interceptor + refresh-queue), HH-2 (NaN-validáció), HH-5 (AbortSignal), HH-3 (repository-upsert tisztázás), HH-4 (correlation ID), CL-07/CL-08/CL-09, CFG-01/CFG-02, BC-2 (ha a kulcsszám nő).

**Mérés utáni döntés:** BC-1 — csak a valós terhelés alatti shared-read sorforgalom és pool-overflow-arány mérése után.

**Hosszú táv:** BM-2 (külső subtitle-cache csak horizontális skálázásnál), TO-4 … TO-10.

**Összkép:** az architecture érett (erős auth, log-safety, singleflight, lifecycle); a legértékesebb azonnali nyereség a boot-sync fail-closed tétele, a `.gitignore`-hézag és a kliens-401-kezelés. A legnagyobb strukturális hiány a tesztlefedettség (KeyedLock, scheduler, kliens) és a megfigyelhetőség (correlation ID, metrikák).