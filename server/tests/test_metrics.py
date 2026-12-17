"""/metrics: prometheus-nyiltvonalu kimenet, hitelesites nelkul, es a middleware szamitasi magatartasa."""

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.common.metrics import HTTP_REQUESTS_TOTAL, MetricsMiddleware
from app.main import app


def _counter_value(method: str, path: str, status: str) -> float:
    return HTTP_REQUESTS_TOTAL.labels(method=method, path=path, status=status)._value.get()


async def _ok_app(scope: Scope, receive: Receive, send: Send) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def _raising_app(scope: Scope, receive: Receive, send: Send) -> None:
    raise RuntimeError("boom")


def _run_middleware(path: str, asgi_app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
    middleware = MetricsMiddleware(asgi_app)

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        return None

    scope: Scope = {"type": "http", "path": path, "method": "GET", "headers": []}
    asyncio.run(middleware(scope, receive, send))


def test_metrics_endpoint_returns_exposition_format():
    client = TestClient(app)
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    body = response.text
    assert "stremhu_http_requests_total" in body
    assert "stremhu_http_request_duration_seconds" in body
    assert "stremhu_background_tasks" in body


def test_metrics_no_auth_required():
    client = TestClient(app)
    response = client.get("/metrics")
    assert response.status_code == 200


def test_request_counter_increments_after_request():
    client = TestClient(app)
    before = _counter_value("GET", "/api/health", "200")
    response = client.get("/api/health")
    assert response.status_code == 200
    assert _counter_value("GET", "/api/health", "200") == before + 1


def test_metrics_path_normalization_collapses_numeric_ids():
    before = _counter_value("GET", "/api/things/{id}", "200")
    _run_middleware("/api/things/12345", _ok_app)
    assert _counter_value("GET", "/api/things/{id}", "200") == before + 1


def test_metrics_records_500_and_reraises_on_unhandled_exception():
    before = _counter_value("GET", "/api/boom", "500")
    with pytest.raises(RuntimeError):
        _run_middleware("/api/boom", _raising_app)
    assert _counter_value("GET", "/api/boom", "500") == before + 1
