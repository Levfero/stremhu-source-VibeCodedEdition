"""Admin naplónéző és diagnosztika: korlátos, titokszűrt puffer; ideiglenes akadásfigyelő,
amely a valódi blokkoló helyet nevezi meg; automatikus kikapcsolás; csak admin."""

import asyncio
import gc
import logging
import sys
import time
import typing

import httpx
import pytest
from fastapi.testclient import TestClient

from app.common import logger as app_logger, loop_diagnostics
from app.common.log_buffer import MAX_MESSAGE_CHARS, LogBufferHandler, log_buffer
from app.common.log_safety import SensitiveNetworkLogFilter
from app.common.loop_diagnostics import LoopStallMonitor, describe_stack
from app.main import app
from app.modules.diagnostics import router as diagnostics_router
from app.modules.diagnostics.service import DiagnosticsService, diagnostics_service
from app.modules.users.models import UserModel

SECRET = "fixture-secret-0123456789abcdef"


def _buffer_logger(name: str, handler: logging.Handler) -> logging.Logger:
    log = logging.getLogger(name)
    log.handlers = [handler]
    log.propagate = False
    log.setLevel(logging.DEBUG)
    return log


def test_buffer_keeps_the_newest_entries_and_filters_by_sequence_and_level():
    handler = LogBufferHandler(capacity=3)
    log = _buffer_logger("tests.diagnostics.ring", handler)

    for index in range(5):
        log.warning("bejegyzés %s", index)
    log.info("info")

    entries = handler.entries()
    assert [e.message for e in entries] == ["bejegyzés 3", "bejegyzés 4", "info"]
    assert [e.seq for e in entries] == [4, 5, 6]
    assert [e.message for e in handler.entries(after=4)] == ["bejegyzés 4", "info"]
    assert [e.message for e in handler.entries(min_level=logging.WARNING)] == ["bejegyzés 3", "bejegyzés 4"]
    assert [e.message for e in handler.entries(limit=1)] == ["info"]
    assert handler.last_seq() == 6


def test_buffer_truncates_long_messages_and_keeps_the_traceback():
    handler = LogBufferHandler()
    log = _buffer_logger("tests.diagnostics.long", handler)

    log.warning("x" * (MAX_MESSAGE_CHARS + 50))
    try:
        raise ValueError("hibás érték")
    except ValueError:
        log.exception("sikertelen művelet")

    long_entry, error_entry = handler.entries()
    assert long_entry.message.startswith("x" * MAX_MESSAGE_CHARS)
    assert "50 karakter levágva" in long_entry.message
    assert error_entry.level == "ERROR"
    assert error_entry.exception is not None and "ValueError: hibás érték" in error_entry.exception


def test_installed_buffer_redacts_network_errors_like_the_console():
    # A valódi, telepített puffer ugyanazt a titokszűrőt kapja, mint a konzol.
    app_logger.install_log_buffer()
    assert any(isinstance(f, SensitiveNetworkLogFilter) for f in log_buffer.filters)
    before = log_buffer.last_seq()
    error = httpx.ConnectError(f"https://tracker.invalid/?passkey={SECRET}")
    logging.getLogger("app.tests.diagnostics").warning("letöltés: %s", error)

    texts = [f"{e.message} {e.exception}" for e in log_buffer.entries(after=before)]
    assert texts and all(SECRET not in text for text in texts)


def test_access_log_lines_stay_out_of_the_buffer():
    handler = LogBufferHandler()
    _buffer_logger("hypercorn.access", handler).warning("GET 200 1")
    assert handler.entries() == []


def test_verbose_mode_reaches_the_buffer_but_not_the_console(monkeypatch):
    console = logging.StreamHandler()
    monkeypatch.setattr(app_logger, "_console_handler", console)
    root = logging.getLogger()
    original = root.level
    root.setLevel(logging.WARNING)
    try:
        app_logger.set_verbose_buffer(True)
        assert root.level == logging.INFO
        assert console.level == logging.WARNING
        app_logger.set_verbose_buffer(False)
        assert root.level == logging.WARNING
        assert console.level == logging.NOTSET
    finally:
        app_logger.set_verbose_buffer(False)
        root.setLevel(original)


def _blocking_work(seconds: float) -> None:
    time.sleep(seconds)


@pytest.mark.anyio
async def test_stall_monitor_names_the_blocking_call_site(caplog):
    caplog.set_level(logging.WARNING, logger="app.diagnostics")
    monitor = LoopStallMonitor(threshold_seconds=0.03)
    monitor.start()
    try:
        await asyncio.sleep(0.05)
        _blocking_work(0.15)
        for _ in range(100):
            if monitor.stats.stalls >= 1:
                break
            await asyncio.sleep(0.01)
    finally:
        monitor.stop()

    stalls = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[loop-stall]")]
    assert len(stalls) == 1, stalls
    # Az akadás alatt több minta készül; a leggyakoribb hely a blokkoló hívás
    top_location = stalls[0].split("; ", 1)[1]
    assert top_location.startswith("test_diagnostics.py:"), stalls[0]
    assert "_blocking_work" in top_location.split(" ← ")[0]
    assert "minta)" in stalls[0]
    assert monitor.stats.stalls == 1
    assert 0.12 <= monitor.stats.max_stall_seconds <= 0.5


