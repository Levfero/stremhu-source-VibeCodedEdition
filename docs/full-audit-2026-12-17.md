# Átfogó auditjelentés — 2026-12-17

- **Típus:** audit (csak forrásellenőrzés, futtatás nélkül)
- **Státusz:** lezárva, a találatok forrásszinten ellenőrizve
- **Hatókör:** `server/app/` (core + modulok), `client/src/`, Docker/CI/konfiguráció, `server/tests/`, megfigyelhetőség
- **Baseline:** `2576a7072f778676f3625a91330a5ab821c39025` (`test/ai-smoke`), audit-branch: `audit-report-2026-12-17`
- **Módszer:** öt párhuzamos, szigorúan csak olvasási jogú review (backend core, backend modulok, React-kliens, biztonság/konfiguráció, tesztek/megfigyelhetőség), majd szintézis és a vitatott találatok kézi ellenőrzése a forrásban.

Rövidítések: **Effort** = ráfordítás (S/M/L); **[QW]** = quick win (gyorsan javítható tétel).

---

## 1. Quick winek (azonnal javítható, kis ráfordítású tételek)

### AW-1 — Csendes boot-sync hiba
- **Hely:** `server/app/sync.py:14`, `sync_database_and_settings`
- **Hiba:** elkapja az `Exception`-t, de csak naplózza; a hívónak nem jelzi a hibát.
- **Miért számít:** ha egy kritikus inicializálási lépés (szerepkörök, preferenciák) meghiúsul, az alkalmazás inkonzisztens állapotban fut tovább; ez nehezen visszakereshető futásidejű hibákhoz és akár hibás jogosultságokhoz vezethet.
- **Javítás:** a hiba továbbdobása vagy az állapot visszaadása a `main.py`-nak, szabályos leállással.
- **Effort:** S

### AW-2 — `.env` nincs kizárva a gyökér `.gitignore`-ban
- **Hely:** `.gitignore`
- **Kockázat:** titkok véletlen commitolása.
- **Javítás:** a `.env` felvétele a `.gitignore`-ba.
- **Effort:** S

### AW-3 — A `KeyedLock`-hoz nincs egységteszt
- **Hely:** `server/app/common/keyed_lock.py`
- **Miért számít:** erre a konkurenciakezelő elemre a `stream` és a `torrent_source_provider` is épít; ha a referenciaszámlálás vagy a lock elengedése hibás, az deadlockhoz vagy versenyhelyzethez vezet.
- **Javítás:** egységtesztek a lock megszerzésére, több kulcsra, a párhuzamos hozzáférésre, valamint arra, hogy a `_locks` bejegyzése nulla referenciaszámnál törlődik.
- **Effort:** S

### AW-4 — Fix `time.sleep()` várakozások a tesztekben
- **Hely:** `server/tests/test_diagnostics.py`, `server/tests/test_stream_list_cooperative.py`, `server/tests/test_vpn_settings_store.py`
- **Miért számít:** változó CPU-terhelés mellett a tesztek eredménye bizonytalan (flaky), a CI pedig lassú.
- **Javítás:** polling vagy `asyncio.wait_for` felső időkorláttal.
- **Effort:** S

### AW-5 — Végtelen cache-idő a rendszerállapotnál
- **Hely:** `client/src/shared/queries/system.ts:18`, `getSystemStatus`
- **Hiba:** a `staleTime` és a `gcTime` értéke `Infinity`, ezért a felület sosem frissül.
- **Javítás:** pl. 60 000 ms `staleTime`.
- **Effort:** S

### AW-6 — Versenyhelyzet a token újragenerálásakor
- **Hely:** `client/src/features/token-regenerate/token-regenerate.tsx:26`
- **Hiba:** a gomb `isPending` állapotban nincs letiltva, így gyors, egymás utáni kattintásokkal több párhuzamos újragenerálás is elindítható.
- **Javítás:** a gomb `disabled` állapotát és a töltésjelzőt a mutáció `isPending` állapotához kell kötni.
- **Effort:** S–M

### AW-7 — Nem szabványos hitelesítési hibakód (tesztek rögzítik)
- **Hely:** `server/app/modules/auth/service.py:14-28`, `validate`
- **Hiba:** hibás bejelentkezésre HTTP 404 a válasz (401 helyett).
- **Ellenőrzés:** ezt a viselkedést a `server/tests/test_auth_rate_limits.py:109, 122, 164` sorai ellenőrzik; a kliensben nincs 404-es ág, tehát a frontend nem függ tőle.
- **Javítás:** egységes `401`, akár nem létezik a felhasználó, akár hibás a jelszó, **a három tesztellenőrzés módosításával együtt**.
- **Effort:** S

---

## 2. Magas hatású találatok

