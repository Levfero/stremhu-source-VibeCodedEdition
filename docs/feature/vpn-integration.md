---
doc_id: "feature-vpn-integration"
title: "Beépített torrent-VPN — branch-összefoglaló"
kind: "feature-overview"
status: "implemented"
audience: ["developer", "ai-agent", "operator"]
tags: ["vpn", "proton", "wireguard", "wireproxy", "socks5", "kill-switch", "failover", "speed-test", "relay"]
source_commit: "17bd23e1"
baseline: "s4pp1/stremhu-source@8c99c7d (feature origin); main@7bf93aa (PR)"
verification: "source at source_commit; backend Ruff, basedpyright and full pytest (910 passed), client vitest (19), lint, format and build on 2026-11-28; gates G1 (live Proton P2P), G2-G4 and G6 (local air-gapped Docker PoC), G5 (user's server, read-only), F5 and F6 (local Docker with PoC test exits, API and Chrome); G2-G4 rerun on libtorrent 2.1.3 (2026-11-28, local air-gapped Docker PoC); live read-only check of main 88a9e9d5 (libtorrent 2.1.3) on the user's server during a 4K playback and a live speed test (2026-11-28); details in the implementation plan, chapter 9"
structure_reviewed: "2026-11-28"
related_docs: ["docs/feature/vpn-integration/README.md", "docs/feature/vpn-integration/implementation-plan.md", "docs/vpn-beallitas.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/modules/vpn/", "server/app/modules/relay/network_policy.py", "server/app/modules/relay/service.py", "server/app/modules/relay_settings/service.py", "server/app/modules/stream/service.py", "server/app/main.py", "server/app/config.py", "Dockerfile", "docker/fetch_wireproxy.py", "client/src/routes/_protected/dashboard/system/vpn/"]
---

