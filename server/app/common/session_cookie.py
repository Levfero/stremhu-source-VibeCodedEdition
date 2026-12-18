"""A munkamenetsüti Secure jelzője kérésenként: alapból bekapcsolva."""

from starlette.datastructures import Headers
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.common.session_origin import is_plain_http_same_origin


class SessionCookieMiddleware:
    """A süti mindig `Secure`, kivéve ha a böngésző a szervert titkosítatlan `http://` címen nyitotta meg.

    Fordított proxy mögött a böngésző `https://` origint küld, ezért ott a jelző megmarad, akkor is,
    ha a proxy a szerverrel HTTP-n beszél. A `http://` címet a `session_origin` szabálya csak a
    MANUAL mód közvetlen helyi címén engedi be; minden más ilyen kérés 403-as választ kap.
    """

    def __init__(self, app: ASGIApp, *, secret_key: str, session_cookie: str, max_age: int) -> None:
        def build(https_only: bool) -> SessionMiddleware:
            return SessionMiddleware(
                app,
                secret_key=secret_key,
                session_cookie=session_cookie,
                max_age=max_age,
                https_only=https_only,
                same_site="lax",
            )

        self._secure = build(https_only=True)
        self._plain = build(https_only=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        plain = scope["type"] == "http" and is_plain_http_same_origin(scope["scheme"], Headers(scope=scope))
        await (self._plain if plain else self._secure)(scope, receive, send)
