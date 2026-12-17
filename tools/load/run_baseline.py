"""Rotated A/B baseline runner for the tools/load locust harness."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="Run rotated A/B locust baselines and extract summaries.")
    parser.add_argument("--repetitions", type=int, default=5, help="repetitions per host pair (must be >= 5)")
    parser.add_argument("--hosts", nargs=2, required=True, metavar=("A_URL", "B_URL"), help="two base URLs, A then B")
    parser.add_argument("--users", type=int, default=5, help="locust users per run")
    parser.add_argument("--duration", default="60s", help="locust per-run duration")
    args = parser.parse_args()
    if args.repetitions < 5:
        parser.error("--repetitions must be >= 5")
    results_dir = HERE / "results"
    results_dir.mkdir(exist_ok=True)
    produced = []
    for repetition in range(args.repetitions):
        order = args.hosts if repetition % 2 == 0 else list(reversed(args.hosts))
        for url in order:
            host_name = "A" if url == args.hosts[0] else "B"
            label = f"rep{repetition}-{host_name}"
            jsonl = results_dir / f"{label}.jsonl"
            env = os.environ.copy()
            env["TEST_BASE_URL"] = url
            env["LOAD_RUN_LABEL"] = label
            env["LOAD_RESULTS_JSONL"] = str(jsonl)
            completed = subprocess.run(
                [sys.executable, "-m", "locust", "-f", str(HERE / "locustfile.py"), "--headless", "-u", str(args.users), "-r", "1", "-t", args.duration, "--host", url],
                cwd=HERE,
                env=env,
                check=False,
            )
            if completed.returncode != 0:
                raise SystemExit(f"locust run {label} failed with exit code {completed.returncode}")
            produced.append(str(jsonl))
    extracted = subprocess.run([sys.executable, str(HERE / "extract_results.py"), *produced], cwd=HERE, check=False)
    if extracted.returncode != 0:
        raise SystemExit(f"extract_results.py failed with exit code {extracted.returncode}")


if __name__ == "__main__":
    main()