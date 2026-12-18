import asyncio
from pathlib import Path

from app.boot.schemas import BootNetworkConfig
from app.common.database import db_session
from app.config import config
from app.modules.network.dependencies import create_network_service
from app.modules.settings.dependencies import create_settings_service
from app.modules.settings.enums import (
    NetworkModeEnum,
)
from app.modules.settings.schemas.internal import NetworkSettings


def get_network_settings() -> NetworkSettings:
    """Kiolvassa a hálózati beállításokat az adatbázisból."""
    try:
        with db_session() as db:
            settings_service = create_settings_service(db)
            network_settings = settings_service.get_network()
            return network_settings
    except Exception as e:
        print(
            f"[FIGYELEM] Nem sikerült beolvasni a hálózati beállításokat az adatbázisból: {e}"
        )
        raise ValueError("Hálózati beállítások nem léteznek az adatbázisban.")


def session_https_only() -> bool:
    """A SessionMiddleware https_only kapcsolója: TLS akkor bekapcsolva, ha nem MANUAL mód van mentve.

    A MANUAL mód nem ír tanúsítványt le (lásd ensure_network_settings), így itt sima HTTP fut és a
    Secure cookie-t a böngésző nem küldené vissza. Ha a mód nem olvasható (nincs sor / hiba), a
    biztonságos alapértelmezést (True) adjuk.
    """
    try:
        with db_session() as db:
            settings_service = create_settings_service(db)
            network_settings = settings_service.get_network()
        return network_settings.mode != NetworkModeEnum.MANUAL
    except Exception as e:
        print(f"[FIGYELEM] Nem sikerült beolvasni a hálózati módot a session https_only döntéshez: {e}")
        return True


def write_certs_to_disk(fullchain: str, privkey: str) -> tuple[Path, Path]:
    """Lementi a tanúsítványokat a system/certs könyvtárba, és visszaadja a fájlok elérési útját."""

    cert_path = config.certificates_dir / "fullchain.pem"
    key_path = config.certificates_dir / "privkey.pem"

    cert_path.write_text(fullchain, encoding="utf-8")
    key_path.write_text(privkey, encoding="utf-8")

    return cert_path, key_path


def _ensure_db_network_settings(host_ip: str) -> NetworkSettings:
    with db_session() as db:
        settings_service = create_settings_service(db)
        network_service = create_network_service(db)
        network_settings = settings_service.find_network()

        if network_settings and network_settings.mode != NetworkModeEnum.LOCAL:
            return network_settings

        local_settings, _ = asyncio.run(network_service.setup_local())
        settings_service.save_network(local_settings)

        return local_settings


def ensure_network_settings() -> BootNetworkConfig:
    network_settings = _ensure_db_network_settings(config.host_ip)

    cert_path_str: str | None = None
    key_path_str: str | None = None

    if network_settings.mode != NetworkModeEnum.MANUAL:
        cert_path, key_path = write_certs_to_disk(
            fullchain=network_settings.fullchain,
            privkey=network_settings.privkey,
        )

        cert_path_str = str(cert_path)
        key_path_str = str(key_path)

    return BootNetworkConfig(
        network_settings=network_settings,
        cert_path=cert_path_str,
        key_path=key_path_str,
    )
