"""Ideiglenes event-loop akadásfigyelő és GC-szünetmérő az admin diagnosztikához.

A loop ``heartbeat`` másodpercenként jelet ad (egy ``call_later`` visszahívás); egy
háttérszál figyeli. Ha a jel a küszöbnél tovább elmarad, a szál az akadás alatt
``heartbeat``-enként mintát vesz arról, hol tart a loop szála (fájl:sor függvény,
változóérték nélkül), és a helyreálláskor egy sorban naplózza az akadás hosszát és a
leggyakoribb helyeket. A GC-szüneteket a ``gc.callbacks`` méri; a naplózást is a
háttérszál végzi, nem a GC-visszahívás.
"""

import asyncio
import gc
import logging
import os
import sys
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from functools import lru_cache
from types import FrameType

logger = logging.getLogger("app.diagnostics")

HEARTBEAT_SECONDS = 0.01
GC_PAUSE_THRESHOLD_SECONDS = 0.01
MAX_REPORTS_PER_MINUTE = 60
MAX_STACK_FRAMES = 6
MAX_SAMPLES_PER_STALL = 100
REPORTED_LOCATIONS = 2
_APP_ROOT = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # .../server/app
_THIS_FILE = os.path.normcase(os.path.abspath(__file__))


@dataclass
class LoopDiagnosticsStats:
    stalls: int = 0
    max_stall_seconds: float = 0.0
    gc_pauses: int = 0
    max_gc_pause_seconds: float = 0.0
    suppressed_reports: int = 0


@lru_cache(maxsize=4096)
def _classify(filename: str) -> tuple[str, bool]:
    """(megjelenített útvonal, alkalmazáskód-e); fájlrendszer-hívás nélkül, gyorsítótárazva."""
    path = os.path.normcase(os.path.abspath(filename))
    if path == _APP_ROOT or path.startswith(_APP_ROOT + os.sep):
        return "app/" + path[len(_APP_ROOT) + 1 :].replace(os.sep, "/"), True
    parts = path.replace(os.sep, "/").split("/")
    # Könyvtári keret: a site-packages utáni rész (vagy csak a fájlnév) elég
    if "site-packages" in parts:
        return "/".join(parts[parts.index("site-packages") + 1 :]), False
    return parts[-1], False


def describe_stack(frame: FrameType | None) -> str:
    """A loop-szál veremének rövid leírása: a legbelső keret és az alkalmazás saját keretei.

    A figyelő saját kereteit kihagyja; ha a minta a GC-mérés visszahívásában készült, a
    leírás ``GC közben:`` előtagot kap, és a GC-t kiváltó kódsort mutatja.
    """
    in_gc = False
    while frame is not None and os.path.normcase(os.path.abspath(frame.f_code.co_filename)) == _THIS_FILE:
        in_gc = in_gc or frame.f_code.co_name == "_on_gc"
        frame = frame.f_back
    labels: list[str] = []
    first = True
    while frame is not None and len(labels) < MAX_STACK_FRAMES:
        shown, is_app = _classify(frame.f_code.co_filename)
        if first or is_app:
            labels.append(f"{shown}:{frame.f_lineno} {frame.f_code.co_name}")
        first = False
        frame = frame.f_back
    if not labels:
        return "ismeretlen hely"
    text = " ← ".join(labels)
    return f"GC közben: {text}" if in_gc else text


@dataclass
class LoopStallMonitor:
    """Egy loophoz kötött figyelő; ``start``-ot a loop saját szálán kell hívni."""

    threshold_seconds: float
    heartbeat_seconds: float = HEARTBEAT_SECONDS
    gc_threshold_seconds: float = GC_PAUSE_THRESHOLD_SECONDS
    stats: LoopDiagnosticsStats = field(default_factory=LoopDiagnosticsStats)

    def __post_init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread_id = 0
        self._last_beat = 0.0
        self._beat_handle: asyncio.TimerHandle | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._gc_started: float | None = None
        self._gc_pauses: deque[tuple[int, float, int]] = deque(maxlen=256)
        self._report_times: deque[float] = deque()

    @property
    def running(self) -> bool:
        return self._thread is not None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._loop_thread_id = threading.get_ident()
        self._stop.clear()
        self._last_beat = time.monotonic()
        self._beat_handle = self._loop.call_later(self.heartbeat_seconds, self._beat)
        gc.callbacks.append(self._on_gc)
        self._thread = threading.Thread(target=self._watch, name="loop-stall-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Leállítás a loop szálán; a figyelőszál végét is megvárja."""
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop.set()
        if self._beat_handle is not None:
            self._beat_handle.cancel()
            self._beat_handle = None
        try:
            gc.callbacks.remove(self._on_gc)
        except ValueError:
            pass
        thread.join(timeout=1.0)
        self._drain_gc_pauses()

    def _beat(self) -> None:
        self._last_beat = time.monotonic()
        if not self._stop.is_set() and self._loop is not None:
            self._beat_handle = self._loop.call_later(self.heartbeat_seconds, self._beat)

    def _on_gc(self, phase: str, info: dict) -> None:
        # GC közben nem naplózunk: csak rögzítjük, a háttérszál írja ki.
        if phase == "start":
            self._gc_started = time.perf_counter()
        elif phase == "stop" and self._gc_started is not None:
            duration = time.perf_counter() - self._gc_started
            self._gc_started = None
            if duration >= self.gc_threshold_seconds:
                self._gc_pauses.append((int(info.get("generation", -1)), duration, int(info.get("collected", 0))))

    def _allow_report(self, now: float) -> bool:
        while self._report_times and now - self._report_times[0] > 60:
            self._report_times.popleft()
        if len(self._report_times) >= MAX_REPORTS_PER_MINUTE:
            self.stats.suppressed_reports += 1
            return False
        self._report_times.append(now)
        return True

    def _drain_gc_pauses(self) -> None:
        while self._gc_pauses:
            generation, duration, collected = self._gc_pauses.popleft()
            self.stats.gc_pauses += 1
            self.stats.max_gc_pause_seconds = max(self.stats.max_gc_pause_seconds, duration)
            if self._allow_report(time.monotonic()):
                logger.warning("[gc] gen%s szünet %.0f ms (felszabadított objektum: %s)", generation, duration * 1000, collected)

    def _sample(self, samples: Counter[str]) -> None:
        if sum(samples.values()) >= MAX_SAMPLES_PER_STALL:
            return
        samples[describe_stack(sys._current_frames().get(self._loop_thread_id))] += 1

    def _watch(self) -> None:
        stalled_since: float | None = None
        samples: Counter[str] = Counter()
        while not self._stop.wait(self.heartbeat_seconds):
            self._drain_gc_pauses()
            last_beat = self._last_beat
            now = time.monotonic()
            if stalled_since is None:
                if now - last_beat > self.threshold_seconds + self.heartbeat_seconds:
                    stalled_since = last_beat
                    samples.clear()
                    self._sample(samples)
            elif last_beat > stalled_since:
                duration = last_beat - stalled_since - self.heartbeat_seconds
                stalled_since = None
                self.stats.stalls += 1
                self.stats.max_stall_seconds = max(self.stats.max_stall_seconds, duration)
                if self._allow_report(now):
                    total = sum(samples.values())
                    locations = "; ".join(
                        f"{location} ({count}/{total} minta)"
                        for location, count in samples.most_common(REPORTED_LOCATIONS)
                    )
                    logger.warning("[loop-stall] %.0f ms; %s", duration * 1000, locations)
            else:
                self._sample(samples)
