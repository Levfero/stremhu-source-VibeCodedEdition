"""A VPN-beállítássor mentése: atomikus összefésülés és kulcsrotáció a friss listán."""

import contextlib
import threading
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.common import database
from app.common.database import Base
from app.modules.settings.schemas.internal import (
    VpnConfigMetadata,
    VpnSettings,
    VpnSettingsUpdate,
    VpnStoredConfig,
)
from app.modules.vpn import dependencies


def _stored(config_id: str, envelope: str) -> VpnStoredConfig:
    return VpnStoredConfig(
        id=config_id,
        name=config_id,
        encrypted_config=envelope,
        metadata=VpnConfigMetadata(
            addresses=["10.2.0.2/32"],
            dns=["10.2.0.1"],
            endpoint=f"192.0.2.{len(config_id)}:51820",
            peer_public_key="peer",
            client_public_key_fingerprint=config_id,
        ),
    )


def test_key_rotation_replaces_only_the_envelope_on_the_current_list(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'vpn.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, autoflush=False))
    try:
        dependencies._save_vpn_settings(VpnSettingsUpdate(configs=[_stored("a", "v1:old")], active_config_id="a"))
        # A kezelő régebbi pillanatképből rotál, közben az admin feltöltött egy második konfigurációt.
        dependencies._save_vpn_settings(VpnSettingsUpdate(configs=[_stored("a", "v1:old"), _stored("b", "v1:b")]))
        dependencies._save_vpn_settings(VpnSettingsUpdate(reencrypted={"a": "v1:new"}))

        settings = dependencies._load_vpn_settings()
        assert [(stored.id, stored.encrypted_config) for stored in settings.configs] == [
            ("a", "v1:new"),
            ("b", "v1:b"),
        ]
        assert settings.active_config_id == "a"
        # A régi (egykonfigos) mezőkben is az új boríték van.
        assert settings.storage_dump()["encrypted_config"] == "v1:new"
    finally:
        engine.dispose()


def test_vpn_settings_saves_do_not_interleave(monkeypatch):
    active = 0
    peak = 0
    guard = threading.Lock()

    class SlowSettings:
        def save_vpn(self, update: VpnSettingsUpdate) -> VpnSettings:
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with guard:
                active -= 1
            return VpnSettings()

    monkeypatch.setattr(dependencies, "db_session", contextlib.nullcontext)
    monkeypatch.setattr(dependencies, "create_settings_service", lambda _db: SlowSettings())
    threads = [
        threading.Thread(target=dependencies._save_vpn_settings, args=(VpnSettingsUpdate(active_config_id=str(index)),))
        for index in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak == 1