# Beépített torrent-VPN — branch-összefoglaló

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** Kész, beolvasztva a fork `main` ágába (#17, 2026-11-28). Fork-saját funkció, az upstream PR-felbontásban nem szerepel. A részletes állapot a [terv 9. fejezetében](vpn-integration/implementation-plan.md#9-fázisok-kapuk-és-elfogadási-feltételek) van.

**Kapcsolódó:** [Dokumentumtérkép](vpn-integration/README.md) · [Implementációs terv](vpn-integration/implementation-plan.md) · [Felhasználói útmutató](../vpn-beallitas.md)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél](#doc-cel)
- [Kanonikus dokumentumok](#doc-kanonikus-dokumentumok)
- [Diffmátrix](#doc-diffmatrix)
- [Forgalmi utak](#doc-forgalmi-utak)
- [Érintett modulok](#doc-erintett-modulok)
- [Kritikus invariánsok](#doc-kritikus-invariansok)
- [Bizonyítékok](#doc-bizonyitekok)
- [Korlátok és nyitott pontok](#doc-korlatok-es-nyitott-pontok)
- [Visszaállás](#doc-visszaallas)

</details>

<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél

- **A torrentforgalom VPN-en, plug & play módon.** A felhasználó csak a konténert telepíti, és a webes felületen tölti fel a Proton (vagy más) WireGuard-konfigurációt. Nincs `cap_add`, `/dev/net/tun`, külön VPN-konténer vagy compose-módosítás.
- **Csak a torrentforgalom megy a VPN-en:** peerek, trackerek és trackernevek. A streamelés, a webes felület, az indexerek és a metaadatok a normál hálózaton maradnak.
- **Fail-closed:** bekapcsolt VPN mellett a torrentforgalom vagy a tunnelen megy, vagy áll; közvetlen kapcsolatra soha nem vált.
- **Bővítések:**
  - több mentett konfiguráció automatikus átállással (F5);
  - sebességteszt a tunnelen át (F6).

<!-- doc-anchor:doc-kanonikus-dokumentumok -->
<a id="doc-kanonikus-dokumentumok"></a>
## Kanonikus dokumentumok

| Kérdés | Forrás |
|---|---|
| Hogyan állítom be, mit jelent egy hibakód? | [Felhasználói útmutató](../vpn-beallitas.md) |
| Mi a terv, melyik kapu milyen bizonyítékkal zárult? | [Implementációs terv, Rev. 5](vpn-integration/implementation-plan.md) (9. fejezet: F1–F6, G1–G6) |
| Milyen dokumentumok vannak, mi történeti? | [Dokumentumtérkép](vpn-integration/README.md) |
| Lehet-e porttovábbítás (aktív seedelés) VPN mögött? | [Terv: opcionális Gluetun-mód](vpn-integration/gluetun-port-forwarding-plan.md) |
| Rontja-e a kikapcsolt VPN a teljesítményt? Milyen hibák voltak a kódban? | [Audit és regressziómérés (2026-11-28)](vpn-integration/audit-2026-11-28.md) |
| Miért userspace és nem netns + kernel-WireGuard? | [A Rev. 3 felülvizsgálata](vpn-integration/review-rev3-findings.md), [PoC-jelentés](vpn-integration/userspace-poc-report.md) |

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Diffmátrix

| Terület | `s4pp1/stremhu-source` (`@8c99c7d`) | Fork `main` (`7bf93aa`) | `feature/vpn-integration` |
|---|---|---|---|
| Torrent-VPN | — | — | Beépített WireGuard (wireproxy, userspace), csak a libtorrenthez, SOCKS5-ön át. |
| Libtorrent hálózati indulás | Azonnal nyitott hálózattal | Azonnal nyitott hálózattal | Zárt beállításcsomaggal indul (loopback-listener, DHT/LSD/UPnP/NAT-PMP ki). Torrent csak a hálózati szabály után kerülhet bele. Kikapcsolt VPN mellett a végállapot azonos a `main`-nel. |
| Relay-beállítások VPN módban | — | — | A port, az UPnP/NAT-PMP és az uTP zárolt (409, felületen „VPN által kezelt”). |
| Streamelés tunnelhiba alatt | — | — | Ha a kért rész nincs helyben, `503` + `Retry-After: 5`; a helyben lévő rész lejátszható. |
| Konfigurációk | — | — | Legfeljebb 10, AES-256-GCM-mel titkosítva (külön kulcs: `vpn.key` vagy `VPN_SECRET_KEY`). Sorrendezhetők, kézzel válthatók. |
| Átállás | — | — | `VPN_FAILOVER_AFTER` (60 s) válasz nélkül a következő konfigurációra vált, ugyanazon a proxyn; nincs visszaugrás. |
| Diagnosztika | — | — | Teszt (öt ellenőrzés), sebességteszt (Mbit/s, késleltetés, kilépő IP, összevetés a saját címmel). |
| Docker image | — | — | `wireproxy` v1.1.3, architektúránként rögzített SHA-256-tal (`docker/fetch_wireproxy.py`). |
| API (admin) | — | — | `GET/PUT /api/vpn`, `DELETE /api/vpn/configs/{id}`, `GET /api/vpn/status`, `POST /api/vpn/test`, `POST /api/vpn/speedtest`; a relay-beállítások válaszában `vpnManaged`. |
| Felület | — | — | *Irányítópult → Rendszer → VPN & Adatvédelem* oldal és állapotkártya; zárolt relay-mezők. |
| Adatbázis | — | — | Nincs migráció: egy `vpn` beállítássor. |

<!-- doc-anchor:doc-forgalmi-utak -->
<a id="doc-forgalmi-utak"></a>
## Forgalmi utak

```mermaid
flowchart LR
  subgraph C["StremHU-konténer (alapjogosultság)"]
    LT["libtorrent<br/>(kimenő kötés: 127.0.0.1)"] -->|"SOCKS5, hitelesítve"| WP["wireproxy<br/>(userspace WireGuard)"]
    API["FastAPI: stream, felület, indexerek"]
    MGR["VPN-kezelő<br/>/readyz, átállás"] -.-> WP
    MGR -.->|"hálózati szabály"| LT
  end
  WP -->|"WireGuard UDP"| PROTON["Proton P2P szerver"]
  PROTON --> SWARM["Peerek, trackerek"]
  API -->|"normál hálózat"| NET["Lejátszók, indexerek, metaadat"]
```

```mermaid
stateDiagram-v2
  [*] --> DISABLED
  DISABLED --> STARTING: bekapcsolás
  STARTING --> CONNECTED: /readyz 200
  CONNECTED --> RECONNECTING: nincs válasz / kilépett
  RECONNECTING --> CONNECTED: helyreállt
  RECONNECTING --> ERROR: 30 s (no-handshake) vagy indulási hiba
  ERROR --> CONNECTED: helyreállt
  RECONNECTING --> RECONNECTING: átállás a következő konfigurációra (60 s)
  ERROR --> RECONNECTING: átállás a következő konfigurációra (60 s)
  CONNECTED --> DISABLED: kikapcsolás (megerősítéssel)
  ERROR --> DISABLED: kikapcsolás (megerősítéssel)
```

<!-- doc-anchor:doc-erintett-modulok -->
<a id="doc-erintett-modulok"></a>
## Érintett modulok

| Hely | Szerep |
|---|---|
| `server/app/modules/vpn/manager.py` | Állapotgép, wireproxy-felügyelet, `/readyz`-alapú állapot, átállás, újrapróba. |
| `server/app/modules/vpn/proxy_supervisor.py` | A wireproxy indítása tmpfs-konfiggal (indulás után törlődik), redaktált kimenet, health-port. |
| `server/app/modules/vpn/wireguard_config.py` | `.conf`-feldolgozás és -validálás (tiltott kulcsok: `PostUp` stb.), futási konfiguráció (`CheckAlive`). |
| `server/app/modules/vpn/secret_store.py` | AES-256-GCM boríték, kulcsfájl és kulcsrotáció. |
| `server/app/modules/vpn/service.py`, `router.py`, `schemas.py`, `dependencies.py` | Admin-API: konfigurációk, kapcsoló, sorrend, kézi váltás, törlés, Teszt, sebességteszt. |
| `server/app/modules/vpn/speedtest.py` | Minimális SOCKS5- és TLS-kliens a sebességteszthez. |
| `server/app/modules/vpn/state.py` | A stream-útvonal VPN-állapot-kérdése (függőség nélkül). |
| `server/app/modules/relay/network_policy.py`, `relay/service.py` | Zárt indulócsomag, közvetlen és VPN-szabály, futás közbeni váltás (pause → apply → resume), 503, ha nincs szabály. |
| `server/app/modules/relay_settings/service.py` | A hálózati relay-mezők zárolása VPN módban. |
| `server/app/modules/stream/service.py` | 503, ha a tunnel nem él, és a kért rész nincs helyben. |
| `server/app/main.py` | A szabály a beállítás-szinkron után, a torrentek visszatöltése előtt; a leállítás a natív session után. |
| `server/app/modules/settings/…`, `boot/settings.py`, `config.py` | VPN-beállítássor (legacy migrációval), környezeti változók. |
| `Dockerfile`, `docker/fetch_wireproxy.py` | Rögzített hash-ű wireproxy-bináris (amd64, arm64). |
| `client/src/routes/_protected/dashboard/system/vpn/`, `-features/vpn-info.tsx` | VPN-oldal és állapotkártya. |
| `client/src/routes/_protected/relay/settings/-features/` | Zárolt port-, UPnP- és uTP-mezők. |
| `client/src/shared/queries/vpn.ts`, `shared/queries/relay.ts` | Lekérdezések a generált API-kliensen (`source-client.ts`) át; a kézzel írt `vpn-client.ts` 2026-11-28 óta nincs. |

<!-- doc-anchor:doc-kritikus-invariansok -->
<a id="doc-kritikus-invariansok"></a>
## Kritikus invariánsok

- **Nincs közvetlen torrentforgalom bekapcsolt VPN mellett.** Minden nem `DISABLED` állapotban a relay proxymódban van, a kimenő socketek a loopbackre kötnek, a DHT, LSD, UPnP, NAT-PMP és uTP ki van kapcsolva, és a valódi hálózaton nincs torrent-listener.
- **Átállás és kézi váltás alatt sincs közvetlen ablak:** a SOCKS-port és a hitelesítés nem változik, csak a wireproxy indul újra.
- **Indulás:** a libtorrent zárt csomaggal indul. Ha a VPN-beállítás nem olvasható, nincs szabály, és torrent sem indul (`settings-unavailable`).
- **Titkok:** a privát kulcs, a `PresharedKey` és a SOCKS-jelszó nem kerül API-válaszba, naplóba vagy hibaüzenetbe. A nyílt konfiguráció csak tmpfs-en él a wireproxy indulásáig. A sebességteszt a saját IP-címet nem adja vissza és nem naplózza.
- **Kikapcsolt VPN mellett** a libtorrent végső hálózati állapota azonos a `main`-nel (port IPv4-en és IPv6-on, a felhasználó UPnP- és uTP-beállítása).
- **Kikapcsolás** csak megerősítéssel (`confirmUnprotected`). Bekapcsolt VPN mellett az utolsó konfiguráció nem törölhető.
- **Eseményhurok:** a DB- és kulcsműveletek `owned_to_thread`-ben futnak, a hálózati diagnosztika aszinkron, időkorláttal. Egyszerre csak egy sebességteszt futhat.

<!-- doc-anchor:doc-bizonyitekok -->
<a id="doc-bizonyitekok"></a>
## Bizonyítékok

| Mit | Eredmény | Hol |
|---|---|---|
| Statikus és egységtesztek (`17bd23e1`) | Ruff és basedpyright hibátlan, pytest 910 passed / 64 snapshot; vitest 19, lint, format, build sikeres | Ez a dokumentum, a fő README |
| Szivárgásmentesség (G2–G4) | A termékcsomaggal letöltés, HTTP-, HTTPS- és UDP-tracker, magnet, web seed: 0 közvetlen csomag, 0 helyi DNS | [Terv: G2](vpn-integration/implementation-plan.md#g2-végrehajtási-állapot), [G4](vpn-integration/implementation-plan.md#g4-végrehajtási-állapot) |
| Futás közbeni váltás (G3) | VPN-re váltás után 2 s-on belül 0 közvetlen csomag | [Terv: G3](vpn-integration/implementation-plan.md#g3-végrehajtási-állapot) |
| Kapcsolatjelzés (G6) | `/readyz`-alapú állapot; tunnelhibánál a `/readyz` 4 s alatt 503, 30 s után `no-handshake` | [Terv: G6](vpn-integration/implementation-plan.md#g6-végrehajtási-állapot) |
| Élő Proton (G1) | Valódi handshake, DNS a tunnelen, kb. 66 Mbit/s egy magyar P2P szerveren | [Terv: G1](vpn-integration/implementation-plan.md#g1-végrehajtási-állapot) |
| Célgép (G5) | Ubuntu, i7-4720HQ, host hálózati mód; 4K lejátszás alatt 73–80 Mbit/s a tunnelen, a wireproxy kb. 1 CPU-mag és kb. 114 MiB | [Terv: G5](vpn-integration/implementation-plan.md#g5-végrehajtási-állapot) |
| Felület (F4) | Az útmutató lépései Chrome-ban végigkattintva | [Terv: F4](vpn-integration/implementation-plan.md#f4-végrehajtási-állapot) |
| Átállás (F5) | Migráció, átállás 34 s alatt (30 s-os küszöbbel), nincs visszaugrás, újraindítás, kézi váltás, visszalépés a korábbi buildre | [Terv: F5](vpn-integration/implementation-plan.md#f5-végrehajtási-állapot) |
| Sebességteszt (F6) | 3 × 25 MB egy teszt-tunnelen át, helyes kilépőcím; nem kapcsolódott VPN mellett 409; élőben Protonnal 71 Mbit/s (2026-11-28) | [Terv: F6](vpn-integration/implementation-plan.md#f6-végrehajtási-állapot) |
| Audit, kikapcsolt VPN (2026-11-28) | A VPN előtti `main`-hez képest indulás, üresjárat, HTTP-késleltetés és leállás a zajon belül, azonos figyelő portok; a stream-kérésenkénti ellenőrzés kb. 55 ns. VA01–VA05 javítva | [Audit](vpn-integration/audit-2026-11-28.md) |
| libtorrent 2.1.3 (2026-11-28) | A G2–G4 újrafuttatva: a termékcsomaggal 0 közvetlen csomag, 0 helyi DNS; VPN-re váltás után 2 s-on belül 0. Élőben, 4K lejátszás alatt: 104–363 kapcsolat mind a proxyn át, 0 közvetlen, 75–95 Mbit/s; a wireproxy kb. 1 mag és kb. 450 MiB | [Terv: libtorrent 2.1.3](vpn-integration/implementation-plan.md#libtorrent-213-végrehajtási-állapota) |

A #17 PR-ellenőrzése (szerver és kliens) sikeres volt.

<!-- doc-anchor:doc-korlatok-es-nyitott-pontok -->
<a id="doc-korlatok-es-nyitott-pontok"></a>
## Korlátok és nyitott pontok

- **Alkalmazásszintű védelem:** a maradék kockázat egy olyan libtorrent-kódút, amely nem tartja be a proxyt. libtorrent-frissítéskor a PoC szivárgási tesztkészletét újra kell futtatni (a 2.1.3-ra frissítéskor megtörtént, 2026-11-28).
- **A libtorrent SOCKS5-UDP socketje** `0.0.0.0`-ra köt (elfogadott kockázat; a mérésekben nem ment rajta ki semmi).
- **A wireproxy memóriája a terhelési csúcsokat követi:** a Go a csúcs után nem adja vissza. Élőben kb. 114–450 MiB; a PoC-ban egy tétlen kapcsolat kb. 40 KiB, de 1500 egyszerre függő kapcsolódási kísérlet után 144 MiB maradt. Kis memóriájú gépen a `GOMEMLIMIT` lefogja, több CPU-ért ([audit, VO3](vpn-integration/audit-2026-11-28.md#doc-megfigyelesek)).
- **VPN módban:** nincs bejövő kapcsolat és porttovábbítás, a DHT és az uTP ki van kapcsolva.
- **Átállás:** a trackerek új IP-címet látnak. A Proton-konfigurációk kb. egy évig érvényesek, az együtt generáltak együtt járnak le.
- **Nem mért:**
  - átállás valódi Proton-szerverekkel (a sebességteszt élőben lefutott, 2026-11-28);
  - normál (nem P2P) Proton-szerver;
  - ARM-gép;
  - hosszú távú stabilitás.
- **Sebességteszt-összevetés:** a saját címet a kilépővel azonos IP-verzión kérdezi le. Ha a gépnek azon a verzión nincs közvetlen útvonala, „eltér”; más hibánál vagy 5 s után „nem összevethető”.

<!-- doc-anchor:doc-visszaallas -->
<a id="doc-visszaallas"></a>
## Visszaállás

- **Adatbázis:** nincs migráció; a `vpn` beállítássor marad, a VPN nélküli buildek nem használják. A main image-re való visszaváltást ezzel a sorral nem próbáltuk ki.
- **Korábbi VPN-build:** a mentett aktív konfiguráció a régi mezőkben is megvan, így egy korábbi, egykonfigos VPN-build is kapcsolódik vele. A többi konfiguráció elvész (helyben kipróbálva).
- **VPN nélküli build** (main, upstream): a torrentforgalom a saját IP-címről megy.
