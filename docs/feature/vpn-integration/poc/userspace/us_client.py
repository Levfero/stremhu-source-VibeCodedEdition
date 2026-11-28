#!/usr/bin/env python3
"""Userspace-VPN PoC — the app side, run in a container with DEFAULT Docker privileges
(no cap_add, no devices, no sysctl): this is the plug & play constraint under test.

wireproxy (userspace WireGuard + netstack, SOCKS5 on 127.0.0.1:25344) carries the image's libtorrent (2.1.1 until 2026-11-27, 2.1.3 from 2026-11-28).
Scenarios (POC_SCENARIO):
  direct           positive control: no VPN, libtorrent talks to the swarm directly
  vpn_tcp          proxy only, TCP peers + HTTP tracker; DHT/LSD/UPnP/NAT-PMP/uTP off
  vpn_udp_probe    proxy, but DHT/LSD/UPnP/NAT-PMP/uTP + UDP tracker ON: which mechanisms bypass it?
  killswitch       vpn_tcp; the orchestrator breaks the tunnel or kills wireproxy mid-download
  inbound          vpn_tcp without trackers; the seeder connects in via the forwarded port
                   (wireproxy [TCPServerTunnel] 10.2.0.2:6881 -> 127.0.0.1:6881)
  inbound_direct   vpn_tcp without trackers; the seeder dials the app's REAL address 172.30.20.10:6881
                   (must not deliver any data: no bypass of the tunnel for incoming peers)
  vpn_product*     G2: the product vpn_settings() pack (authenticated SOCKS5, loopback binding)
  switch_to_*      G3: runtime switch (pause -> apply -> resume) during an active download
  vpn_magnet       G4: product pack, magnet link only; metadata comes from the peer (ut_metadata)
  vpn_webseed      G4: product pack, no trackers; the only source is the HTTP web seed seed.poc.test
  vpn_https_tracker   G4: product pack, only the HTTPS tracker (SNI tracker.poc.test, test CA trusted)
  vpn_https_untrusted G4: the same without the test CA: certificate validation must refuse it
The container captures everything it sends except the expected loopback proxy hop and the WireGuard
UDP to the endpoint, and records per-interface byte counters, so any bypass shows up as a leak.
Results: /share/<scenario>_result.json, timeline: /share/<scenario>_progress.json.
"""

import asyncio
import collections
import hashlib
import json
import os
import resource
import signal
import socket
import statistics
import subprocess
import time
import urllib.parse
from pathlib import Path

import libtorrent as lt

SHARE = Path("/share")
SCENARIO = os.environ["POC_SCENARIO"]
TAG = os.environ.get("POC_TAG", SCENARIO)
TIMEOUT = float(os.environ.get("POC_TIMEOUT", "300"))
WAN_IP, SWARM_IP, WG_ENDPOINT = "172.30.10.10", "172.30.20.10", "172.30.10.2"
SOCKS_PORT = 25344
CLK = os.sysconf("SC_CLK_TCK")
UTP = getattr(lt.peer_info, "utp_socket", 1 << 17)  # peer_flags_t bit 17 in 2.x; not exported by the 2.1.1 binding
VPN = SCENARIO != "direct"
# G2 (terv Rev. 5): a termék vpn_settings() csomagja (network_policy.py), hitelesített SOCKS5-tel;
# a vpn_product_bind ezen felül outgoing_interfaces=127.0.0.1-et is kap (L3).
PRODUCT = SCENARIO.startswith("vpn_product")
SOCKS_USER, SOCKS_PASS = "poc-user", "poc-pass"
# G3 (terv Rev. 5, L4): futás közbeni váltás aktív letöltés közben, ahogy a termék
# apply_network_policy() csinálja: pause -> apply_settings(csomag) -> resume.
SWITCH = SCENARIO in ("switch_to_vpn", "switch_to_direct")
SWITCH_AT_PROGRESS = 0.25
SWITCH_GRACE_S = 2.0  # a pause által bontott régi kapcsolatok FIN/RST-csomagjai
# G4 (terv Rev. 5): a termékcsomaggal a magnet-metaadat (ut_metadata), a web seed és a
# HTTPS-tracker (SNI-vel, tanúsítvány-ellenőrzéssel) útja.
G4 = SCENARIO in ("vpn_magnet", "vpn_webseed", "vpn_https_tracker", "vpn_https_untrusted")
# VPN-audit VO3: a wireproxy memória- és CPU-költsége kapcsolatonként és kapcsolódási kísérletenként.
LOAD = SCENARIO == "socks_load"
HOLD_TARGET = ("172.30.20.2", 7001)  # tartó szerver a teszt-kilépőn (us_wg_server.serve_hold)
REFUSED_TARGET = ("172.30.20.2", 9)  # zárt port: azonnali RST
BLACKHOLE_TARGET = ("172.30.20.250", 6881)  # a kilépő eldobja: nem válaszoló peer
MAGNET_TRACKER = "http://tracker.poc.test:6969/announce"
WEBSEED_URL = "http://seed.poc.test:8080/poc-video.mkv"
HTTPS_TRACKER = "https://tracker.poc.test:6970/announce"


