---
doc_id: "feature-audit-confirmed-bugs"
title: "Igazolt audithibák javítása — indexerek teljes letöltése, H&R-lista, kijelentkezés, évtartományok, felhasználókezelés"
kind: "feature-reference"
status: "implemented"
audience: ["developer", "ai-agent"]
tags: ["audit", "indexers", "full-download", "bithumen", "H&R", "logout", "SeriesParser", "users", "roles", "M6", "M8", "M13", "M30", "H6"]
source_commit: "8557b249"
baseline: "origin/main@8557b249"
verification: "fix/audit-remaining (baseline 823d5f25), konténerben: Ruff `All checks passed!`, basedpyright `0 errors, 0 warnings, 0 notes`, teljes pytest 1184 passed; kliens: vitest 15 tesztfájl / 48 teszt, lint, format és build sikeres; 2026-12-18"
structure_reviewed: "2026-12-18"
related_docs: ["docs/feature/audit-hh3-bm5-cl09-to8.md", "docs/feature/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/modules/indexer_definitions/base_indexer_definition.py", "server/app/modules/stream/router.py", "server/tests/test_indexer_login_loop.py", "server/tests/test_remaining_audit_fixes.py", "server/app/modules/indexers/service.py", "server/app/modules/torrents/service.py", "server/app/modules/indexer_definitions/integrations/bithumen.py", "server/app/modules/torrent_streams/utils/series_parser.py", "server/app/modules/users/service.py", "server/app/modules/stremio/utils.py", "client/src/routes/logout.tsx", "server/tests/test_confirmed_audit_fixes.py", "client/src/routes/logout.test.tsx"]
---

