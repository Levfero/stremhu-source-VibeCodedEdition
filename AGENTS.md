# StremHU Source: útmutató fejlesztőknek és AI-ügynököknek

Saját szerveren futó torrent-streamelő. Trackereken keres, és a találatokat letöltés közben lejátszhatóvá teszi a Stremio, a Nuvio, a Kodi, a Sonarr és a Radarr számára. Egyetlen konténer, egyetlen folyamat.

Ha van `AGENTS.local.md` a repó gyökerében, azt is olvasd el: az adott gép saját szabályait tartalmazza, és nem kerül commitba.

## Parancsok

| Feladat | Parancs |
| :--- | :--- |
| Minden ellenőrzés | `python scripts/check.py` |
| Csak a szerver vagy a kliens | `python scripts/check.py server`, `python scripts/check.py client` |
| Egy szerverteszt | a `server` mappából: `uv run pytest tests/test_x.py -k nev` |
| Egy kliensteszt | a `client` mappából: `npx vitest run src/x.test.tsx` |
| Környezet előkészítése | `uv sync` a `server`, `npm ci` a `client` mappában |
| Docker-image | `docker build .` |

A CI ugyanezt az ellenőrzést futtatja. Commit előtt legyen zöld. Amit nem futtattál, arról ne állítsd, hogy sikeres.

## Hol mi van

| Terület | Hely |
| :--- | :--- |
| Indulás, beállítások, háttérfeladatok | `server/app/run.py`, `main.py`, `config.py`, `scheduler.py` |
| Trackerek (egy tracker = egy fájl) | `server/app/modules/indexer_definitions/integrations/` |
| Keresés, szűrés, rangsorolás | `server/app/modules/indexers/`, `torrent_streams/` |
| Válaszok a lejátszóknak | `server/app/modules/stremio/`, `kodi/`, `torznab/` |
| Videó és felirat kiszolgálása | `server/app/modules/stream/` |
| Torrentmotor (`libtorrent`) | `server/app/modules/relay/`, `torrents/` |
| VPN, hálózat, tanúsítvány | `server/app/modules/vpn/`, `network/` |
| Webes felület | `client/src/routes/`, `client/src/features/`, `client/src/shared/queries/` |
| Tesztek | `server/tests/`, a kliensben a forrás mellett (`*.test.tsx`) |

Generált fájl, kézzel ne módosítsd: `client/src/shared/lib/source/source-client.ts`, `client/src/routeTree.gen.ts`, `server/uv.lock`, `client/package-lock.json`.

## Szabályok a kódhoz

- Az event loopon ne legyen blokkoló adatbázis-, fájl- vagy hálózati művelet. Adatbázishoz az `owned_to_thread` való.
- SQLAlchemy `Session` ne legyen közös párhuzamos feladatok között.
- Minden gyorsítótárnak, várakozási sornak és háttérfeladatnak legyen korlátja, hibaútja és lezárása.
- Új függőség csak indokkal. Szerveren `uv add csomag==verzió`, kliensen `npm install --save-exact`.
- A hibát naplózd, de kulcsot, tokent, jelszót vagy teljes URL-t soha ne írj naplóba, hibaüzenetbe vagy commitba.
- A kommentek, a felületi szövegek és a dokumentáció magyarul készülnek, egyszerű, helyes mondatokkal. A komment azt írja le, amit a kód nem mond el: miért van így.

## Amit könnyű elrontani

- **`libtorrent`-riasztások:** a következő `pop_alerts()` felszabadítja az előző riasztásokat. Ami kell belőlük, azt azonnal alakítsd Python-adattá, különben a folyamat összeomlik.
- **Seedelés:** a `close_redundant_connections` nem kapcsolható ki általánosan, mert a kapcsolati keretet és a Hit'n'Run-kötelezettség teljesítését védi.
- **Lejátszási tokenek:** nem járnak le. A lejátszók „Folytatás” listája régi linkeket használ.
- **Felirat azonosítója:** a Nuvio alkalmazásainál megegyezik az URL-lel, más kliensnél rövid, mert az URL tartalmazza az API-kulcsot.
- **Felirat kölcsönzése:** nem indíthatja el egy másik torrent teljes letöltését.
- **Közös gyorsítótárból kapott lista:** módosítás előtt készíts másolatot.
- **Tracker bejelentkezése:** a bejelentkezés saját kérései nem indíthatnak újabb bejelentkezést.
- **Fordított proxy:** a süti `Secure` jelzője és az Origin-ellenőrzés nem lazítható. Az egyetlen kivételt a `session_origin.py` írja le.

## Tesztelés

- Hibajavításhoz olyan teszt tartozik, amely a javítás nélkül elbukik.
- A teszt a viselkedést rögzítse, ne a megvalósítást. Lehetőleg a nyilvános felületet vagy a HTTP-végpontot hívd.
- A tesztek nem érhetnek el valódi trackert vagy külső szolgáltatást. Használj szintetikus adatot és helyettesített HTTP-választ.
- Lejátszást, feliratot vagy torrentmotort érintő változás után valódi klienssel is ki kell próbálni. Ha ez nem történt meg, írd le.

## Dokumentáció

- Témakereső: [docs/AI-INDEX.md](docs/AI-INDEX.md). Csak azt olvasd el, ami a feladathoz kell.
- Működést érintő változásnál frissítsd a funkció leírását a `docs/feature/` mappában, és ha a felhasználó is észreveszi, a [README.md](README.md) megfelelő részét.
- Új dokumentumot vegyél fel a `docs/index.json`, a `docs/AI-INDEX.md` és a `docs/feature/README.md` fájlba is.
- Nyers mérési adat nem kerül a repóba, csak a következtetés.

## Git

- Feladatonként külön ág. Üzenet: `feat(terület): …`, `fix(terület): …`, `docs: …`, `chore: …`, magyarul.
- Csak a feladathoz tartozó fájlokat commitold. Mások folyamatban lévő módosításához ne nyúlj.
- Push, merge, kiadás és éles szerver elérése csak kifejezett engedéllyel.
- A PR leírása tartalmazza a célt, a változásokat, a ténylegesen lefutott ellenőrzéseket és a korlátokat.
