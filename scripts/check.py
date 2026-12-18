"""Minden kötelező ellenőrzés egyetlen paranccsal; ugyanezt futtatja a CI is.

    python scripts/check.py            # szerver és kliens
    python scripts/check.py server     # Ruff, basedpyright, pytest
    python scripts/check.py client     # ESLint, Prettier, Vitest, build

Semmit nem javít és nem ír át. Az első hibánál megáll, és nem nulla kóddal lép ki.
"""

import argparse
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER_TOOLS = ("ruff", "basedpyright", "pytest")


def server_steps() -> list[tuple[str, list[str]]]:
    if all(importlib.util.find_spec(tool) for tool in SERVER_TOOLS):
        python = [sys.executable]  # már a projekt környezetében futunk (CI, konténer)
    elif uv := shutil.which("uv"):
        python = [uv, "run", "--frozen", "python"]
    else:
        sys.exit("A szerver ellenőrzéséhez uv kell: https://docs.astral.sh/uv/")
    return [
        ("Ruff", [*python, "-m", "ruff", "check", "."]),
        ("basedpyright", [*python, "-m", "basedpyright"]),
        ("pytest", [*python, "-m", "pytest", "-q"]),
    ]


def client_steps() -> list[tuple[str, list[str]]]:
    npm = shutil.which("npm")
    if npm is None:
        sys.exit("A kliens ellenőrzéséhez Node.js és npm kell.")
    return [
        ("ESLint", [npm, "run", "lint"]),
        ("Prettier", [npm, "run", "format"]),
        ("Vitest", [npm, "run", "test"]),
        ("Build", [npm, "run", "build"]),
    ]


AREAS = {"server": server_steps, "client": client_steps}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # Windowson a csővezetékbe írt ékezet is olvasható legyen
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="A projekt ellenőrzéseinek futtatása.")
    parser.add_argument("areas", nargs="*", metavar="terület", help=f"{', '.join(AREAS)}; alapból mind")
    areas = parser.parse_args().areas or list(AREAS)
    if unknown := set(areas) - set(AREAS):
        parser.error(f"ismeretlen terület: {', '.join(sorted(unknown))}")

    # A HOST_IP a szerver kötelező beállítása; a tesztekhez egy dokumentációs cím elég.
    env = {"HOST_IP": "192.0.2.10", **os.environ, "PYTHONUTF8": "1"}
    for area in areas:
        for name, command in AREAS[area]():
            print(f"\n=== {area}: {name}", flush=True)
            started = time.monotonic()
            code = subprocess.run(command, cwd=ROOT / area, env=env, check=False).returncode
            if code:
                print(f"\nHIBA: {area}: {name} (kilépési kód: {code})", flush=True)
                return 1
            print(f"rendben, {time.monotonic() - started:.0f} s", flush=True)
    print(f"\nMinden ellenőrzés sikeres: {', '.join(areas)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
