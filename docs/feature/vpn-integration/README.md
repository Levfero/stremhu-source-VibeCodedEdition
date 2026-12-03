# VPN-integráció — dokumentumtérkép

Beépített Proton VPN a StremHU torrentforgalmához. **Csak a torrent le- és feltöltése megy VPN-en; a streamelés, a webes felület és az indexerek nem.**

| Dokumentum | Típus | Státusz |
|---|---|---|
| [`../vpn-integration.md`](../vpn-integration.md) | Branch-összefoglaló (diffmátrix, modulok, invariánsok, bizonyítékok) | **Aktuális** (2026-11-28, `17bd23e1`). |
| [`implementation-plan.md`](implementation-plan.md) | Implementációs terv, Rev. 5 (userspace, plug & play) | **Megvalósítva**, beolvasztva a fork `main`-be (#17, 2026-11-28). Az F1–F6 és a G1–G6 állapota, valamint a libtorrent 2.1.3 újramérése és élő ellenőrzése a 9. fejezetben; nyitott a G1 maradéka (normál, nem P2P szerver). A Rev. 4-hez képesti változások a 0. fejezetben. |
| [`gluetun-port-forwarding-plan.md`](gluetun-port-forwarding-plan.md) | Terv: opcionális Gluetun-mód porttovábbítással (aktív seedelés VPN mögött) | **Terv** (2026-11-28), nem implementáció; döntés a felhasználónál. |
| [`audit-2026-11-28.md`](audit-2026-11-28.md) | Kódaudit és kikapcsolt VPN-es regressziómérés | **Aktuális** (2026-11-28): VA01–VA05 javítva, VO1–VO5 megfigyelés, A/B/C/D Docker-mérés. |
| [`userspace-poc-report.md`](userspace-poc-report.md) | PoC-mérési jelentés | Lezárva (2026-11-08): 8 forgatókönyv, helyi Docker, élő Proton nélkül. |
| [`review-rev3-findings.md`](review-rev3-findings.md) | A Rev. 3 felülvizsgálata | Lezárva (2026-11-08). |
| [`phase0-evidence-report.md`](phase0-evidence-report.md) | Phase 0 mérési jelentés a Rev. 3-hoz | Történeti (2026-11-04). |
| [`archive/implementation-plan-rev3.md`](archive/implementation-plan-rev3.md) | Előző terv (netns + kernel WireGuard + worker) | **Archivált**, a Rev. 4 váltotta fel. |
| [`poc/userspace/`](poc/userspace/) | A userspace PoC szkriptjei és eredmény-JSON-jai | A Rev. 4 bizonyítéka, valamint a Rev. 5 G2, G3 és G4 mérései. |
| [`poc/`](poc/) (többi fájl) | Rev. 3 Phase 0 PoC-k | Történeti. |

**Döntések (felhasználó, 2026-11-08):**
1. A VPN-integráció legyen plug & play: a felhasználó csak elindítja a konténert, és a GUI-ban konfigurálja a VPN-t.
2. Az irány a teljes userspace megoldás (a PoC alapján).
