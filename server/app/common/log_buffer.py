"""Az admin naplónéző memóriabeli, korlátos naplópuffere.

A puffer ugyanazokat a szűrőket kapja, mint a konzolkezelő (titokszűrés, a Hypercorn
ismert bontási hibája), így ugyanazt tartalmazza, amit a konténer naplója, plusz
amit az ideiglenes részletes mód hozzáad. Csak a munkafolyamatban él; újraindításkor
elvész.
"""

import datetime
import itertools
import logging
from collections import deque
from dataclasses import dataclass

LOG_BUFFER_CAPACITY = 1000
MAX_MESSAGE_CHARS = 2000
MAX_EXCEPTION_CHARS = 4000
# A hozzáférési napló kérésenként egy sor: részletes módban kiszorítaná a lényeget.
_EXCLUDED_LOGGERS = ("hypercorn.access",)


@dataclass(frozen=True, slots=True)
class LogEntry:
    seq: int
    time: datetime.datetime
    level: str
    level_no: int
    logger: str
    message: str
    exception: str | None


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"… [{len(text) - limit} karakter levágva]"


class LogBufferHandler(logging.Handler):
    """Az utolsó ``capacity`` naplóbejegyzés, formázva és csonkolva."""

    def __init__(self, capacity: int = LOG_BUFFER_CAPACITY) -> None:
        super().__init__()
        self.capacity = capacity
        self._entries: deque[LogEntry] = deque(maxlen=capacity)
        self._seq = itertools.count(1)
        self._formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        if any(record.name == name or record.name.startswith(name + ".") for name in _EXCLUDED_LOGGERS):
            return False
        return super().filter(record)

    def emit(self, record: logging.LogRecord) -> None:
        # A logging.Handler.handle a kezelő zárja alatt hívja: a puffer írása szálbiztos.
        try:
            message = _truncate(record.getMessage(), MAX_MESSAGE_CHARS)
            exception = None
            if record.exc_info:
                exception = self._formatter.formatException(record.exc_info)
            elif record.exc_text:
                exception = record.exc_text
            if record.stack_info:
                exception = f"{exception}\n{record.stack_info}" if exception else record.stack_info
            self._entries.append(
                LogEntry(
                    seq=next(self._seq),
                    time=datetime.datetime.fromtimestamp(record.created, tz=datetime.UTC),
                    level=record.levelname,
                    level_no=record.levelno,
                    logger=record.name,
                    message=message,
                    exception=_truncate(exception, MAX_EXCEPTION_CHARS) if exception else None,
                )
            )
        except Exception:
            self.handleError(record)

    def entries(self, after: int = 0, min_level: int = logging.NOTSET, limit: int = LOG_BUFFER_CAPACITY) -> list[LogEntry]:
        """A ``after`` utáni, legalább ``min_level`` szintű bejegyzések közül a legutolsó ``limit``."""
        self.acquire()
        try:
            snapshot = list(self._entries)
        finally:
            self.release()
        selected = [entry for entry in snapshot if entry.seq > after and entry.level_no >= min_level]
        return selected[-limit:] if limit > 0 else []

    def last_seq(self) -> int:
        self.acquire()
        try:
            return self._entries[-1].seq if self._entries else 0
        finally:
            self.release()

    def clear(self) -> None:
        self.acquire()
        try:
            self._entries.clear()
        finally:
            self.release()


log_buffer = LogBufferHandler()
