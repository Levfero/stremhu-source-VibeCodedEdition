import logging

from hypercorn.config import Config
from hypercorn.run import run
from rich.console import Console
from rich.panel import Panel

from app.boot.network import ensure_network_settings
from app.boot.settings import ensure_default_settings
from app.boot.setup import run_migrations, setup_directories
from app.common.log_safety import SAFE_ACCESS_LOG_FORMAT
from app.common.logger import setup_logger
from app.config import NodeEnv, config
from app.modules.settings.enums import NetworkModeEnum
from app.modules.settings.schemas.internal import NetworkSettings

setup_logger()


def startup_url(network_settings: NetworkSettings, cert_path: str | None, port: int) -> str | None:
    """Helyesek a konzolon megjelenített URL-t a hálózati mód és a tanúsítvány jelenléte alapján."""
    if network_settings.mode is NetworkModeEnum.LOCAL:
        host = network_settings.ip if network_settings.self_signed else network_settings.host
        return f"https://{host}:{port}"
    if network_settings.mode is NetworkModeEnum.AUTO:
        return f"https://{network_settings.host}:{port}"
    if network_settings.mode is NetworkModeEnum.MANUAL:
        protocol = "https" if cert_path is not None else "http"
        return f"{protocol}://{network_settings.host}:{port}"
    return None


def start_server():
    is_dev = config.node_env == NodeEnv.DEV

    ensure_default_settings()
    boot_config = ensure_network_settings()

    console = Console()

    url = startup_url(boot_config.network_settings, boot_config.cert_path, config.port)

    if url is None:
        console.print("\n[bold red]‼️ Ismeretlen hálózati mód; a szerver címe nem ismerhető le.[/]\n")
    else:
        # Helyi elérésnél a self-signed tanúsítvány figyelmeztetése az URL kiírása előtt.
        if (
            boot_config.network_settings.mode == NetworkModeEnum.LOCAL
            and boot_config.network_settings.self_signed
        ):
            console.print(
                "\n[bold yellow]⚠️ Hiba történt a helyi elérés beállításánál. A szerver self-signed tanúsítvánnyal érhető el, ami korlátozza a használhatóságát! Ellenőrizd az internetkapcsolatot és indítsd újra a szervert! ⚠️[/]"
            )
        console.print()
        console.print(
            Panel(
                f"🚀 A szerver a [bold cyan underline]{url}[/] címen érhető el! 🚀",
                border_style="bold green",
                expand=False,
            )
        )
        console.print()

    hypercorn_config = Config()
    hypercorn_config.application_path = "app.main:app"
    hypercorn_config.bind = [f"0.0.0.0:{config.port}"]
    hypercorn_config.use_reloader = is_dev

    hypercorn_config.certfile = boot_config.cert_path
    hypercorn_config.keyfile = boot_config.key_path
    hypercorn_config.access_log_format = SAFE_ACCESS_LOG_FORMAT
    hypercorn_config.accesslog = logging.getLogger("hypercorn.access")
    hypercorn_config.errorlog = logging.getLogger("hypercorn.error")

    run(hypercorn_config)


if __name__ == "__main__":
    setup_directories()
    run_migrations()
    start_server()