### HH-1 — Hiányzó 401-es response interceptor
- **Hely:** `client/src/shared/lib/source/source-client-instance.ts:4`
- **Hiba:** nincs 401-kezelés; a munkamenet lejárta után a felhasználó egy elavult, védett oldalon marad.
- **Javítás:** axios response interceptor, amely 401-nél a `/login` oldalra irányít (refresh queue-val).
- **Effort:** M

### HH-2 — `NaN` értékek az űrlapokon
- **Hely:** `client/src/features/smart-filter/smart-filter-settings.tsx:83` (`parseInt` NaN-ellenőrzés nélkül), `client/src/routes/relay/settings/-features/speed.tsx:74, 81` (`Number(x) * multiplier` validáció nélkül)
- **Hiba:** érvénytelen bevitelnél `NaN` jut el a backendhez → 400-as válasz vagy hibás állapot.
- **Javítás:** zod-alapú vagy számhatár-ellenőrzés még a művelet végrehajtása előtt.
- **Effort:** S–M

### HH-3 — Félreérthető repository-hívás frissítéskor
- **Hely:** `server/app/modules/users/service.py:137`, `update`
- **Hiba:** a frissítés a `create(user)` metódust hívja; ha a repository nem upsertet végez, ütközhet az elsődleges kulcs.
- **Javítás:** explicit frissítés, vagy annak biztosítása, hogy a hívás upsertként működjön.
- **Effort:** M *(Bizonyosság: közepes — a repository implementációját ellenőrizni kell.)*

### HH-4 — Nincs kérésazonosító (correlation/request ID)
- **Hely:** `server/app/main.py`, `server/app/common/logger.py`
- **Miért számít:** egy kérés naplóbejegyzései nem köthetők össze a háttérfeladataival és a relay-műveleteivel, ezért párhuzamos kérések mellett szinte lehetetlen a hibakeresés.
- **Javítás:** middleware és `ContextVar`-ban tárolt `request_id`, amely minden naplórekordba bekerül.
- **Effort:** M

### HH-5 — Az `AbortSignal` nem jut el a lekérdezésekhez
- **Hely:** `client/src/shared/queries/*.ts`
- **Miért számít:** a hálózati kérések a komponens eltávolítása (unmount) után is tovább futnak (erőforrás-pazarlás).
- **Javítás:** a `signal` átadása az Orval-generált API-függvényeknek.
- **Effort:** M *(Bizonyosság: közepes.)*

---

## 3. Közepes / alacsony hatású találatok

| # | Azonosító | Hely | Probléma → Javítás | Effort |
|---|---|---|---|---|
| 1 | BC-2 | `server/app/common/auth_rate_limit.py:76`, `admit` | A kiürítés (eviction) O(B) bejárással működik; 4096 kulcs mellett ez elfogadható, de ha egyszerre sok új, egyedi azonosító érkezik, CPU-csúcsot okoz a hitelesítési útvonalon → időbélyeg szerinti kiürítési sor vagy LRU. | M |
| 2 | BM-2 | `server/app/modules/stream/router.py:186` | A feliratcache folyamatonként külön él → több workernél többszörös memóriahasználat és alacsony találati arány → külső Redis-cache, csak horizontális skálázásnál. | L |
| 3 | BM-5 | `server/app/modules/stream/router.py:568` | A headernevek kézi nagybetűsítése Starlette-verzióváltáskor törékeny → a Starlette normalizálására kell bízni. | S |
| 4 | CL-07 | `client/src/shared/queries/system.ts:52` | A mutáció után `fetchQuery` fut → helyette `invalidateQueries` kell. | S |
| 5 | CL-08 | `client/src/routes/-features/dialogs/dialogs-store.ts:65` | A dialógusokat felügyelet nélküli `setTimeout` takarítja → bent maradhatnak időzítők → a store visszaállításakor törölni kell őket. | S |
| 6 | CL-09 | `client/src/shared/lib/source/source-client-instance.ts` | Nincs CSRF-header *(feltételezés: a cookie-alapú hitelesítés a `SameSite` miatt jelenleg nem igényel CSRF-tokent — ellenőrizendő)*. | M |
| 7 | CFG-01 | `Dockerfile` | `apt-get upgrade -y` → nem reprodukálható build → rögzített verziójú csomagok vagy stabil alapkép. | S |
| 8 | CFG-02 | `.github/workflows/reusable-server-test-build.yaml` | Beégetett `HOST_IP` → workflow input vagy környezeti változó. | S |
| 9 | BC-4 | `server/app/common/database.py:33` | A `tzlocal` lekérdezése osztályszinten fut; `TZ=UTC` környezeti változóval megkerülhető. *(Bizonyosság: alacsony.)* | S |

---

## 4. Tesztlefedettség és megfigyelhetőség