# Igazolt audithibák javítása

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Az első kör beolvasztva a `main`-be (`823d5f25`, #64, 2026-12-18); a második kör a `fix/audit-remaining` ágon készült (baseline `823d5f25`, 2026-12-18).

**Kapcsolódó:** [Audit-javítások (HH-3, BM-5, CL-09, TO-8)](audit-hh3-bm5-cl09-to8.md) · [Feature-katalógus](README.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél és hatókör](#doc-cel)
- [Javított hibák](#doc-javitasok)
- [Második kör](#doc-masodik-kor)
- [Ellenőrzött, de nem javított tételek](#doc-nem-javitott)
- [Kritikus invariánsok](#doc-invariansok)
- [Tesztek és ellenőrzés](#doc-tesztek)
- [Korlátok](#doc-korlatok)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél és hatókör

A 2026-12-18-i teljes forrásátvizsgálás sok gyanút sorolt fel. Ez a munka csak azokat javítja, amelyeket a forráskód vagy futtatott próba igazolt. Az azonosítók (H, M) annak a listának a tételszámai.

<!-- doc-anchor:doc-javitasok -->
<a id="doc-javitasok"></a>
## Javított hibák

| Tétel | Hiba | Mostani működés |
| :--- | :--- | :--- |
| M6 | Az indexer „teljes letöltés” kapcsolójának kikapcsolása nem jutott el a meglévő torrentekhez. | A meglévő torrentek mindkét irányban átállnak, de csak akkor, ha az érték ténylegesen változik. |
| M13 | Ha egyetlen torrent hiányzott a letöltőmotorból, 404-es hiba miatt a teljes átállítás visszagördült. | A hiányzó torrent új értéke is mentésre kerül, a többi torrent átáll. |
| M8 | BitHUmen-fiók cseréje után újraindításig az előző fiók azonosítójával kérte le a H&R-listát. | Minden bejelentkezés törli a megjegyzett azonosítót. |
| M30 | Az évtartományt (pl. `1999-2000`) a névelemző epizódtartománynak vette. | Az 1900 és 2099 közötti évpárokat az epizódkeresés figyelmen kívül hagyja. |
| H6 | Sikertelen kijelentkezéskor a felület a „Kijelentkezés...” feliratnál ragadt. | Hibaüzenet jelenik meg, és a felhasználó a kezdőoldalra kerül. |
| M1 | Felhasználó létrehozásakor az API négy beállítást figyelmen kívül hagyott: `smart_filter_grouping_preference_id`, `smart_filter_limit`, `enable_fallback_subtitles`, `max_concurrent_streams`. | Mind a négy mentésre kerül; a kategória ugyanazon az ellenőrzésen megy át, mint módosításkor. |
| M4 | Az utolsó adminisztrátor az API-n keresztül elveszíthette a jogosultságát. | A kérés 400-as választ kap. |
| M2 | Ismeretlen vagy üres jogosultság, illetve más kötelező mező kiürítése 500-as hibát adott. | A kérés 400-as választ kap. |
| H2 | A saját, változatlan felhasználónév visszaküldése „már foglalt” hibát adott. | A kérés sikeres; más felhasználó neve továbbra sem vehető fel. |
| H3 | A katalógus nem szám `skip` paramétere 500-as hibát adott. | A kérés 400-as választ kap. |

<!-- doc-anchor:doc-masodik-kor -->
<a id="doc-masodik-kor"></a>
## Második kör

| Tétel | Hiba | Mostani működés |
| :--- | :--- | :--- |
| M7 | Ha egy tracker a bejelentkezés közben is a login oldalt adta vissza, az újrabelépés önmagára várt. Emiatt a BitHUmen, a FileList és a Majomparádé a szerver újraindításáig beragadhatott. A FileList minden belépésnél lekéri a login oldalt, ezért ott ez helyes jelszóval is előfordulhatott. | A bejelentkezés saját kérései nem indítanak újabb bejelentkezést: az elutasított belépés azonnal hibát ad, a következő kérés pedig újrapróbálja. |
| M7 | Ha az újrabelépés után is a login oldal érkezett, a kereső „0 találatként” értelmezte. A HunTorrent átirányított, lejárt munkamenetét fel sem ismerte. | Mindkét eset hibát ad, a HunTorrent újra bejelentkezik. |
| — | Két pontosan egyszerre indított lejátszás átléphette az egyidejű lejátszások korlátját. | A korlátot a szerver közvetlenül az indulás előtt is ellenőrzi. |
| M24 | A TVMaze-keresés az `&` vagy `#` jelnél levágta a címet, és rossz sorozatot találhatott. | A cím kódolva kerül az URL-be. |
| M27 | Nem létező vagy nem médiatulajdonság kizárása 500-as hibát adott. | A kérés 400-as választ kap. |
| M42 | A felhasználó sikertelen törléséről nem jelent meg hibaüzenet. | Hibaüzenet jelenik meg, és a megerősítő ablak nyitva marad. |
| alacsony | A preferenciák sikertelen átrendezése után a felület a nem mentett sorrendet mutatta. | Visszaáll a mentett sorrend, hibaüzenettel. |
| alacsony | A TLS privát kulcsát a gép más felhasználói is olvashatták. | A fájl jogosultsága `0600`. |
| alacsony | A torrentinfó-gyorsítótár olvasása ritka szálütközésnél hibát adhatott; az időszakos mentés hibája nem került naplóba. | Egyetlen olvasás; a hiba típusa naplózott. |

<!-- doc-anchor:doc-nem-javitott -->
<a id="doc-nem-javitott"></a>
## Ellenőrzött, de nem javított tételek

Ezeket a forráskód alapján nem kell újra hibaként felvenni:

- **Téves:** H4 (a LOCAL mód minden induláskor új tanúsítványt kér), H5 (a valódi útvonalakon nem jön elő), M15 (a validátor adatbázisból töltéskor nem fut le), M19 (a beállítás megjegyzése szándékos), M32 (a szerver a 422-es hibát eleve szövegként küldi), M34, M35, M36, M41 (a gombok küldés közben le vannak tiltva), M43.
- **Szándékos működés:** M12 (a letöltési keret új letöltést nem enged, a futókat nem szakítja meg), M16, M22 (a token-lejárat elrontaná a „Folytatás” linkeket), M23, M28, M37.
- **Nem elérhető vagy elhanyagolható:** M3, M5, M14 (a metódust semmi nem hívja), M17, M18, M20, M21, M25, M26, M29, M31, M33, M38, M39, M40.
- **Élő oldal nélkül nem eldönthető:** M9, M10, M11.

Az alacsony súlyú pontok közül csak azok lettek megnézve, amelyeknek látható hatásuk lehet.

<!-- doc-anchor:doc-invariansok -->
<a id="doc-invariansok"></a>
## Kritikus invariánsok

- A szerkesztőablak minden mentéskor elküldi a „teljes letöltés” értékét. Változatlan értéknél a torrentenként beállított egyedi értékek nem íródhatnak felül.
- Az egyetlen torrentet módosító végpont továbbra is 404-es választ ad, ha a torrent nem fut a letöltőmotorban.
- A valódi epizódtartományok (pl. `890-895`, `1089-1091`) felismerése változatlan.
- A nem kötelező mezők (pl. `torrent_seed`, `max_concurrent_streams`) továbbra is kiüríthetők.

<!-- doc-anchor:doc-tesztek -->
<a id="doc-tesztek"></a>
## Tesztek és ellenőrzés

- `server/tests/test_confirmed_audit_fixes.py`: 22 eset. A javítások nélkül az érintett esetek elbuknak; az M6 és az M13 tesztje külön-külön visszavont javítással is.
- `server/tests/test_indexer_login_loop.py` és `server/tests/test_remaining_audit_fixes.py` (második kör): 15 eset, ebből 10 a javítások nélkül elbukik. A bejelentkezési próba mind a hét trackeren lefut.
- `client/src/features/confirm/confirm-dialog.test.tsx`, `client/src/features/preferences/preferences-section.test.tsx`: sikertelen törlés és átrendezés.
- `client/src/routes/logout.test.tsx`: a valódi útvonalfán futtatja a sikeres és a sikertelen kijelentkezést; az utóbbi a régi kódon elbukik.
- Teljes futás konténerben, 2026-12-18 (második kör): Ruff `All checks passed!`, basedpyright `0 errors, 0 warnings, 0 notes`, pytest 1184 passed; kliens: vitest 15 tesztfájl / 48 teszt, lint, format és build sikeres.

<!-- doc-anchor:doc-korlatok -->
<a id="doc-korlatok"></a>
## Korlátok

- Az M6 hibája miatt korábban bekapcsolva maradt torrentek nem állnak át maguktól. Ehhez az adott indexernél egyszer be, majd ki kell kapcsolni a teljes letöltést. Ez az egyedi torrentbeállításokat is felülírja.
- A bejelentkezési hibákat helyettesített HTTP-válaszok igazolják; az élő trackerek viselkedése eltérhet.
- A BitHUmen-javítást helyettesített HTTP-válaszok igazolják, élő oldallal nem lett kipróbálva.
- Az 1900 és 2099 közötti valódi epizódtartomány (pl. `1901-1905`) kötőjeles alakban évtartománynak számít.