def _describe_here() -> str:
    return describe_stack(sys._getframe())


def test_stack_description_names_the_caller_without_monitor_frames():
    text = _describe_here()
    assert text.startswith("test_diagnostics.py:") and "_describe_here" in text
    assert "loop_diagnostics.py" not in text


def _trigger_gc_callback(monitor: LoopStallMonitor) -> None:
    monitor._on_gc("start", {})


def test_sample_taken_inside_the_gc_callback_is_labelled_with_the_trigger():
    # A GC-visszahívásban vett minta ne a figyelő saját sorát mutassa, hanem a kiváltó kódot.
    captured: list[str] = []
    real_perf_counter = loop_diagnostics.time.perf_counter

    def spy() -> float:
        captured.append(describe_stack(sys._getframe(1)))
        return real_perf_counter()

    monitor = LoopStallMonitor(threshold_seconds=1.0)
    loop_diagnostics.time.perf_counter = spy
    try:
        _trigger_gc_callback(monitor)
    finally:
        loop_diagnostics.time.perf_counter = real_perf_counter

    assert captured[0].startswith("GC közben: test_diagnostics.py:"), captured[0]
    assert "_trigger_gc_callback" in captured[0]
    assert "loop_diagnostics.py" not in captured[0]


@pytest.mark.anyio
async def test_idle_loop_reports_no_stall():
    monitor = LoopStallMonitor(threshold_seconds=0.1)
    monitor.start()
    try:
        for _ in range(20):
            await asyncio.sleep(0.01)
    finally:
        monitor.stop()
    assert monitor.stats.stalls == 0


@pytest.mark.anyio
async def test_gc_pauses_are_measured_and_logged_outside_the_collector(caplog):
    caplog.set_level(logging.WARNING, logger="app.diagnostics")
    monitor = LoopStallMonitor(threshold_seconds=1.0, gc_threshold_seconds=0.0)
    monitor.start()
    try:
        gc.collect()
        for _ in range(100):
            if monitor.stats.gc_pauses >= 1:
                break
            await asyncio.sleep(0.01)
    finally:
        monitor.stop()
    assert monitor.stats.gc_pauses >= 1
    assert any(r.getMessage().startswith("[gc] gen2") for r in caplog.records)
    assert monitor._on_gc not in gc.callbacks


@pytest.mark.anyio
async def test_diagnostics_switch_themselves_off_and_restore_everything(monkeypatch):
    console = logging.StreamHandler()
    monkeypatch.setattr(app_logger, "_console_handler", console)
    root = logging.getLogger()
    original = root.level
    root.setLevel(logging.WARNING)
    service = DiagnosticsService(duration_seconds=0.05, threshold_seconds=0.05)
    try:
        state = service.enable(verbose_logging=True)
        assert state.enabled and state.verbose_logging and state.expires_at is not None
        assert root.level == logging.INFO
        monitor = service._monitor
        assert monitor is not None and monitor.running

        for _ in range(100):
            if not service.state().enabled:
                break
            await asyncio.sleep(0.01)

        state = service.state()
        assert not state.enabled and not state.verbose_logging and state.expires_at is None
        assert root.level == logging.WARNING and console.level == logging.NOTSET
        assert not monitor.running and monitor._on_gc not in gc.callbacks
    finally:
        service.disable()
        root.setLevel(original)


def _admin_dependency():
    return typing.get_args(diagnostics_router.AdminUser)[1].dependency


def test_endpoints_require_a_session():
    client = TestClient(app)
    assert client.get("/api/diagnostics/logs").status_code in {401, 403}
    assert client.get("/api/diagnostics/state").status_code in {401, 403}
    assert client.put("/api/diagnostics/state", json={"enabled": True}).status_code in {401, 403}


def test_admin_reads_logs_and_toggles_diagnostics_without_caching():
    app_logger.install_log_buffer()
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[_admin_dependency()] = lambda: UserModel(id="admin", username="admin", role_id="admin")
    try:
        client = TestClient(app)
        before = log_buffer.last_seq()
        logging.getLogger("app.tests.diagnostics").warning("szűrt figyelmeztetés")
        logging.getLogger("app.tests.diagnostics").error("látható hiba a naplónézőben")

        response = client.get("/api/diagnostics/logs", params={"after": before, "min_level": "ERROR"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert [e["message"] for e in body["entries"]] == ["látható hiba a naplónézőben"]
        assert body["lastSeq"] >= before + 1

        enabled = client.put("/api/diagnostics/state", json={"enabled": True, "verboseLogging": False})
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True and enabled.json()["expiresAt"] is not None
        assert enabled.headers["cache-control"] == "no-store"

        disabled = client.put("/api/diagnostics/state", json={"enabled": False})
        assert disabled.json()["enabled"] is False
        assert client.get("/api/diagnostics/state").json()["enabled"] is False
    finally:
        diagnostics_service.disable()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
