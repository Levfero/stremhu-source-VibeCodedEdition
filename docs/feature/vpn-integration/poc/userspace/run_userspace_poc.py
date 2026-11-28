#!/usr/bin/env python3
"""Userspace-VPN (plug & play) PoC orchestrator — runs on the developer host, drives the local Docker engine.

Air-gapped topology (both networks `--internal`, no internet, no live Proton):
  vpnpoc-wan   172.30.10.0/24 : app 172.30.10.10  <-- WireGuard UDP -->  vpnpoc-wg 172.30.10.2
  vpnpoc-swarm 172.30.20.0/24 : vpnpoc-wg 172.30.20.2 (exit NAT, tracker, port forward 16881)
                                vpnpoc-seeder 172.30.20.3
                                app 172.30.20.10  (direct path on purpose: a bypass must be visible)
The app container runs with DEFAULT Docker privileges (no cap_add, no devices, no sysctl).
Only the simulated exit (vpnpoc-wg) gets NET_ADMIN; it is test infrastructure, not the product.

Usage (from any directory):
  POC_WIREPROXY_DIR=<folder holding the verified wireproxy binary> python run_userspace_poc.py
  POC_IMAGE=<image> overrides the PoC image (e.g. one built on a newer libtorrent).
Writes results/userspace-poc-results.json next to this file; removes every vpnpoc-* object afterwards.
WireGuard test keys and the G4 test CA / tracker certificate live only in the throwaway volume and are
never printed.
"""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

IMG = os.environ.get("POC_IMAGE", "stremhu-vpn-phase0-poc:rev4")
NETS = {"vpnpoc-wan": "172.30.10.0/24", "vpnpoc-swarm": "172.30.20.0/24"}
VOL = "vpnpoc-share"
HERE = Path(__file__).resolve().parent
WP_DIR = Path(os.environ["POC_WIREPROXY_DIR"]).resolve()
OUT = HERE / "results"
SCENARIOS = [  # direct last: its tracker entry would otherwise be dialled back through the exit
    ("vpn_tcp", "vpn_tcp", None),
    ("vpn_udp_probe", "vpn_udp_probe", None),
    ("killswitch_tunnel", "killswitch", "tunnel"),
    ("killswitch_proxy", "killswitch", "proxy"),
    ("inbound", "inbound", None),
    ("inbound_direct", "inbound_direct", None),
    ("inbound_direct_utp", "inbound_direct_utp", None),
    # G2 (terv Rev. 5): a termék csomagja, illetve ugyanaz outgoing_interfaces=127.0.0.1-gyel.
    ("vpn_product", "vpn_product", None),
    ("vpn_product_bind", "vpn_product_bind", None),
    # G3 (terv Rev. 5, L4): futás közbeni váltás aktív letöltés közben (25%-nál).
    ("switch_to_vpn", "switch_to_vpn", None),
    ("switch_to_direct", "switch_to_direct", None),
    # G4 (terv Rev. 5): magnet-metaadat, web seed, HTTPS-tracker SNI-vel (és ellenőrzés nélküli CA-val).
    ("vpn_magnet", "vpn_magnet", None),
    ("vpn_webseed", "vpn_webseed", None),
    ("vpn_https_tracker", "vpn_https_tracker", None),
    ("vpn_https_untrusted", "vpn_https_untrusted", None),
    ("direct", "direct", None),
]
# Csak név szerint kérve fut (hosszú terhelésmérés, nem szivárgásteszt): VPN-audit VO3.
EXTRA_SCENARIOS = [("socks_load", "socks_load", None)]


def docker(*args: str, check: bool = True, capture: bool = True) -> str:
    res = subprocess.run(["docker", *args], capture_output=capture, text=True)
    if check and res.returncode != 0:
        raise SystemExit(f"docker {' '.join(args[:3])} failed: {res.stderr.strip()[:400]}")
    return res.stdout.strip() if capture else ""


def cleanup() -> None:
    names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    for name in names:
        if name.startswith("vpnpoc-"):
            docker("rm", "-f", name, check=False)
    for net in NETS:
        docker("network", "rm", net, check=False)
    docker("volume", "rm", VOL, check=False)


