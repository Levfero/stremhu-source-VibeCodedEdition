import logging
import shutil

from rich.console import Console
from rich.logging import RichHandler

from app.common.log_buffer import log_buffer
from app.common.log_safety import SensitiveNetworkLogFilter
from app.config import NodeEnv, config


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

    logging.basicConfig(
        level=logging.WARNING if is_prod else logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[handler],
        force=True,
    )
    _console_handler = handler
    install_log_buffer()


logger = logging.getLogger(__name__)
