import contextvars
import logging
import re
import secrets
import shutil

from rich.console import Console
from rich.logging import RichHandler

from app.common.log_buffer import log_buffer
from app.common.log_safety import SensitiveNetworkLogFilter
from app.config import NodeEnv, config

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
REQUEST_ID_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("stremhu_request_id", default="")


def generate_request_id() -> str:
    """12 hex chars — always matches REQUEST_ID_PATTERN, dependency-free."""
    return secrets.token_hex(6)


def resolve_request_id(header_value: str | None) -> str:
    """Reuse a well-formed incoming ID, otherwise mint a fresh one."""
    if header_value is not None and REQUEST_ID_PATTERN.fullmatch(header_value):
        return header_value
    return generate_request_id()


def current_request_id() -> str:
    return REQUEST_ID_VAR.get() or "-"


class RequestIDLogFilter(logging.Filter):
    """Tag every record with the current request id ('-' outside a request).

    Non-mutating: only sets ``record.request_id``; never touches ``record.msg``,
    ``record.args`` or ``record.exc_info``. The ``[req=...]`` prefix comes solely
    from format strings (e.g. the console format ``[req=%(request_id)s] %(message)s``).
    The admin log buffer renders ``record.getMessage()`` only, so its entries show
    the message without the prefix (accepted: no msg mutation is worth it there).

    Ordering contract: MUST be appended AFTER SensitiveNetworkLogFilter on a handler so
    it never re-stringifies an exception the safety filter has not yet vetted/replaced
    (see _replace_exception_record in log_safety.py).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = current_request_id()  # usable by %(request_id)s in format strings
        return True


class IgnoreHypercornDisconnectErrorFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            exc_type, exc_value, _ = record.exc_info
            if (
                exc_type
                and exc_type.__name__ == "LocalProtocolError"
                and "Too little data for declared Content-Length" in str(exc_value)
            ):
                return False
        return True


_console_handler: logging.Handler | None = None
# A részletes mód előtti szintek; None, ha a mód nincs bekapcsolva.
_base_levels: tuple[int, int] | None = None


def install_log_buffer() -> None:
    """Az admin naplónéző pufferét a gyökérnaplóra köti, a konzollal azonos szűrőkkel.

    Idempotens: a Hypercorn munkafolyamata az ``app.main`` importjakor is meghívja.
    """
    root = logging.getLogger()
    if log_buffer in root.handlers:
        return
    if not log_buffer.filters:
        log_buffer.addFilter(IgnoreHypercornDisconnectErrorFilter())
        log_buffer.addFilter(SensitiveNetworkLogFilter())
        log_buffer.addFilter(RequestIDLogFilter())
    root.addHandler(log_buffer)


def set_verbose_buffer(enabled: bool) -> None:
    """Ideiglenes részletes (INFO) napló csak a pufferbe; a konzol szintje nem változik."""
    global _base_levels
    root = logging.getLogger()
    if enabled:
        if _base_levels is None:
            console_level = _console_handler.level if _console_handler is not None else logging.NOTSET
            _base_levels = (root.level, console_level)
        root_level, console_level = _base_levels
        if _console_handler is not None:
            _console_handler.setLevel(max(root_level, console_level))
        root.setLevel(min(root_level, logging.INFO))
    elif _base_levels is not None:
        root_level, console_level = _base_levels
        root.setLevel(root_level)
        if _console_handler is not None:
            _console_handler.setLevel(console_level)
        _base_levels = None


def setup_logger():
    global _console_handler
    is_prod = config.node_env == NodeEnv.PROD

    terminal_width = shutil.get_terminal_size(fallback=(120, 50)).columns
    console = Console(width=terminal_width)

    handler = RichHandler(
        rich_tracebacks=True,
        show_path=True,
        console=console,
    )
    handler.addFilter(IgnoreHypercornDisconnectErrorFilter())
    handler.addFilter(SensitiveNetworkLogFilter())
    handler.addFilter(RequestIDLogFilter())

    logging.basicConfig(
        level=logging.WARNING if is_prod else logging.INFO,
        format="[req=%(request_id)s] %(message)s",
        datefmt="[%X]",
        handlers=[handler],
        force=True,
    )
    _console_handler = handler
    install_log_buffer()


logger = logging.getLogger(__name__)