def product_vpn_pack() -> dict:
    """A network_policy.vpn_settings() értékei (G2 óta outgoing_interfaces-szel)."""
    return {
        "listen_interfaces": "127.0.0.1:0", "enable_upnp": False, "enable_natpmp": False,
        "enable_lsd": False, "enable_dht": False, "dht_bootstrap_nodes": "",
        "proxy_type": lt.proxy_type_t.socks5_pw, "proxy_hostname": "127.0.0.1", "proxy_port": SOCKS_PORT,
        "proxy_username": SOCKS_USER, "proxy_password": SOCKS_PASS,
        "proxy_hostnames": True, "proxy_peer_connections": True, "proxy_tracker_connections": True,
        "outgoing_interfaces": "127.0.0.1",
        "enable_outgoing_utp": False, "enable_incoming_utp": False, "anonymous_mode": False,
    }


def product_direct_pack() -> dict:
    """A network_policy.direct_settings() értékei (port 6881, UPnP/NAT-PMP ki, uTP be)."""
    return {
        "proxy_type": lt.proxy_type_t.none, "proxy_hostname": "", "proxy_port": 0,
        "proxy_username": "", "proxy_password": "", "outgoing_interfaces": "",
        "listen_interfaces": "0.0.0.0:6881", "enable_upnp": False, "enable_natpmp": False,
        "enable_outgoing_utp": True, "enable_incoming_utp": True,
    }


def iface_bytes() -> dict[str, dict[str, int]]:
    out = json.loads(subprocess.check_output(["ip", "-j", "-s", "addr"], text=True))
    result = {}
    for link in out:
        ips = [a.get("local") for a in link.get("addr_info", [])]
        name = "wan" if WAN_IP in ips else "swarm" if SWARM_IP in ips else link["ifname"]
        stats = link.get("stats64", {})
        result[name] = {"rx": stats.get("rx", {}).get("bytes", 0), "tx": stats.get("tx", {}).get("bytes", 0)}
    return result


def proc_cpu(pid: int) -> tuple[float, int]:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    cpu = (int(fields[11]) + int(fields[12])) / CLK
    hwm = next((int(line.split()[1]) for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                if line.startswith("VmHWM:")), 0)
    return cpu, hwm


