"""Locust load harness for the StremHU source fork.

Covers four audit-named paths with synthetic ids only; no live tracker is
contacted by default. Every request is appended as one JSON line to the
JSONL file named by LOAD_RESULTS_JSONL; nothing is kept in memory.
"""

import json
import os
import time

from locust import HttpUser, events, task

DEFAULT_HOST = os.environ.get("TEST_BASE_URL", "http://localhost:7070")
API_KEY = os.environ.get("STREMHU_API_KEY", "synthetic-api-key")
RESULTS_JSONL = os.environ.get("LOAD_RESULTS_JSONL", "load-results.jsonl")
RUN_LABEL = os.environ.get("LOAD_RUN_LABEL", "unlabeled")
SESSION_COOKIE = os.environ.get("STREMHU_SESSION")
# LOCAL HTTPS mód ön/aláírt tanúsítvánnyal fut; a hitelesítést a futtató iktathatja ki.
TLS_VERIFY = os.environ.get("STREMHU_TLS_VERIFY", "true").lower() != "false"

STREAM_TOKEN = "synthetic-stream-token"
SEARCH_QUERY = "synthetic-search-query"
MEDIA_TYPE = "movie"
STREAM_ID = "synthetic-stream-id"


@events.init.add_listener
def _default_host(environment, **_kwargs):
    if not environment.host:
        environment.host = DEFAULT_HOST


@events.request.add_listener
def _record_request(**event):
    response = event.get("response")
    record = {
        "ts": time.time(),
        "run_label": RUN_LABEL,
        "task": event.get("name"),
        "method": event.get("request_type"),
        "path": event.get("url"),
        "status": getattr(response, "status_code", None),
        "response_time_ms": event.get("response_time"),
        "error": event.get("exception") is not None,
    }
    with open(RESULTS_JSONL, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


class StremHuUser(HttpUser):
    def on_start(self):
        self.client.verify = TLS_VERIFY

    @task(4)
    def relay_stream(self):
        self.client.get(f"/api/{API_KEY}/stream/{STREAM_TOKEN}", name="relay-stream")

    @task(3)
    def indexer_search(self):
        self.client.get("/api/torznab/api", params={"t": "search", "q": SEARCH_QUERY}, name="indexer-search")

    @task(2)
    def vpn_status(self):
        # Without STREMHU_SESSION the admin guard is expected to answer 401/403.
        cookies = {"STREMHU_SESSION": SESSION_COOKIE} if SESSION_COOKIE else None
        self.client.get("/api/vpn/status", name="vpn-status", cookies=cookies)

    @task(1)
    def singleflight_read(self):
        self.client.get(f"/api/{API_KEY}/stremio/stream/{MEDIA_TYPE}/{STREAM_ID}.json", name="singleflight-read")