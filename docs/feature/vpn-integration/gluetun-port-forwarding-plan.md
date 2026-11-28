---
doc_id: "vpn-integration-gluetun-port-forwarding-plan"
title: "Opcionális Gluetun-mód porttovábbítással: terv"
kind: "implementation-plan"
status: "plan"
audience: ["developer", "ai-agent"]
tags: ["vpn", "gluetun", "port-forwarding", "nat-pmp", "seeding", "plan"]
source_commit: "2a329afe"
baseline: "main@2a329afe"
verification: "plan only, no implementation; Gluetun behaviour from the qdm12/gluetun-wiki pages on VPN port forwarding, the control server and ProtonVPN (read 2026-11-28); StremHU code read at 2a329afe"
structure_reviewed: "2026-11-28"
related_docs: ["docs/feature/vpn-integration.md", "docs/feature/vpn-integration/implementation-plan.md", "docs/vpn-beallitas.md"]
source_paths: ["server/app/modules/relay/network_policy.py", "server/app/modules/relay/service.py", "server/app/modules/vpn/"]
---

# Opcionális Gluetun-mód porttovábbítással: terv

> **Típus / státusz:** terv, nem implementáció (2026-11-28, a `main` `2a329afe` kódjára). A beépített VPN-t nem váltja ki: egy külön, haladó üzemmódot ír le, és csak a felhasználó döntése után kezdődhet el.

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél

**Aktív mód VPN mögött:** a torrentforgalom VPN-en menjen, és közben a peerek kívülről is csatlakozhassanak egy továbbított porton.

Haszon:
- **Seedelés:** a csak kifelé kapcsolódó beépített mód mellett lassan nő a ratio, az aktív módban gyorsabban.
- **Peerkör:** több peer érhető el, a passzív (porttovábbítás nélküli) peerek is.
- **Sávszélesség:** a Gluetun kernel-WireGuardot használ. A beépített wireproxy userspace tunnelje élesben kb. egy CPU-magnál, 75–95 Mbit/s körül telítődik; a kernel-WireGuardnál ez a korlát várhatóan nincs meg. Ez mérendő, nem állítás.

**Nem cél:**
- a beépített (plug & play) VPN lecserélése: az marad az alapértelmezett;
- más szolgáltatók támogatása az első körben, csak a Proton.

<!-- doc-anchor:doc-miert-nem-beepitett -->
<a id="doc-miert-nem-beepitett"></a>
## Miért nem a beépített módban

- A Proton porttovábbítása NAT-PMP-vel működik: a kliens UDP-n kér portot a tunnel túloldalán (`10.2.0.1`), és kb. 60 s-onként megújítja. A port véletlenszerű, és újrakapcsolódáskor változik.
- A wireproxy csak kifelé ad SOCKS5-öt. UDP-t nem visz, NAT-PMP-t nem beszél, és a `TCPServerTunnel` csak előre rögzített portot tud. Bejövő peerkapcsolathoz a tunnelen figyelő socket kellene.
- Ehhez kernel-WireGuard vagy hálózati névtér kellene, vagyis `NET_ADMIN` és `/dev/net/tun`. Ez szembemegy a plug & play követelménnyel: konténer és felületi beállítás, semmi más.

**Következmény:** porttovábbítás csak egy külön, haladó módban lehet, amelyhez a felhasználó tudatosan módosítja a compose-t.

<!-- doc-anchor:doc-architektura -->
<a id="doc-architektura"></a>
## Architektúra

```mermaid
flowchart LR
    subgraph gluetun["Gluetun-konténer (NET_ADMIN, /dev/net/tun)"]
        WG["Kernel WireGuard (Proton, NAT-PMP)"]
        FW["Gluetun tűzfal: kill switch"]
        CTRL["Vezérlő API :8000<br/>GET /v1/portforward"]
    end
    subgraph stremhu["StremHU (network_mode: service:gluetun)"]
        LT["libtorrent: listen = továbbított port"]
        POLL["Port-követő<br/>(API-kulccsal)"]
        WEB["Web és stream :7070"]
    end
    POLL -->|"30 s-onként"| CTRL
    POLL -->|"apply listen_interfaces"| LT
    LT --> FW --> WG
    WG -->|"bejövő peer a továbbított porton"| LT
    Player["Lejátszó"] -->|"Gluetun FIREWALL_INPUT_PORTS / LAN"| WEB
```

- **Hálózat:** a StremHU a Gluetun hálózati névterében fut (`network_mode: service:gluetun`). A kill switch a Gluetun tűzfala: ha a tunnel leesik, a forgalom áll, közvetlen út nincs.
- **Beépített VPN:** ebben a módban kikapcsolva marad, a felület ezt jelzi. A kettő együtt nem értelmes (dupla tunnel).
- **Új relay-szabály:** `ExternalVpnPolicy(port)` a `network_policy.py`-ban, a meglévő `DirectPolicy` és `VpnProxyPolicy` mellett:
  - `listen_interfaces` a Gluetun tunnel-interfészén, a továbbított porton;
  - UPnP és NAT-PMP kikapcsolva, mert a portot a Gluetun kezeli;
  - DHT és uTP a felhasználó beállítása szerint;
  - proxy nincs.
