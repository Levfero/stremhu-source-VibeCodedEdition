---
doc_id: "fejlesztoi-dokumentacio"
title: "Fejlesztői belépési pont"
kind: "developer-guide"
status: "source-paths-reviewed"
audience: ["developer", "ai-agent"]
tags: ["development", "windows", "python", "node", "testing"]
source_commit: "d9554c4324b432dd023307c9bf29e0aab4da3747"
baseline: null
verification: "source-paths-and-package-scripts; no-runtime-tests"
structure_reviewed: "2026-11-03"
related_docs: ["docs/README.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/config.py", "server/app/run.py", "server/pyproject.toml", "server/uv.lock", "scripts/check.py", "client/package.json", "Dockerfile"]
---

# Fejlesztői belépési pont

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](README.md) · [AI-index](AI-INDEX.md)

> **Státusz:** Forrásutak és csomagscriptek ellenőrizve; ebben a dokumentációs körben parancs, teszt és szolgáltatás nem futott.

**Kapcsolódó:** [README.md](README.md) · [AI-INDEX.md](AI-INDEX.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Előfeltételek és olvasási sorrend](#doc-elofeltetelek-es-olvasasi-sorrend)
- [Környezet és függőségek](#doc-kornyezet-es-fuggosegek)
- [Ellenőrzési sorrend](#doc-ellenorzesi-sorrend)
- [Docker, integráció és teljesítmény](#doc-docker-integracio-es-teljesitmeny)
- [Átadás](#doc-atadas)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-elofeltetelek-es-olvasasi-sorrend -->
<a id="doc-elofeltetelek-es-olvasasi-sorrend"></a>
## Előfeltételek és olvasási sorrend

1. [AGENTS.md](../AGENTS.md): engedélyezett hatókör, adatvédelem és feladattípushoz kötött ellenőrzések.
2. [AI-index](AI-INDEX.md): az érintett funkció és forrásmodul kiválasztása.
3. Csak a feladathoz tartozó feature-referencia, aktuális forrás és tesztek. Audit/terv esetén a vizsgált commitot hasonlítsd össze az aktuálissal.

Ez a leírás a helyi fejlesztői belépéshez készült. A [Linux/DNS/TLS üzemeltetési útmutató](STREMHU-UNIVERSAL-SETUP-GUIDE.md) más célra szolgál; annak szolgáltatásindító parancsai nem részei egy dokumentációs vagy auditfeladatnak.

<!-- doc-anchor:doc-kornyezet-es-fuggosegek -->
<a id="doc-kornyezet-es-fuggosegek"></a>
## Környezet és függőségek

| Komponens | Ellenőrzött forrás | Jelenlegi előírás |
|---|---|---|
| Kliens Node | [node-verzió](../.node-version), [package.json](../client/package.json), [Dockerfile](../Dockerfile) | Node 24 |
| Backend runtime | [Dockerfile](../Dockerfile), [pyproject.toml](../server/pyproject.toml) | Python 3.12 |
| Backend csomagok | [pyproject.toml](../server/pyproject.toml), [uv.lock](../server/uv.lock) | A közvetlen csomagok a `pyproject.toml`-ban, minden közvetett csomag pontos verziója a `uv.lock`-ban |
| Python ellenőrzések | [pyproject.toml](../server/pyproject.toml) | Ruff, basedpyright, pytest |
| Szerverindító | [run.py](../server/app/run.py) | Hypercorn |

A szerver környezetét az [uv](https://docs.astral.sh/uv/) kezeli: a `server` mappában kiadott `uv sync` létrehozza a `server/.venv` környezetet a zárolt verziókkal. A Docker-build ugyanebből a zárolásból készít saját `/opt/venv` környezetet, fejlesztői csomagok nélkül.

<!-- doc-anchor:doc-opcionalis-kornyezetkezelok -->
<a id="doc-opcionalis-kornyezetkezelok"></a>
### Opcionális környezetkezelők

- `fnm`: `fnm install`, majd `fnm use` a repó gyökerében, a `.node-version` alapján. Nem kötelező új eszköz telepítése, ha már van megfelelő Node.
- Python: az `uv` szükség esetén a megfelelő Python-verziót is letölti, külön környezetkezelő nem kell.
- Függőség hozzáadása a `server` mappából: `uv add csomag==verzió`. A kézzel módosított `pyproject.toml` után `uv lock` kell. Frissítés nem mellékes lintjavítás; külön indokolni és ellenőrizni kell.

<!-- doc-anchor:doc-ellenorzesi-sorrend -->
<a id="doc-ellenorzesi-sorrend"></a>
## Ellenőrzési sorrend

Minden kötelező ellenőrzés egyetlen parancs, ugyanezt futtatja a CI is. Az első hibánál megáll, és semmit nem módosít:

```bash
python scripts/check.py           # szerver és kliens
python scripts/check.py server    # Ruff, basedpyright, pytest
python scripts/check.py client    # ESLint, Prettier, Vitest, build
```

Fejlesztés közben elég a célzott teszt, a teljes ellenőrzés commit előtt kell. Dokumentáció módosításakor a hivatkozásokat és a `docs/index.json` érvényességét kell ellenőrizni.

A [Config](../server/app/config.py) importkori dotenv-betöltést is tartalmaz. Ne feltételezd, hogy egy appimport vagy teszt automatikusan titokmentes/offline. Az engedélyezett tesztprofilt és a hálózati fixture-öket a futtatás előtt ellenőrizni kell; a tervben javasolt jövőbeli config-loader még nem jelenlegi API.

<!-- doc-anchor:doc-docker-integracio-es-teljesitmeny -->
<a id="doc-docker-integracio-es-teljesitmeny"></a>
## Docker, integráció és teljesítmény

Alapértelmezett a helyi szintetikus tesztadat. A valós trackerre konfigurált bootstrap/benchmark nem indítható pusztán azért, mert egy dokumentumban példaként szerepel.

Teljesítményhez A/B/C mellett C előtte–utána kontroll kell, ugyanazzal a workload-dal és zajbecsléssel. Korábbi feature-dokumentum száma nem helyettesíti az aktuális baseline-t.

<!-- doc-anchor:doc-atadas -->
<a id="doc-atadas"></a>
## Átadás

Jelöld a vizsgált commitot, a megváltoztatott területet, a tényleges ellenőrzést és az el nem végzett lépéseket. Funkcionális változáshoz a [feature-katalógus](feature/README.md) megfelelő referenciáját frissítsd; új dokumentumhoz [sablon](templates/feature.md) áll rendelkezésre.
