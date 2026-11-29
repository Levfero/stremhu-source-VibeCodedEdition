"""Admin diagnosztika: ideiglenes akadásfigyelő és részletes napló, automatikus kikapcsolással.

Alapból minden ki van kapcsolva, és újraindításkor is kikapcsolva indul. A bekapcsolás
``DIAGNOSTICS_DURATION_SECONDS`` után magától megszűnik, hogy ne maradjon bent.
"""

import asyncio
import datetime
from dataclasses import dataclass

from app.common.logger import set_verbose_buffer
from app.common.loop_diagnostics import LoopDiagnosticsStats, LoopStallMonitor

DIAGNOSTICS_DURATION_SECONDS = 2 * 60 * 60
STALL_THRESHOLD_SECONDS = 0.05


@dataclass(frozen=True)
class DiagnosticsState:
    enabled: bool
    verbose_logging: bool
    threshold_ms: int
    expires_at: datetime.datetime | None
    stalls_detected: int
    max_stall_ms: float | None
    gc_pauses_detected: int
    max_gc_pause_ms: float | None
    suppressed_reports: int


class DiagnosticsService:
    """Folyamatszintű állapot; a loop szálán használandó (API-kérésből, leállításkor)."""

    def __init__(self, duration_seconds: float = DIAGNOSTICS_DURATION_SECONDS,
                 threshold_seconds: float = STALL_THRESHOLD_SECONDS) -> None:
        self._duration = duration_seconds
        self._threshold = threshold_seconds
        self._monitor: LoopStallMonitor | None = None
        self._last_stats = LoopDiagnosticsStats()
        self._verbose = False
        self._expires_at: datetime.datetime | None = None
        self._expiry: asyncio.TimerHandle | None = None

    def enable(self, verbose_logging: bool) -> DiagnosticsState:
        loop = asyncio.get_running_loop()
        if self._monitor is None:
            self._monitor = LoopStallMonitor(threshold_seconds=self._threshold)
            self._monitor.start()
        self._set_verbose(verbose_logging)
        # Minden bekapcsolás újraindítja a kikapcsolási órát
        if self._expiry is not None:
            self._expiry.cancel()
        self._expiry = loop.call_later(self._duration, self.disable)
        self._expires_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=self._duration)
        return self.state()

    def disable(self) -> DiagnosticsState:
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        self._expires_at = None
        self._set_verbose(False)
        monitor, self._monitor = self._monitor, None
        if monitor is not None:
            monitor.stop()
            self._last_stats = monitor.stats
        return self.state()

    def _set_verbose(self, enabled: bool) -> None:
        if enabled != self._verbose:
            set_verbose_buffer(enabled)
            self._verbose = enabled

    def state(self) -> DiagnosticsState:
        stats = self._monitor.stats if self._monitor is not None else self._last_stats
        return DiagnosticsState(
            enabled=self._monitor is not None,
            verbose_logging=self._verbose,
            threshold_ms=round(self._threshold * 1000),
            expires_at=self._expires_at,
            stalls_detected=stats.stalls,
            max_stall_ms=round(stats.max_stall_seconds * 1000, 1) if stats.stalls else None,
            gc_pauses_detected=stats.gc_pauses,
            max_gc_pause_ms=round(stats.max_gc_pause_seconds * 1000, 1) if stats.gc_pauses else None,
            suppressed_reports=stats.suppressed_reports,
        )


diagnostics_service = DiagnosticsService()
