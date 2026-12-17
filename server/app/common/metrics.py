"""Prometheus-nyíltvonalú metrikák: kérésszám, késleltetés és háttérfeladat-mérő.

A gyűjtők importkor egyszer regisztrálódnak; a middleware tiszta ASGI (nem
BaseHTTPMiddleware), hogy a streamelt média-/feliratválaszokat ne pufferelje.
"""

import re
import time

from prometheus_client import Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HTTP_REQUESTS_TOTAL = Counter(
    "stremhu_http_requests_total",
    "Total HTTP requests",
    ["method", "path", "status"],
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "stremhu_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
BACKGROUND_TASKS_GAUGE = Gauge(
    "stremhu_background_tasks",
    "Number of pending fire-and-forget background tasks",
)


def observe_background_tasks() -> None:
    """A mértéket a háttérfeladat-halmaz aktuális méretéből frissíti."""
    from app.common.async_utils import _background_tasks

    BACKGROUND_TASKS_GAUGE.set(len(_background_tasks))


class MetricsMiddleware:
    """Kérésszámláló, késleltetés-hisztogram és háttérmérő a HTTP-kéréseken.

    A /metrics-endpoint kérése kimarad (ne mérje önmagát); a numerikus/UUID
    szegmens-szerű útvonalrészeket {id}-ra csukjuk, hogy a címkék száma ne
    robbanjon fel.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status_holder = {"code": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            # Kezeletlen kivétel után is kerüljön metrika: ha a válasz nem
            # kezdődött el, a status 500-as; ezután dobjuk tovább.
            status_holder["code"] = 500
            raise
        finally:
            duration = time.perf_counter() - started
            path = self._normalize_path(str(scope.get("path", "/")))
            method = str(scope.get("method", "GET"))
            HTTP_REQUESTS_TOTAL.labels(method=method, path=path, status=str(status_holder["code"])).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(method=method, path=path).observe(duration)
            observe_background_tasks()

    @staticmethod
    def _normalize_path(path: str) -> str:
        """ID-szerű szegmenseket {id}-ra csuk a címkerobbanás ellen.

        Numerikus, UUID, 32/40-hex (pl. torrent info_hash) és 8+ karakter
        hosszú alfanumerikus szegmenscserét hajt végre; a szegmens végén álló
        kiterjesztés (pl. .json) érintetlen marad, a statikus, rövid szegmensek
        (api, health, torznab) pedig nem csukódnak össze.
        """
        return _PATH_SEGMENT_ID_RE.sub("/{id}", path)


# UUID | 32/40-hex | tisztán numerikus | 8+ karakter alfanumerikus ID; a
# nézőtekerő csak szegmenshatárt (/, pont vagy a vég) enged, így a .json
# kiterjesztés megmarad és a rövid statikus szegmensek kimaradnak.
_PATH_SEGMENT_ID_RE = re.compile(
    r"/"
    r"(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|[0-9a-fA-F]{32}"
    r"|[0-9a-fA-F]{40}"
    r"|\d+"
    r"|[A-Za-z0-9]{8,})"
    r"(?=[./]|$)"
)
