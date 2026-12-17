"""BC-1 pool probe: samples the QueuePool while parallel shared_read_session() calls run.

Run from the server/ directory with the app importable (HOST_IP set), e.g.:
  .venv/Scripts/python.exe ../tools/load/pool_probe.py
Writes raw JSON to ../tools/load/results/bc1-pool-probe.json.
"""

import concurrent.futures
import json
import threading
import time
from pathlib import Path

from sqlalchemy import text

from app.common.database import engine, shared_read_session

N_CALLS = 200
N_THREADS = 8
SAMPLE_INTERVAL_S = 0.002
OUT_PATH = Path(__file__).resolve().parent / "results" / "bc1-pool-probe.json"


def _worker(index: int) -> None:
    with shared_read_session() as db:
        db.execute(text("SELECT 1"))
        time.sleep(0.01)


def main() -> None:
    samples: list[dict[str, object]] = []
    stop = threading.Event()

    def _sampler() -> None:
        while not stop.is_set():
            samples.append(
                {
                    "ts": time.time(),
                    "status": engine.pool.status(),
                    "checkedout": engine.pool.checkedout(),
                    "overflow": engine.pool.overflow(),
                }
            )
            time.sleep(SAMPLE_INTERVAL_S)

    sampler_thread = threading.Thread(target=_sampler)
    sampler_thread.start()
    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=N_THREADS) as executor:
        futures = [executor.submit(_worker, i) for i in range(N_CALLS)]
        for future in concurrent.futures.as_completed(futures):
            future.result()
    elapsed = time.time() - started
    stop.set()
    sampler_thread.join()

    result = {
        "label": "bc1-pool-probe",
        "n_calls": N_CALLS,
        "n_threads": N_THREADS,
        "elapsed_s": elapsed,
        "samples": len(samples),
        "max_checkedout": max((s["checkedout"] for s in samples), default=0),
        "max_overflow": max((s["overflow"] for s in samples), default=0),
        "pool_size": engine.pool.size(),
        "final_status": engine.pool.status(),
        "raw_samples": samples,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        f"pool probe done: calls={N_CALLS} threads={N_THREADS} elapsed={elapsed:.2f}s "
        f"max_checkedout={result['max_checkedout']} max_overflow={result['max_overflow']} "
        f"samples={len(samples)}"
    )


if __name__ == "__main__":
    main()