- **Port-követés:** a StremHU 30 s-onként lekérdezi a Gluetun `GET /v1/portforward` végpontját (API-kulccsal, a Gluetun 3.40+ alapból hitelesítést kér).
  - Változáskor a relay a meglévő `apply_network_policy` úton vált: szünet, új `listen_interfaces`, folytatás.
  - Alternatíva: a `VPN_PORT_FORWARDING_UP_COMMAND` egy StremHU-végpontot hív (API-kulccsal). Gyorsabb, de a beállítása a Gluetun oldalán bonyolultabb.
- **Bekapcsolás:** a mód akkor él, ha meg van adva a `EXTERNAL_VPN_CONTROL_URL` (alapból `http://127.0.0.1:8000`) és az `EXTERNAL_VPN_CONTROL_APIKEY`. Enélkül a működés változatlan.

<!-- doc-anchor:doc-felhasznaloi-oldal -->
<a id="doc-felhasznaloi-oldal"></a>
## Felhasználói oldal

- **Compose:** Gluetun-szolgáltatás (`VPN_SERVICE_PROVIDER=protonvpn`, `VPN_TYPE=wireguard`, `WIREGUARD_PRIVATE_KEY`, `VPN_PORT_FORWARDING=on`, vezérlő-API-kulcs). A StremHU `network_mode: service:gluetun`-nal, a 7070-es port a Gluetunon van publikálva.
- **Proton:** a WireGuard-konfig generálásakor a **NAT-PMP (Port Forwarding)** opciót be kell kapcsolni, és P2P szervert kell választani.
- **Felület:** a relay-beállításokban „Külső VPN (Gluetun): bejövő port N”, a VPN-oldalon pedig a beépített VPN letiltva, magyarázattal.
- **Útmutató:** új fejezet a `docs/vpn-beallitas.md`-ben, és egy compose-példa.

<!-- doc-anchor:doc-fazisok -->
<a id="doc-fazisok"></a>
## Fázisok és kapuk

| Fázis | Tartalom | Kapu (bizonyíték) |
|---|---|---|
| P0 | Mérés a döntéshez: Gluetun kernel-WireGuard és a beépített wireproxy áteresztése és CPU-ja ugyanazon a gépen és Proton-szerveren | Ha a Gluetun nem gyorsabb, a mód egyetlen haszna a porttovábbítás. Ezt a felhasználó mérlegeli. |
| P1 | `ExternalVpnPolicy`, port-követő, konfiguráció, egységtesztek (hamis Gluetun API) | Portváltásnál a `listen_interfaces` követi a portot. API-hibánál nincs közvetlen út: a port nélküli szabály figyelő nélkül fut. |
| P2 | PoC: Gluetun a helyi, internet nélküli tesztkörnyezetben, NAT-PMP-t utánzó teszt-kilépővel | Szivárgásmérés, mint a G2–G4: 0 közvetlen csomag. Bejövő peer a továbbított porton tölt. Újrakapcsolódáskor a port követése mérve. |
| P3 | Felület, útmutató, compose-példa | Böngészős bejárás. |
| P4 | Élő ellenőrzés a felhasználó szerverén, Protonnal | Továbbított port nyitva kívülről (portellenőrzés), ratio-növekedés seedeléskor, áteresztés 4K alatt. |

<!-- doc-anchor:doc-kockazatok -->
<a id="doc-kockazatok"></a>
## Kockázatok és nyitott kérdések

- **Plug & play:** ez a mód compose-módosítást, `NET_ADMIN`-t és `/dev/net/tun`-t kér. Ezért opcionális, és az alapértelmezett mód a beépített VPN marad.
- **A felhasználó jelenlegi telepítése** `network_mode: host`, és a Caddy, illetve a `cloudflared` a gazdagépen fut. A Gluetun-mód a StremHU-t a Gluetun névterébe tenné, így a 7070-es port elérése (Caddy, Cloudflare Tunnel) a Gluetun publikált portján és a `FIREWALL_INPUT_PORTS`-on át menne. Ezt a P3-ban egy compose-példán kell végigvinni.
- **A Gluetun API-ja változhat:** a 3.40 óta minden végpont hitelesítést kér. Ezért verziót kell rögzíteni, és a port-követőnek a hibát jeleznie kell.
- **Proton:** a porttovábbítás csak a P2P szervereken működik, a port újrakapcsolódáskor változik, és a privát trackerek ezt a változást látják.
- **Döntés a felhasználónak:**
  1. Megéri-e a compose-módosítás a jobb seedelésért?
  2. A P0 mérése után: elég-e a porttovábbítás haszna, ha az áteresztés nem javul?
