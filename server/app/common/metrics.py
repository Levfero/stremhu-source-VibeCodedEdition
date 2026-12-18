"""Prometheus-metrikák: a kérések száma és késleltetése, valamint a háttérfeladatok száma.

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
    """A háttérfeladat-mérőt a feladathalmaz aktuális méretére állítja."""
    from app.common.async_utils import _background_tasks

    BACKGROUND_TASKS_GAUGE.set(len(_background_tasks))


class MetricsMiddleware:
    """Kérésszámláló, késleltetés-hisztogram és háttérfeladat-mérő a HTTP-kérésekhez.

    A /metrics végpont kérései kimaradnak (ne mérje önmagát); az azonosítónak
    látszó útvonalszegmensek helyére {id} kerül, hogy a címkék száma ne nőjön
    korlátlanul.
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
            # Kezeletlen kivételnél is készüljön metrika: 500-as státusszal
            # számoljuk, majd a kivételt továbbdobjuk.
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
        """Az azonosítónak látszó szegmenseket {id}-re cseréli, hogy kevés címke legyen.

        A numerikus, az UUID formátumú, a 32/40 jegyű hexadecimális (pl. torrent
        info_hash) és a legalább 8 karakteres alfanumerikus szegmenseket cseréli le;
        a szegmens végén álló kiterjesztés (pl. .json) és a rövid, statikus
        szegmensek (api, health, torznab) változatlanok maradnak.
        """
        return _PATH_SEGMENT_ID_RE.sub("/{id}", path)


# UUID | 32/40 jegyű hexa | tisztán numerikus | legalább 8 karakteres alfanumerikus
# azonosító; az előretekintés (lookahead) csak szegmenshatárt (/, pont vagy a szöveg
# vége) enged, így a .json kiterjesztés megmarad, a rövid statikus szegmensek kimaradnak.
_PATH_SEGMENT_ID_RE = re.compile(
    r"/"
    r"(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|[0-9a-fA-F]{32}"
    r"|[0-9a-fA-F]{40}"
    r"|\d+"
    r"|[A-Za-z0-9]{8,})"
    r"(?=[./]|$)"
)