class Proxy:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.cpu_done = 0.0
        self.hwm_kib = 0

    def write_config(self) -> None:
        conf = (
            "[Interface]\n"
            "Address = 10.2.0.2/32\n"
            f"PrivateKey = {(SHARE / 'wg/client.key').read_text().strip()}\n"
            "DNS = 10.2.0.1\n"
            "MTU = 1420\n\n"
            "[Peer]\n"
            f"PublicKey = {(SHARE / 'wg/server.pub').read_text().strip()}\n"
            f"Endpoint = {WG_ENDPOINT}:51820\n"
            "AllowedIPs = 0.0.0.0/0\n"
            "PersistentKeepalive = 25\n\n"
            "[Socks5]\n"
            f"BindAddress = 127.0.0.1:{SOCKS_PORT}\n"
        )
        if PRODUCT or SWITCH or G4 or LOAD:
            conf += f"Username = {SOCKS_USER}\nPassword = {SOCKS_PASS}\n"
        if SCENARIO == "inbound":
            conf += "\n[TCPServerTunnel]\nListenPort = 6881\nTarget = 127.0.0.1:6881\n"
        path = Path("/tmp/wp.conf")
        path.touch(mode=0o600)
        path.write_text(conf)

    def start(self) -> None:
        binary = Path("/tmp/wireproxy")
        if not binary.exists():  # the bind-mounted copy may lack the exec bit on a Windows host
            binary.write_bytes(Path("/opt/wireproxy/wireproxy").read_bytes())
            binary.chmod(0o755)
        log = open("/tmp/wireproxy.log", "ab")
        self.proc = subprocess.Popen([str(binary), "-c", "/tmp/wp.conf"], stdout=log, stderr=log)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", SOCKS_PORT), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.1)
        raise SystemExit("wireproxy SOCKS5 not listening")

    def sample(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                cpu, hwm = proc_cpu(self.proc.pid)
                self.hwm_kib = max(self.hwm_kib, hwm)
                self._last_cpu = cpu
            except OSError:
                pass

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.sample()
            self.cpu_done += getattr(self, "_last_cpu", 0.0)
            self.proc.kill()
            self.proc.wait()
            self._last_cpu = 0.0

    def cpu_seconds(self) -> float:
        self.sample()
        return self.cpu_done + getattr(self, "_last_cpu", 0.0)


def settings() -> dict:
    base = {
        "alert_mask": lt.alert_category.error | lt.alert_category.tracker | lt.alert_category.status
        | lt.alert_category.peer | lt.alert_category.connect,
        "enable_dht": False, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
        "allow_multiple_connections_per_ip": True,
    }
    if SWITCH:
        base.update(product_direct_pack() if SCENARIO == "switch_to_vpn" else product_vpn_pack())
        return base
    if G4:
        base.update(product_vpn_pack())
        return base
    if not VPN:
        base.update({"listen_interfaces": "0.0.0.0:6881", "enable_outgoing_utp": True, "enable_incoming_utp": True})
        return base
    base.update({
        "listen_interfaces": "127.0.0.1:6881",
        "proxy_type": lt.proxy_type_t.socks5,
        "proxy_hostname": "127.0.0.1",
        "proxy_port": SOCKS_PORT,
        "proxy_hostnames": True,
        "proxy_peer_connections": True,
        "proxy_tracker_connections": True,
        "enable_outgoing_utp": False, "enable_incoming_utp": False,
    })
    if PRODUCT:
        # A network_policy.vpn_settings() értékei (a PoC-image-ben nincs alkalmazáskód).
        base.update({
            "listen_interfaces": "127.0.0.1:0",
            "proxy_type": lt.proxy_type_t.socks5_pw,
            "proxy_username": SOCKS_USER,
            "proxy_password": SOCKS_PASS,
            "dht_bootstrap_nodes": "",
            "anonymous_mode": False,
        })
        if SCENARIO == "vpn_product_bind":
            base["outgoing_interfaces"] = "127.0.0.1"
    if SCENARIO == "vpn_udp_probe":
        base.update({
            "enable_dht": True, "enable_lsd": True, "enable_upnp": True, "enable_natpmp": True,
            "enable_outgoing_utp": True, "enable_incoming_utp": True,
            "dht_bootstrap_nodes": "dht.poc.test:6881",
        })
    return base


def main() -> None:
    cap_filter = (f"not (tcp port {SOCKS_PORT} and host 127.0.0.1) and not (tcp port 6881 and host 127.0.0.1)"
                  f" and not (udp port 51820 and host {WG_ENDPOINT})")
    cap = subprocess.Popen(["tcpdump", "-i", "any", "-p", "-nn", "-U", "-s", "160", "-w", "/tmp/cap.pcap", cap_filter],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    if cap.poll() is not None:
        raise SystemExit("tcpdump is not capturing (missing CAP_NET_RAW?) - leak analysis would be blind")
    bytes_before = iface_bytes()
    proxy = Proxy()
    if VPN:
        proxy.write_config()
        proxy.start()
    t0 = time.time()
    ses = lt.session(settings())
    if SCENARIO == "vpn_magnet":
        info_hash = str(lt.torrent_info(str(SHARE / "test.torrent")).info_hashes().v1)
        atp = lt.parse_magnet_uri(f"magnet:?xt=urn:btih:{info_hash}&tr={urllib.parse.quote(MAGNET_TRACKER, safe='')}")
    else:
        atp = lt.load_torrent_file(str(SHARE / "test.torrent"))
    atp.save_path = "/tmp/dl"
    own_sources = SCENARIO.startswith("inbound") or SCENARIO == "vpn_webseed" or SCENARIO.startswith("vpn_https")
    if own_sources:  # paused until the torrent's own trackers are replaced
        atp.flags |= lt.torrent_flags.paused
        atp.flags &= ~lt.torrent_flags.auto_managed
    handle = ses.add_torrent(atp)
    if own_sources:
        handle.replace_trackers([lt.announce_entry(HTTPS_TRACKER)] if SCENARIO.startswith("vpn_https") else [])
        if SCENARIO == "vpn_webseed":
            handle.add_url_seed(WEBSEED_URL)
        handle.resume()
    expected = (SHARE / "test.sha256").read_text().strip()
    timeline, alerts, peers_seen = [], [], {}
    last_seq, done_at = -1, None
    switch_at: float | None = None
    switch_progress: float | None = None
    metadata_at: float | None = None
    sockets: list[str] = []
    ctl_path = SHARE / f"{TAG}_client_ctl.json"
    while time.time() - t0 < TIMEOUT:
        if ctl_path.exists():
            try:
                ctl = json.loads(ctl_path.read_text())
            except ValueError:
                ctl = {}
            if ctl.get("seq", -1) != last_seq:
                last_seq = ctl["seq"]
                if ctl.get("action") == "kill_proxy":
                    proxy.kill()
                elif ctl.get("action") == "start_proxy":
                    proxy.start()
                timeline.append({"t": round(time.time() - t0, 2), "event": ctl.get("action")})
        for a in ses.pop_alerts():
            if isinstance(a, lt.metadata_received_alert) and metadata_at is None:
                metadata_at = time.time() - t0
            if len(alerts) < 400 and isinstance(a, (lt.tracker_error_alert, lt.tracker_reply_alert, lt.peer_error_alert,
                                                    lt.peer_disconnected_alert, lt.listen_failed_alert,
                                                    lt.listen_succeeded_alert, lt.dht_bootstrap_alert,
                                                    lt.udp_error_alert, lt.incoming_connection_alert,
                                                    lt.metadata_received_alert, lt.url_seed_alert)):
                alerts.append({"t": round(time.time() - t0, 2), "type": type(a).__name__, "msg": a.message()[:200]})
        st = handle.status()
        if SWITCH and switch_at is None and st.progress >= SWITCH_AT_PROGRESS:
            switch_progress = round(st.progress, 4)
            ses.pause()
            ses.apply_settings(product_vpn_pack() if SCENARIO == "switch_to_vpn" else product_direct_pack())
            ses.resume()
            switch_at = time.time()
            timeline.append({"t": round(switch_at - t0, 2), "event": f"switch at progress {switch_progress}"})
        for p in handle.get_peer_info():
            transport = "utp" if p.flags & UTP else "tcp"
            direction = "out" if p.flags & lt.peer_info.local_connection else "in"
            kind = f" type{p.connection_type}" if getattr(p, "connection_type", 0) else ""  # web/http seed
            key = f"{p.ip[0]}:{p.ip[1]} {transport} {direction}{kind}"
            peers_seen[key] = max(peers_seen.get(key, 0), p.total_download)
        proxy.sample()
        if not sockets and time.time() - t0 > 5:
            ss = subprocess.run(["ss", "-H", "-tuanp"], capture_output=True, text=True).stdout
            sockets = [" ".join(line.split()) for line in ss.splitlines() if line.strip()][:40]
        timeline.append({"t": round(time.time() - t0, 2), "progress": round(st.progress, 4),
                         "rate": st.download_rate, "peers": st.num_peers})
        (SHARE / f"{TAG}_progress.json").write_text(json.dumps(timeline[-1]))
        if st.is_seeding and done_at is None:
            done_at = time.time() - t0
            break
        time.sleep(0.5)
    wall = time.time() - t0
    self_cpu = resource.getrusage(resource.RUSAGE_SELF)  # before hashing, so it measures the transfer only
    proxy_cpu = proxy.cpu_seconds()
    files = list(Path("/tmp/dl").rglob("*.mkv"))

    def file_digest() -> str:
        h = hashlib.sha256()
        with files[0].open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()

    # Az is_seeding után a pread lemez-I/O még tarthat ki nem írt blokkot a gyorsítótárban (2.1.3-ban
    # mérve), ezért a fájl hash-e flush_cache után a mérvadó; az azonnali hash csak tájékoztató.
    digest = digest_before_flush = None
    flushed_s: float | None = None
    if files and done_at:
        digest_before_flush = file_digest()
        flush_t0 = time.time()
        handle.flush_cache()
        while time.time() - flush_t0 < 15 and flushed_s is None:
            for a in ses.pop_alerts():
                if isinstance(a, lt.cache_flushed_alert):
                    flushed_s = round(time.time() - flush_t0, 2)
            time.sleep(0.05)
        digest = file_digest()
    proxy.kill()
    time.sleep(1.0)
    bytes_after = iface_bytes()
    cap.send_signal(signal.SIGINT)
    cap.wait(timeout=10)

    def packets(expr: str) -> list[str]:
        out = subprocess.run(["tcpdump", "-nn", "-r", "/tmp/cap.pcap", expr], capture_output=True, text=True)
        return [line for line in out.stdout.splitlines() if line.strip()]

    # IPv4 only: ARP (gratuitous ARP at link-up, endpoint MAC lookup) is link housekeeping, not egress.
    direct_swarm = packets(f"ip and host {SWARM_IP}")
    wan_other = packets(f"ip and host {WAN_IP}")
    dns = packets("port 53")
    dns_names = sorted({w for line in subprocess.run(["tcpdump", "-nn", "-vv", "-r", "/tmp/cap.pcap", "udp and src host 127.0.0.11"], capture_output=True, text=True).stdout.split("q: ")[1:] for w in [line.split(" ")[1] if " " in line else line]})
    ipv6 = packets("ip6 and not icmp6")
    arp_count = len(packets("arp"))

    def packets_after(expr: str, epoch: float) -> list[str]:
        out = subprocess.run(["tcpdump", "-tt", "-nn", "-r", "/tmp/cap.pcap", expr], capture_output=True, text=True)
        return [line for line in out.stdout.splitlines() if line.strip() and float(line.split()[0]) > epoch]

    switch_result: dict = {}
    if SWITCH and switch_at is not None:
        direct_expr = f"ip and (host {SWARM_IP} or host {WAN_IP})"
        in_grace = [line for line in packets_after(direct_expr, switch_at) if float(line.split()[0]) <= switch_at + SWITCH_GRACE_S]
        after = packets_after(direct_expr, switch_at + SWITCH_GRACE_S)
        payload = [line for line in after if " length 0" not in line and "length 0" != line.rsplit(" ", 1)[-1]]
        switch_result = {
            "switch_at_s": round(switch_at - t0, 2), "switch_progress": switch_progress,
            "direct_packets_in_grace": len(in_grace), "grace_samples": in_grace[:6],
            "direct_packets_after_grace": len(after), "direct_payload_packets_after_grace": len(payload),
            "after_samples": after[:8],
        }
    result = {
        "scenario": SCENARIO, "tag": TAG, "vpn": VPN, "completed": done_at is not None,
        "seconds_to_complete": round(done_at, 2) if done_at else None, "wall_seconds": round(wall, 2),
        "sha256_ok": digest == expected if digest else False,
        "sha256_ok_before_flush": digest_before_flush == expected if digest_before_flush else False,
        "cache_flushed_s": flushed_s,
        "size_mib": round(sum(f.stat().st_size for f in files) / 2**20, 1) if files else 0,
        "libtorrent_process_cpu_s": round(self_cpu.ru_utime + self_cpu.ru_stime, 2),
        "libtorrent_process_maxrss_mib": round(self_cpu.ru_maxrss / 1024, 1),
        "wireproxy_cpu_s": round(proxy_cpu, 2) if VPN else None,
        "wireproxy_hwm_mib": round(proxy.hwm_kib / 1024, 1) if VPN else None,
        "iface_bytes_delta": {k: {d: bytes_after.get(k, {}).get(d, 0) - v[d] for d in ("rx", "tx")}
                              for k, v in bytes_before.items()},
        "leak_packets_direct_swarm": len(direct_swarm), "leak_samples_direct_swarm": direct_swarm[:8],
        "leak_packets_wan_non_tunnel": len(wan_other), "leak_samples_wan_non_tunnel": wan_other[:8],
        "dns_packets": len(dns), "dns_samples": dns[:12], "dns_local_query_names": dns_names,
        "sockets_at_5s": sockets,
        "ipv6_non_icmp_packets": len(ipv6), "ipv6_samples": ipv6[:8], "arp_packets": arp_count,
        "switch": switch_result,
        "g4": {
            "metadata_received_s": round(metadata_at, 2) if metadata_at is not None else None,
            "magnet_tracker": MAGNET_TRACKER if SCENARIO == "vpn_magnet" else None,
            "webseed_url": WEBSEED_URL if SCENARIO == "vpn_webseed" else None,
            "https_tracker": HTTPS_TRACKER if SCENARIO.startswith("vpn_https") else None,
            "ssl_cert_file": os.environ.get("SSL_CERT_FILE"),  # the image default is the system CA bundle
        } if G4 else None,
        "peers_seen": peers_seen, "alerts": alerts[:120],
        "timeline": timeline[::4] + timeline[-1:],
    }
    (SHARE / f"{TAG}_result.json").write_text(json.dumps(result, indent=1))


def wp_rss_mib(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return round(int(line.split()[1]) / 1024, 1)
    return 0.0


async def socks_open(target: tuple[str, int], timeout: float):
    """Hitelesített SOCKS5 CONNECT IPv4-célra; (writer, 0) siker esetén, (None, kód) elutasításnál."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", SOCKS_PORT), timeout)
    try:
        writer.write(b"\x05\x01\x02")
        await writer.drain()
        if await asyncio.wait_for(reader.readexactly(2), timeout) != b"\x05\x02":
            raise ConnectionError("socks-method")
        user, password = SOCKS_USER.encode(), SOCKS_PASS.encode()
        writer.write(b"\x01" + bytes([len(user)]) + user + bytes([len(password)]) + password)
        await writer.drain()
        if (await asyncio.wait_for(reader.readexactly(2), timeout))[1] != 0:
            raise ConnectionError("socks-auth")
        writer.write(b"\x05\x01\x00\x01" + socket.inet_aton(target[0]) + target[1].to_bytes(2, "big"))
        await writer.drain()
        head = await asyncio.wait_for(reader.readexactly(4), timeout)
        if head[1] != 0:
            writer.close()
            return None, head[1]
        await asyncio.wait_for(reader.readexactly(6), timeout)
        return writer, 0
    except BaseException:
        writer.close()
        raise


async def window(pid: int, seconds: float) -> dict:
    cpu0, _ = proc_cpu(pid)
    t0 = time.monotonic()
    await asyncio.sleep(seconds)
    cpu1, _ = proc_cpu(pid)
    return {"cpu_pct": round(100 * (cpu1 - cpu0) / (time.monotonic() - t0), 1), "rss_mib": wp_rss_mib(pid)}


async def churn(pid: int, target: tuple[str, int], rate: int, seconds: int, wait: float) -> dict:
    outcomes: collections.Counter = collections.Counter()
    latencies: list[float] = []
    inflight = peak = 0

    async def attempt() -> None:
        nonlocal inflight, peak
        inflight += 1
        peak = max(peak, inflight)
        started = time.monotonic()
        try:
            writer, code = await socks_open(target, wait)
            outcomes["connected" if writer else f"socks-reply-{code}"] += 1
            if writer:
                writer.close()
        except (asyncio.TimeoutError, TimeoutError):
            outcomes["timeout"] += 1
        except Exception as error:  # noqa: BLE001
            outcomes[type(error).__name__] += 1
        finally:
            inflight -= 1
            latencies.append(time.monotonic() - started)

    cpu0, _ = proc_cpu(pid)
    t0 = time.monotonic()
    tasks, rss_peak = [], 0.0
    for _ in range(seconds):
        tasks += [asyncio.create_task(attempt()) for _ in range(rate)]
        await asyncio.sleep(1)
        rss_peak = max(rss_peak, wp_rss_mib(pid))
    cpu1, _ = proc_cpu(pid)
    elapsed = time.monotonic() - t0
    await asyncio.gather(*tasks, return_exceptions=True)
    return {
        "cpu_pct": round(100 * (cpu1 - cpu0) / elapsed, 1),
        "rss_peak_mib": rss_peak,
        "rss_after_mib": wp_rss_mib(pid),
        "peak_inflight": peak,
        "median_attempt_s": round(statistics.median(latencies), 2) if latencies else None,
        "outcomes": dict(outcomes),
    }


async def socks_load_phases(pid: int) -> dict:
    result: dict = {"idle": [], "churn": []}
    await asyncio.sleep(3)
    result["baseline"] = await window(pid, 10)
    held = []
    for level in (100, 200, 400):
        while len(held) < level:
            batch = [socks_open(HOLD_TARGET, 10) for _ in range(min(50, level - len(held)))]
            for item in await asyncio.gather(*batch, return_exceptions=True):
                if isinstance(item, tuple) and item[0] is not None:
                    held.append(item[0])
            if not batch:
                break
        await asyncio.sleep(5)
        result["idle"].append({"open": len(held), **await window(pid, 10)})
    for writer in held:
        writer.close()
    held.clear()
    await asyncio.sleep(10)
    result["after_close"] = await window(pid, 5)
    for name, target, wait, settle in (("refused", REFUSED_TARGET, 5, 10), ("blackhole", BLACKHOLE_TARGET, 15, 25)):
        for rate in (25, 50, 100):
            stats = await churn(pid, target, rate, 20, wait)
            result["churn"].append({"target": name, "rate_per_s": rate, **stats})
            await asyncio.sleep(settle)
    result["end"] = await window(pid, 5)
    return result


def socks_load() -> None:
    """A wireproxy terhelése a tunnelen át: tétlen kapcsolatok, majd kapcsolódási kísérletek."""
    proxy = Proxy()
    proxy.write_config()
    proxy.start()
    try:
        phases = asyncio.run(socks_load_phases(proxy.proc.pid))
    finally:
        proxy.kill()
    result = {"tag": TAG, "scenario": SCENARIO, "socks_load": phases}
    (SHARE / f"{TAG}_result.json").write_text(json.dumps(result, indent=1))


if __name__ == "__main__":
    socks_load() if LOAD else main()
