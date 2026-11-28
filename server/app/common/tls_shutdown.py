"""Rövid TLS-lezárási időkorlát a Hypercorn szervereinek.

A Hypercorn leálláskor lezárja a tétlen kapcsolatokat, majd `server.wait_closed()`-dal
megvárja őket. HTTPS-en az asyncio a lezáráskor megvárja a kliens TLS close_notify
válaszát, alapból 30 s-ig (`ssl_shutdown_timeout`). Egy tétlen kliens (lejátszó,
böngészőfül) nem olvas, a Docker porttovábbítója pedig a kliens lezárásakor csak félig
zárja a kapcsolatot, így válasz nem jön. A leállás ennyit vár, a Docker közben SIGKILL-lel
leállítja a konténert, és az alkalmazás leállítási lánca (resume-adatok, natív session) nem
fut le. A Hypercorn ezt a paramétert nem adja át, ezért a munkafolyamat az alkalmazás
importjakor itt állítja be.
"""

import asyncio
import functools
import inspect
from collections.abc import Callable
from typing import Any

_MARKER = "_stremhu_tls_shutdown_timeout"


def _quiet_after_tls_timeout(callback: Callable[..., Any]) -> Callable[..., Any]:
    """Az időkorlát lejártakor a `writer.wait_closed()` `TimeoutError`-t dob, miután az
    asyncio már lezárta a kapcsolatot. A Hypercorn ezt nem fogja el, és hibaként naplózná;
    ilyenkor elnyeljük, más hibát továbbengedünk."""

    @functools.wraps(callback)
    async def guarded(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            result = callback(reader, writer)
            if inspect.isawaitable(result):
                await result
        except TimeoutError:
            if not writer.is_closing():
                raise

    return guarded


def install_tls_shutdown_timeout(seconds: float) -> None:
    """Az `asyncio.start_server` TLS-es hívásai `ssl_shutdown_timeout=seconds`-ot kapnak,
    ha a hívó nem ad meg sajátot. Ismételt hívásnál csak az értéket frissíti."""
    current = asyncio.start_server
    original = getattr(current, _MARKER, None) or current

    @functools.wraps(original)
    async def start_server(*args: Any, **kwargs: Any) -> asyncio.Server:
        if kwargs.get("ssl") is not None:
            kwargs.setdefault("ssl_shutdown_timeout", seconds)
            if args:
                args = (_quiet_after_tls_timeout(args[0]), *args[1:])
            elif "client_connected_cb" in kwargs:
                kwargs["client_connected_cb"] = _quiet_after_tls_timeout(kwargs["client_connected_cb"])
        return await original(*args, **kwargs)

    setattr(start_server, _MARKER, original)
    asyncio.start_server = start_server
