"""Locust load harness for the StremHU source fork.

Covers four audit-named paths with synthetic ids only; no live tracker is
contacted by default. Every request is appended as one JSON line to the
JSONL file named by LOAD_RESULTS_JSONL; lines are buffered in memory and
flushed in batches so the listener never does per-request disk I/O.
"""

import atexit
import json
import os
import sys
import threading
import time

from locust import HttpUser, events, task

DEFAULT_HOST = os.environ.get("TEST_BASE_URL", "http://localhost:7070")
API_KEY = os.environ.get("STREMHU_API_KEY", "synthetic-api-key")
RESULTS_JSONL = os.environ.get("LOAD_RESULTS_JSONL", "load-results.jsonl")
RUN_LABEL = os.environ.get("LOAD_RUN_LABEL", "unlabeled")
SESSION_COOKIE = os.environ.get("STREMHU_SESSION")
# A helyi HTTPS mód önaláírt tanúsítvánnyal fut; a tanúsítvány ellenőrzését a futtató kikapcsolhatja.
TLS_VERIFY = os.environ.get("STREMHU_TLS_VERIFY", "true").lower() != "false"

STREAM_TOKEN = "synthetic-stream-token"
SEARCH_QUERY = "synthetic-search-query"
MEDIA_TYPE = "movie"
STREAM_ID = "synthetic-stream-id"

# Task-scoped expected HTTP statuses. 5xx always counts as an error; any
# 4xx counts as an error unless the task has an entry here listing the
# statuses it deliberately accepts, because vpn-status hits
# /api/vpn/status without a session cookie and expects 401/403 — a blanket
# >=400 check would flag those as false errors.
EXPECTED_STATUSES = {"vpn-status": {401, 403}}

# Buffered JSONL writer: the request listener only appends serialized lines
# to an in-memory buffer; disk I/O happens in batches outside the lock.
# Flushing on test_stop (and atexit as a safety net) guarantees no buffered
# line is lost; a failed write re-buffers its lines at the front instead of
# dropping them, and never raises into the locust event loop.
FLUSH_EVERY = 100
# Hard cap on the in-memory buffer: bounds memory when the disk is
# persistently broken (failed lines are re-buffered on every flush).
# When exceeded, the OLDEST lines are dropped so the newest data survives.
MAX_BUFFERED_LINES = 10_000
_buffer = []
_buffer_lock = threading.Lock()
_flush_error_reported = False


def _take_buffer_locked():
    # Caller must hold _buffer_lock. Swap the buffer out; returns None if empty.
    global _buffer
    if not _buffer:
        return None
    lines, _buffer = _buffer, []
    return lines


def _write_lines(lines):
    # Disk I/O runs OUTSIDE _buffer_lock so recording threads never block on
    # a flush. On failure the lines go back to the FRONT of the buffer (they
    # are retried at the next flush / on shutdown) and the error is reported
    # to stderr at most once until the next successful write.
    global _flush_error_reported
    try:
        with open(RESULTS_JSONL, "a", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))
    except Exception as exc:  # a flush must never crash the run
        with _buffer_lock:
            _buffer[0:0] = lines
            dropped = 0
            if len(_buffer) > MAX_BUFFERED_LINES:
                dropped = len(_buffer) - MAX_BUFFERED_LINES
                del _buffer[:dropped]  # keep the MOST RECENT lines
        if not _flush_error_reported:
            _flush_error_reported = True
            message = (
                f"locustfile: JSONL flush failed ({exc!r}); "
                f"{len(lines)} line(s) re-buffered"
            )
            if dropped:
                message += (
                    f", {dropped} oldest buffered line(s) dropped "
                    f"(cap {MAX_BUFFERED_LINES})"
                )
            print(message, file=sys.stderr)
    else:
        _flush_error_reported = False


def _flush():
    with _buffer_lock:
        lines = _take_buffer_locked()
    if lines is not None:
        _write_lines(lines)


atexit.register(_flush)


@events.init.add_listener
def _default_host(environment, **_kwargs):
    if not environment.host:
        environment.host = DEFAULT_HOST


def _is_error(event):
    if event.get("exception") is not None:
        return True
    status = getattr(event.get("response"), "status_code", None)
    if status is None:
        return False
    if status >= 500:
        return True
    expected = EXPECTED_STATUSES.get(event.get("name"))
    if expected is not None:
        # Task-scoped: only 4xx outside the expected set is an error.
        return status >= 400 and status not in expected
    # No entry: any 4xx is unexpected for this task.
    return status >= 400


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
        "error": _is_error(event),
    }
    line = json.dumps(record)
    lines = None
    with _buffer_lock:
        _buffer.append(line)
        if len(_buffer) >= FLUSH_EVERY:
            lines = _take_buffer_locked()
    if lines is not None:
        _write_lines(lines)


@events.test_stop.add_listener
def _flush_on_stop(**_kwargs):
    _flush()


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