def check_subnets() -> None:
    for net_id in docker("network", "ls", "-q").splitlines():
        info = json.loads(docker("network", "inspect", net_id))[0]
        if info["Name"] in NETS:
            continue
        for cfg in (info.get("IPAM") or {}).get("Config") or []:
            if cfg.get("Subnet") in NETS.values():
                raise SystemExit(f"subnet {cfg['Subnet']} already used by network {info['Name']}")


def share_read(name: str) -> str:
    return docker("exec", "vpnpoc-seeder", "cat", f"/share/{name}", check=False)


def share_json(name: str, default):
    raw = share_read(name)
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def wait_file(container: str, name: str, seconds: float) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if subprocess.run(["docker", "exec", container, "test", "-f", f"/share/{name}"]).returncode == 0:
            return
        time.sleep(1)
    logs = docker("logs", "--tail", "30", container, check=False)
    raise SystemExit(f"{container}: /share/{name} did not appear in {seconds}s\n{logs[-1500:]}")


def wait_seeder_announced(seconds: float) -> None:
    """The first scenario must not race the seeder's first announce (a magnet has no other peer source)."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        rows = share_json("server_events.json", {}).get("announces", [])
        if len({r.get("ih") for r in rows if r.get("src") == "172.30.20.3"}) >= 2:  # hybrid: v1 + v2
            return
        time.sleep(1)
    raise SystemExit(f"the seeder did not announce within {seconds}s")


def seeder_ctl(seq: int, **fields) -> None:
    payload = json.dumps({"seq": seq, **fields})
    docker("exec", "vpnpoc-seeder", "sh", "-c", f"echo '{payload}' > /share/seeder_ctl.json")


def client_ctl(tag: str, seq: int, action: str) -> None:
    payload = json.dumps({"seq": seq, "action": action})
    docker("exec", "vpnpoc-seeder", "sh", "-c", f"echo '{payload}' > /share/{tag}_client_ctl.json")


def progress(tag: str) -> float:
    return float(share_json(f"{tag}_progress.json", {}).get("progress", 0.0))


def run_scenario(tag: str, scenario: str, breaker: str | None, seq: list[int]) -> dict:
    name = f"vpnpoc-app-{tag}"
    seq[0] += 1
    seeder_ctl(seq[0], upload_rate=4 * 1024 * 1024 if breaker else 0, reannounce=True)
    events_before = share_json("server_events.json", {})
    peers_before = share_json("seeder_peers.json", {})
    # Only the direct control may resolve the tracker locally; in VPN runs a local lookup must surface
    # as a DNS packet to 127.0.0.11 (captured) instead of being answered silently from /etc/hosts.
    # A switch_to_vpn közvetlen módban indul (G3), ezért neki is kell a helyi feloldás. A váltás
    # után a libtorrent a neveket a proxyn át oldja fel (proxy_hostnames), így ez ott nem takar el
    # semmit; a közvetlen csomagokat a pcap továbbra is számolja.
    hosts = ["--add-host", "tracker.poc.test:172.30.20.2"] if scenario in ("direct", "switch_to_vpn") else []
    # G4: csak ez a forgatókönyv bízik a teszt-CA-ban; a vpn_https_untrusted a rendszer-CA-kkal fut.
    tls = ["-e", "SSL_CERT_FILE=/share/tls/ca.pem"] if scenario == "vpn_https_tracker" else []
    short = scenario.startswith("inbound_direct") or scenario == "vpn_https_untrusted"
    docker("create", "--name", name, "--network", "vpnpoc-wan", "--ip", "172.30.10.10", *hosts, *tls,
           "--cpus", "2", "--memory", "1g",
           "-e", f"POC_SCENARIO={scenario}", "-e", f"POC_TAG={tag}",
           # VO3: opcionális Go-memóriakorlát a wireproxynak (a kliens környezetéből örökli).
           *(["-e", f"GOMEMLIMIT={os.environ['POC_WIREPROXY_GOMEMLIMIT']}"] if os.environ.get("POC_WIREPROXY_GOMEMLIMIT") else []),
           "-e", f"POC_TIMEOUT={60 if short else 300}",
           "-v", f"{VOL}:/share", "-v", f"{HERE}:/poc:ro", "-v", f"{WP_DIR}:/opt/wireproxy:ro",
           "--entrypoint", "python3", IMG, "/poc/us_client.py")
    docker("network", "connect", "--ip", "172.30.20.10", "vpnpoc-swarm", name)
    docker("start", name)
    outage: dict = {}
    if scenario.startswith("inbound"):
        time.sleep(6)
        seq[0] += 1
        target = ["172.30.20.2", 16881] if scenario == "inbound" else ["172.30.20.10", 6881]
        seeder_ctl(seq[0], upload_rate=0, connect=target, outgoing_utp=scenario == "inbound_direct_utp")
    if breaker:
        deadline = time.time() + 200
        while progress(tag) < 0.3 and time.time() < deadline:
            time.sleep(0.5)
        outage["progress_at_break"] = progress(tag)
        if breaker == "tunnel":
            docker("exec", "vpnpoc-wg", "ip", "link", "set", "wg0", "down")
        else:
            client_ctl(tag, 1, "kill_proxy")
        time.sleep(3)
        outage["progress_3s_after_break"] = progress(tag)
        time.sleep(17)
        outage["progress_20s_after_break"] = progress(tag)
        if breaker == "tunnel":
            docker("exec", "vpnpoc-wg", "ip", "link", "set", "wg0", "up")
        else:
            client_ctl(tag, 2, "start_proxy")
        outage["restored_at_progress"] = progress(tag)
    code = docker("wait", name)
    result = share_json(f"{tag}_result.json", {"error": "no result", "exit_code": code,
                                                "logs": docker("logs", "--tail", "20", name, check=False)[-1500:]})
    events_after = share_json("server_events.json", {})
    peers_after = share_json("seeder_peers.json", {})
    result["exit_code"] = code
    result["outage"] = outage or None
    result["server_view"] = {k: events_after.get(k, [])[len(events_before.get(k, [])):] for k in events_after}
    t_start = min((r["t"] for rows in result["server_view"].values() for r in rows), default=0.0)
    announce_rows = [{"t": round(r["t"] - t_start, 2), **{k: r.get(k) for k in ("src", "proto", "ih", "event")}}
                     for r in result["server_view"].get("announces", [])][:20]
    for k, rows in result["server_view"].items():
        result["server_view"][k] = {"count": len(rows), "sources": sorted({r["src"] for r in rows}),
                                    "names": sorted({r["name"] for r in rows if "name" in r}),
                                    "protos": sorted({r["proto"] for r in rows if r.get("proto")}),
                                    "sni": sorted({r["sni"] for r in rows if r.get("sni")}),
                                    "tls": sorted({"ok" if r["ok"] else r.get("error") or "failed"
                                                   for r in rows if "ok" in r})}
    result["server_view"]["announce_rows"] = announce_rows
    result["seeder_view"] = {k: v for k, v in peers_after.items()
                             if k not in peers_before or v.get("count") != peers_before[k].get("count")
                             or v.get("bytes_up") != peers_before[k].get("bytes_up")}
    docker("rm", "-f", name, check=False)
    return result


def main() -> int:
    binary = WP_DIR / "wireproxy"
    if not binary.is_file():
        raise SystemExit(f"wireproxy binary missing in {WP_DIR}")
    OUT.mkdir(exist_ok=True)
    cleanup()
    check_subnets()
    env = {
        "docker_server": docker("version", "--format", "{{.Server.Version}}"),
        "image": IMG, "image_id": docker("image", "inspect", IMG, "--format", "{{.Id}}"),
        "libtorrent": docker("run", "--rm", "--network", "none", "--entrypoint", "python3", IMG, "-c",
                             "import libtorrent; print(libtorrent.__version__)"),
        "wireproxy_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "wireproxy_release": "v1.1.3 linux_amd64 (github.com/whyvl/wireproxy)",
    }
    try:
        for net, subnet in NETS.items():
            docker("network", "create", "--internal", "--subnet", subnet, net)
        docker("volume", "create", VOL)
        docker("run", "--rm", "--network", "none", "-v", f"{VOL}:/share", "--entrypoint", "sh", IMG, "-c",
               "mkdir -p /share/wg && cd /share/wg && umask 077 && wg genkey > server.key && wg pubkey < server.key > server.pub"
               " && wg genkey > client.key && wg pubkey < client.key > client.pub"
               # G4: eldobható teszt-CA és tracker.poc.test szervertanúsítvány (csak a kötetben).
               " && mkdir -p /share/tls && cd /share/tls"
               " && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2"
               " -subj /CN=vpnpoc-test-ca -addext basicConstraints=critical,CA:TRUE"
               " -addext keyUsage=critical,keyCertSign -keyout ca.key -out ca.pem 2>/dev/null"
               " && openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes"
               " -subj /CN=tracker.poc.test -keyout tracker.key -out tracker.csr 2>/dev/null"
               " && printf 'subjectAltName=DNS:tracker.poc.test\nextendedKeyUsage=serverAuth\n' > tracker.ext"
               " && openssl x509 -req -in tracker.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2"
               " -extfile tracker.ext -out tracker.pem 2>/dev/null && chmod 644 ca.pem")
        env["kernel"] = docker("run", "--rm", "--network", "none", "--entrypoint", "uname", IMG, "-r")
        docker("create", "--name", "vpnpoc-wg", "--network", "vpnpoc-wan", "--ip", "172.30.10.2",
               "--cap-add", "NET_ADMIN", "--sysctl", "net.ipv4.ip_forward=1",
               "-v", f"{VOL}:/share", "-v", f"{HERE}:/poc:ro", "--entrypoint", "python3", IMG, "/poc/us_wg_server.py")
        docker("network", "connect", "--ip", "172.30.20.2", "vpnpoc-swarm", "vpnpoc-wg")
        docker("start", "vpnpoc-wg")
        wait_file("vpnpoc-wg", "server_ready", 30)
        docker("create", "--name", "vpnpoc-seeder", "--network", "vpnpoc-swarm", "--ip", "172.30.20.3",
               "--add-host", "tracker.poc.test:172.30.20.2", "-e", "POC_SIZE_MIB=256",
               "-v", f"{VOL}:/share", "-v", f"{HERE}:/poc:ro", "--entrypoint", "python3", IMG, "/poc/us_seeder.py")
        docker("start", "vpnpoc-seeder")
        wait_file("vpnpoc-seeder", "seeder_ready", 300)
        wait_seeder_announced(60)
        results, seq = {}, [0]
        only = set(sys.argv[1:])
        for tag, scenario, breaker in SCENARIOS + [extra for extra in EXTRA_SCENARIOS if extra[0] in only]:
            if only and tag not in only:
                continue
            print(f"== {tag}", flush=True)
            results[tag] = run_scenario(tag, scenario, breaker, seq)
            r = results[tag]
            print(f"   completed={r.get('completed')} sha256_ok={r.get('sha256_ok')} t={r.get('seconds_to_complete')}"
                  f" leak_swarm={r.get('leak_packets_direct_swarm')} leak_wan={r.get('leak_packets_wan_non_tunnel')}"
                  f" dns={r.get('dns_packets')} wp_cpu={r.get('wireproxy_cpu_s')} lt_cpu={r.get('libtorrent_process_cpu_s')}",
                  flush=True)
        # Külön eredményfájl (pl. G2), hogy a lezárt PoC-eredmény ne változzon.
        path = OUT / os.environ.get("POC_RESULTS_NAME", "userspace-poc-results.json")
        if only and path.exists():  # partial rerun: keep the other scenarios' latest results
            merged = json.loads(path.read_text(encoding="utf-8"))
            merged["results"].update(results)
            merged.setdefault("partial_reruns", []).append({"environment": env, "scenarios": sorted(results)})
            results, env = merged["results"], merged["environment"]
        path.write_text(json.dumps({"environment": env, "results": results}, indent=1), encoding="utf-8")
    finally:
        cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
