import inspect
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.boot.network import session_https_only
from app.common import database
from app.modules.settings.enums import NetworkConnectionEnum, NetworkModeEnum
from app.modules.settings.models import SettingModel
from app.modules.settings.schemas.internal import (
    NetworkAutoSettings,
    NetworkLocalSettings,
    NetworkManualSettings,
)
from app.run import startup_url


@pytest.fixture
def net_engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'manual_tls.db'}", hide_parameters=True)
    database.Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))
    yield engine
    engine.dispose()


def _set_mode(engine, payload: dict):
    with database.db_session() as db:
        db.add(SettingModel(key="network", value=payload))
        db.commit()


def test_session_https_only_manual_is_false(net_engine):
    _set_mode(net_engine, {"mode": "manual", "host": "h.invalid"})
    assert session_https_only() is False


@pytest.mark.parametrize(
    "payload",
    [
        {
            "mode": "local",
            "host": "lh.invalid",
            "ip": "192.0.2.10",
            "self_signed": False,
            "fullchain": "f",
            "privkey": "p",
            "expires_at": 0,
        },
        {
            "mode": "auto",
            "host": "ah.invalid",
            "token": "",
            "email": "",
            "connection": "local",
            "provider": "p",
            "ip": "192.0.2.11",
            "account_key": "",
            "fullchain": "f",
            "privkey": "p",
            "expires_at": 0,
        },
    ],
)
def test_session_https_only_non_manual_is_true(net_engine, payload):
    _set_mode(net_engine, payload)
    assert session_https_only() is True


def test_session_https_only_fail_safe_when_unreadable(monkeypatch):
    monkeypatch.setattr(
        database,
        "SessionLocal",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("synthetic-db-down")),
    )
    assert session_https_only() is True


def test_startup_url_scheme_and_port_matrix():
    local_normal = NetworkLocalSettings(
        mode=NetworkModeEnum.LOCAL, host="lh.invalid", ip="192.0.2.10", self_signed=False, fullchain="f", privkey="p", expires_at=0
    )
    assert startup_url(local_normal, "/c.pem", 7070) == "https://lh.invalid:7070"

    local_self_signed = NetworkLocalSettings(
        mode=NetworkModeEnum.LOCAL, host="lh.invalid", ip="192.0.2.10", self_signed=True, fullchain="f", privkey="p", expires_at=0
    )
    assert startup_url(local_self_signed, "/c.pem", 7070) == "https://192.0.2.10:7070"

    auto = NetworkAutoSettings(
        mode=NetworkModeEnum.AUTO,
        host="ah.invalid",
        token="",
        email="",
        connection=NetworkConnectionEnum.LOCAL,
        provider="p",
        ip="192.0.2.11",
        account_key="",
        fullchain="f",
        privkey="p",
        expires_at=0,
    )
    assert startup_url(auto, "/c.pem", 7070) == "https://ah.invalid:7070"

    manual = NetworkManualSettings(mode=NetworkModeEnum.MANUAL, host="mh.invalid")
    assert startup_url(manual, None, 7070) == "http://mh.invalid:7070"
    assert startup_url(manual, "/c.pem", 7070) == "https://mh.invalid:7070"

    unknown = NetworkManualSettings(mode=NetworkModeEnum.MANUAL, host="x.invalid")
    cast(Any, unknown).mode = "bogus"  # Pydantic v2 attribute assignment; not revalidated.
    assert startup_url(unknown, None, 7070) is None


def test_start_server_wires_startup_url():
    from app import run as run_module

    assert "startup_url(" in inspect.getsource(run_module.start_server)
