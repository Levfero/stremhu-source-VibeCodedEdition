# tools/load — locust baseline harness

Load-test harness for the StremHU source fork, built on locust. All ids are
synthetic fixtures; the harness does not contact a live tracker by default and
is not executed against a live server as part of the audit slice that added it.

## Covered paths

- Relay streaming: `GET /api/{STREMHU_API_KEY}/stream/{synthetic_stream_token}`
- Indexers search: `GET /api/torznab/api?t=search&q=<synthetic>` (Singleflight-protected search path)
- VPN status: `GET /api/vpn/status` (admin SessionGuard; sends the optional `STREMHU_SESSION` cookie when provided, otherwise the request is expected to answer 401/403)
- Singleflight-protected reads: `GET /api/{STREMHU_API_KEY}/stremio/stream/{media_type}/{stream_id}.json`

## Environment variables

- `TEST_BASE_URL` — base URL (default `http://localhost:7070`)
- `STREMHU_API_KEY` — API key for the relay/stremio paths (default synthetic placeholder)
- `STREMHU_SESSION` — optional session cookie for the VPN status path
- `LOAD_RESULTS_JSONL` — JSONL output path (default `load-results.jsonl` under `tools/load/`)
- `LOAD_RUN_LABEL` — label recorded on every JSONL line

## Install

```powershell
pip install -r requirements.txt
```

## Baseline run

```powershell
python run_baseline.py --hosts http://localhost:7070 http://localhost:7072
```

`run_baseline.py` enforces at least 5 repetitions and rotates the A/B host
order per repetition (even repetitions run A,B; odd repetitions run B,A). Each
run writes `results/<label>.jsonl` and, after all runs, extracts a combined
summary via `extract_results.py`.

## Extraction

```powershell
python extract_results.py results\rep0-A.jsonl results\rep0-B.jsonl --out load-summary.json
```

`extract_results.py` reads any number of JSONL files, groups by task, computes
count, error count and p50/p95/p99 latency, writes the summary JSON to `--out`
(default `load-summary.json`) and prints it. All state lives on disk; nothing
is kept in memory across runs.