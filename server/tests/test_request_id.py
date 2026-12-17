import io
import logging
from typing import Any, cast

from fastapi.testclient import TestClient
from rich.console import Console
from rich.logging import RichHandler
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.common.async_utils import owned_to_thread
from app.common.log_safety import SensitiveNetworkLogFilter
from app.common.logger import (
    REQUEST_ID_PATTERN,
    REQUEST_ID_VAR,
    RequestIDLogFilter,
    resolve_request_id,
)
from app.main import RequestIDMiddleware, app


def test_valid_request_id_is_reused_and_echoed():
    resp = TestClient(app).get("/api/docs", headers={"X-Request-ID": "abc123-DEF_ghi"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "abc123-DEF_ghi"


def test_missing_or_invalid_header_generates_a_matching_id():
    client = TestClient(app)
    for header in [None, "x" * 65, "bad char!", ""]:
        headers = {} if header is None else {"X-Request-ID": header}
        resp = client.get("/api/docs", headers=headers)
        echoed = resp.headers["X-Request-ID"]
        assert echoed
        assert REQUEST_ID_PATTERN.fullmatch(echoed)
        if header:
            assert echoed != header


def filtered_request_id(record: logging.LogRecord) -> Any:
    """The filter sets record.request_id dynamically; read it back via cast."""
    return cast(Any, record).request_id


def test_filter_injects_request_id_defaulting_to_dash():
    record = logging.LogRecord("fixture", logging.INFO, __file__, 1, "hello", (), None)
    assert RequestIDLogFilter().filter(record)
    assert filtered_request_id(record) == "-"
    # Non-mutating: msg/args are untouched; the prefix comes from format strings only.
    assert record.getMessage() == "hello"

    token = REQUEST_ID_VAR.set("rid-1")
    try:
        record = logging.LogRecord("fixture", logging.INFO, __file__, 1, "hello", (), None)
        assert RequestIDLogFilter().filter(record)
        assert filtered_request_id(record) == "rid-1"
        assert record.getMessage() == "hello"
    finally:
        REQUEST_ID_VAR.reset(token)


def test_contextvar_propagates_into_owned_to_thread_within_a_request():
    captured: dict[str, str | None] = {}

    async def probe(request):
        captured["handler"] = REQUEST_ID_VAR.get()
        captured["thread"] = await owned_to_thread(lambda: REQUEST_ID_VAR.get())
        return JSONResponse({"ok": True})

    probe_app = Starlette(routes=[Route("/probe", probe)])
    probe_app.add_middleware(RequestIDMiddleware)
    resp = TestClient(probe_app).get("/probe", headers={"X-Request-ID": "ctx-42"})
    assert resp.headers["X-Request-ID"] == "ctx-42"
    assert captured["handler"] == "ctx-42"
    assert captured["thread"] == "ctx-42"


def test_sensitive_network_filter_not_broken_by_request_id():
    output = io.StringIO()
    handler = RichHandler(console=Console(file=output, width=160), rich_tracebacks=True, show_path=False)
    # Mirror the console wiring: the [req=...] prefix comes from the format string
    # (set via basicConfig in production), not from a mutated record.msg.
    handler.setFormatter(logging.Formatter("[req=%(request_id)s] %(message)s"))
    handler.addFilter(SensitiveNetworkLogFilter())
    handler.addFilter(RequestIDLogFilter())
    log = logging.Logger("fixture", level=logging.DEBUG)
    log.addHandler(handler)

    log.info("plain message")
    assert "[req=" in output.getvalue()
    assert "plain message" in output.getvalue()

    output.truncate(0)
    output.seek(0)
    # SensitiveNetworkLogFilter drops records by logger NAME; pin that it still drops
    # httpx-named records even with RequestIDLogFilter appended after it.
    log_httpx = logging.Logger("httpx", level=logging.DEBUG)
    log_httpx.addHandler(handler)
    log_httpx.info("httpx noise")
    assert output.getvalue() == ""


def test_resolve_request_id_rejects_malformed_values():
    assert resolve_request_id("ok-1") == "ok-1"
    assert resolve_request_id(None) is not None
    assert resolve_request_id("bad char!") != "bad char!"
    assert resolve_request_id("x" * 65) != "x" * 65