| # | Azonosító | Terület | Hiány → Javítás | Effort |
|---|---|---|---|---|
| 1 | TO-4 | Kliens | Nagyon kevés a frontendteszt (auth, token-újragenerálás, dashboard) → Vitest/Playwright. | L |
| 2 | TO-5 | `modules/playback_histories/background_tasks.py` | Nincs teszt a leállításkori lezárásra (drain) és a hibaágakra → integrációs teszt. | M |
| 3 | TO-6 | (globális) | Nincs terheléses tesztkörnyezet (Relay, Indexers, VPN, Singleflight) → locust/k6 baseline. | L |
| 4 | TO-7 | `modules/diagnostics/` | Csak utólagos diagnosztika van, `/metrics` végpont nincs (sorhossz, késleltetés, hibaarány) → prometheus-client. | L |
| 5 | TO-8 | `server/app/scheduler.py` | A scheduler magja nincs tesztelve (az időzítés pontossága, az átfedő futások tiltása). | M |
| 6 | TO-9 | `server/tests/conftest.py` | A globális singleton állapot (`diagnostics_service`, `log_buffer`) miatt a tesztek hatással lehetnek egymásra. | M |
| 7 | TO-10 | `modules/vpn/proxy_supervisor.py` | A proxy életciklusa (a folyamat leállása, portütközés) nincs tesztelve. *(Bizonyosság: alacsony.)* | M |

---

## 5. Ellenőrzött, korrigált vagy visszavont találatok

- **BM-1 — visszavonva (fals pozitív).** `server/app/modules/vpn/service.py:137-142`: az azonosítót valóban `token_hex(4)` állítja elő, de a `while config_id in ids:` ciklus kivédi az ütközést, ráadásul a `MAX_VPN_CONFIGS` korlát 400-as hibával utasítja el a túllépést, így a konfigurációk nem írhatják felül egymást.
- **BC-1 — mérést igényel, nem quick win.** A `server/app/common/database.py:111-114` kommentje szerint a `BoundedSemaphore(1)` szándékos tervezési döntés (hivatkozás: `cr17d-pool-diagnostic-v1`): korlát nélkül a megosztott singleflight-olvasások telítenék a QueuePoolt, és a pool folyamatosan overflow-kapcsolatokat nyitna és zárna (memóriaterhelés); maguk az olvasások ezredmásodperc nagyságrendűek. A kapacitás **csak mérés után** emelhető (a párhuzamos keresés késleltetése és a pool megfigyelése alapján); ha a jelenlegi 1 nem szűk keresztmetszet, marad.
- **BM-3 — valós, de tesztek rögzítik:** lásd AW-7.

## 6. Pozitív megerősítések

- `session_epoch` alapú, azonnali munkamenet-visszavonás (`modules/auth/dependencies.py`).
- Atomi `session_secret`-generálás `0600` jogosultsággal (`config.py`).
- A `SensitiveNetworkLogFilter` szűri az URL-eket a httpx naplóiban (`common/log_safety.py`).
- `Cache-Control: no-store` az érzékeny API-útvonalakon (`common/sensitive_responses.py`).
- Többszintű, forrás- és fiókalapú korlátozás a hitelesítési kísérletekre (rate limiting).
- Az első adminfiók létrehozása SQLite-on is védett a versenyhelyzetektől.
- Útvonalszintű code splitting a kliensben (Vite/TanStack Router).

## 7. Explicit feltételezések

- HH-3: nem ellenőriztük, hogy a `UsersRepository.create` upsertként viselkedik-e.
- CL-09: a backend cookie-jának hatókörétől függ, hogy kell-e CSRF-védelem.
- TO-10, BC-4: alacsony bizonyosságú, csak jelzésértékű találatok.
- Függőségek sebezhetőségei: CVE-lista nem készült (függőségaudit nem futott); a `package-lock.json` megvan.

---

## 8. Prioritási terv

**Azonnali (quick winek):** AW-1 … AW-7.

**Rövid táv (1–2 hét):** HH-1 (401-interceptor + refresh queue), HH-2 (NaN-validáció), HH-5 (AbortSignal), HH-3 (az upsert-viselkedés tisztázása), HH-4 (kérésazonosító), CL-07/CL-08/CL-09, CFG-01/CFG-02, BC-2 (ha nő a kulcsok száma).

**Mérés utáni döntés:** BC-1 — csak azután, hogy valós terhelés alatt megmértük a megosztott olvasások várakozását és a pool overflow-arányát.

**Hosszú táv:** BM-2 (külső feliratcache, csak horizontális skálázásnál), TO-4 … TO-10.

**Összkép:** az architektúra kiforrott (erős hitelesítés, naplóbiztonság, singleflight, életciklus-kezelés); a leggyorsabban a boot-sync fail-closed működése, a `.gitignore` kiegészítése és a kliens 401-kezelése térül meg. A legnagyobb strukturális hiány a tesztlefedettség (KeyedLock, scheduler, kliens) és a megfigyelhetőség (kérésazonosító, metrikák).