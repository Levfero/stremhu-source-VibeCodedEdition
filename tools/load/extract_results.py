"""Aggregate tools/load JSONL results per task into a summary JSON file."""

import argparse
import json
from pathlib import Path


def _percentile(sorted_values, fraction):
    if not sorted_values:
        return None
    index = (len(sorted_values) - 1) * fraction
    lower = int(index)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = index - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def summarize(paths):
    groups = {}
    for path in paths:
        with Path(path).open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                groups.setdefault(record["task"], []).append(record)
    summary = {}
    for task_name, records in sorted(groups.items()):
        times = sorted(float(record["response_time_ms"]) for record in records if record.get("response_time_ms") is not None)
        summary[task_name] = {
            "count": len(records),
            "errors": sum(1 for record in records if record.get("error")),
            "p50_ms": _percentile(times, 0.50),
            "p95_ms": _percentile(times, 0.95),
            "p99_ms": _percentile(times, 0.99),
        }
    return summary


def main():
    parser = argparse.ArgumentParser(description="Summarize locust JSONL results per task.")
    parser.add_argument("files", nargs="+", help="JSONL result files produced by locustfile.py")
    parser.add_argument("--out", default="load-summary.json", help="summary JSON output path")
    args = parser.parse_args()
    summary = summarize(args.files)
    text = json.dumps(summary, indent=2)
    Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()