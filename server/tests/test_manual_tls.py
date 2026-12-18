"""MANUAL mód: a süti a proxyn át védett marad, a közvetlen helyi címen pedig működik a belépés."""

from http.cookies import SimpleCookie

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.common import database, session_origin
from app.config import config
from app.main import app
from app.modules.network.service import NetworkService
from app.modules.network.ssl.service import SslService
from app.modules.roles.models import RoleModel
from app.modules.settings.models import SettingModel
from app.modules.settings.schemas.internal import NetworkSettings
from app.modules.users.models import UserModel
from app.run import startup_url

PROXY = "https://proxy.fixture.invalid"
DIRECT = "http://192.0.2.1:7070"
MANUAL = {"mode": "manual", "host": "proxy.fixture.invalid"}
LOCAL = {"mode": "local", "host": "lh.invalid", "ip": "192.0.2.1", "self_signed": False, "fullchain": "f", "privkey": "p", "expires_at": 0}
AUTO = {"mode": "auto", "host": "ah.invalid", "token": "", "email": "", "connection": "local", "provider": "p", "ip": "192.0.2.1", "account_key": "", "fullchain": "f", "privkey": "p", "expires_at": 0}


@pytest.fixture
def serve(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'manual.db'}", hide_parameters=True)
    database.Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(config, "reverse_proxy_domain", None)
    monkeypatch.setattr(config, "session_allowed_origins", [])
    monkeypatch.setattr(config, "host_ip", "192.0.2.1")
    monkeypatch.setattr(config, "port", 7070)
    session_origin.clear_origin_cache()

    def start(network: dict):
        with Session(engine) as db:
            db.add_all([RoleModel(id="admin", name="A"), SettingModel(key="network", value=network)])
            db.flush()
            db.add(UserModel(id="one", username="one", role_id="admin", password_hash=PasswordHasher().hash("synthetic-password")))
            db.commit()

    yield start
    session_origin.clear_origin_cache()
    engine.dispose()


def login(client: TestClient, origin: str, **headers: str):
    return client.post("/api/auth/login", headers={"Origin": origin, **headers}, json={"username": "one", "password": "synthetic-password"})


def is_secure(response) -> bool:
    cookie = SimpleCookie()
    cookie.load(response.headers["set-cookie"])
    morsel = cookie["stremhu.source"]
    assert morsel["httponly"] and morsel["samesite"].lower() == "lax"
    return bool(morsel["secure"])


@pytest.mark.parametrize("upstream_host", ["proxy.fixture.invalid", "192.0.2.1:7070"])
def test_cookie_stays_secure_behind_a_proxy_that_talks_http_to_the_server(serve, upstream_host):
    serve(MANUAL)
    response = login(TestClient(app, base_url=DIRECT), PROXY, Host=upstream_host)

    assert response.status_code == 200
    assert is_secure(response)


def test_direct_address_supports_the_whole_session(serve):
    serve(MANUAL)
    # A httpx a böngészőhöz hasonlóan nem küld Secure sütit http:// címre.
    client = TestClient(app, base_url=DIRECT)
    response = login(client, DIRECT)

    assert response.status_code == 200
    assert not is_secure(response)
    assert client.get("/api/me/").json()["username"] == "one"
    assert client.put("/api/me/", headers={"Origin": DIRECT}, json={"torrentSeed": 7}).status_code == 200
    assert client.post("/api/auth/logout", headers={"Origin": DIRECT}).status_code == 200
    assert client.get("/api/me/").json() is None
    assert not client.cookies


def test_admin_locked_out_by_a_wrong_proxy_can_switch_back_to_local_mode(serve, monkeypatch):
    """A kivétel célja: aki tévedésből választotta a proxys módot, ne zárja ki magát a felületről."""
    restarts: list[bool] = []

    async def offline_certificate(self, host_ip):
        return self._generate_self_signed_certificate_fallback(host_ip)

    monkeypatch.setattr(SslService, "get_local_ip_certificate", offline_certificate)
    monkeypatch.setattr(NetworkService, "_schedule_restart", lambda _: restarts.append(True))
    serve(MANUAL)
    client = TestClient(app, base_url=DIRECT)
    login(client, DIRECT)

    response = client.post("/api/network/setup", headers={"Origin": DIRECT}, json={"mode": "local"})

    assert response.status_code == 200
    assert response.json()["appUrl"] == "https://192.0.2.1:7070"
    assert restarts == [True]
    # Helyi módban már TLS fut, ezért a titkosítatlan cím kivétele azonnal megszűnik.
    assert login(client, DIRECT).status_code == 403


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        (DIRECT, "proxy.fixture.invalid"),  # a titkosítatlan oldal nem küldhet kérést a proxy címére
        ("http://192.0.2.1:7071", "192.0.2.1:7071"),
        ("http://192.0.2.9:7070", "192.0.2.9:7070"),
        ("http://proxy.fixture.invalid", "proxy.fixture.invalid"),
        ("http://rebind.fixture.invalid:7070", "rebind.fixture.invalid:7070"),
    ],
)
def test_other_plain_http_origins_are_denied(serve, origin, host):
    serve(MANUAL)
    response = login(TestClient(app, base_url=DIRECT), origin, Host=host)

    assert response.status_code == 403
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("network", [LOCAL, AUTO])
def test_direct_http_is_not_allowed_in_tls_modes(serve, network):
    serve(network)
    assert login(TestClient(app, base_url=DIRECT), DIRECT).status_code == 403


def test_direct_http_is_not_allowed_with_a_proxy_set_in_the_environment(serve, monkeypatch):
    serve(MANUAL)
    monkeypatch.setattr(config, "reverse_proxy_domain", "proxy.fixture.invalid")
    client = TestClient(app, base_url=DIRECT)

    assert login(client, DIRECT).status_code == 403
    assert is_secure(login(client, PROXY))


@pytest.mark.parametrize(
    ("network", "expected"),
    [
        (LOCAL, "https://lh.invalid:7070"),
        ({**LOCAL, "self_signed": True}, "https://192.0.2.1:7070"),
        (AUTO, "https://ah.invalid:7070"),
        (MANUAL, "https://proxy.fixture.invalid"),
    ],
)
def test_startup_url(network, expected):
    settings = TypeAdapter(NetworkSettings).validate_python(network)
    assert startup_url(settings, 7070) == expected
