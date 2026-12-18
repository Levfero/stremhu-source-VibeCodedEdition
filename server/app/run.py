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


def startup_url(network_settings: NetworkSettings, port: int) -> str | None:
    """A felhasználónak kiírt cím a mentett hálózati mód alapján."""
    match network_settings.mode:
        case NetworkModeEnum.LOCAL:
            host = network_settings.ip if network_settings.self_signed else network_settings.host
            return f"https://{host}:{port}"
        case NetworkModeEnum.AUTO:
            return f"https://{network_settings.host}:{port}"
        case NetworkModeEnum.MANUAL:
            # A titkosítást és a szabványos 443-as portot a fordított proxy adja.
            return f"https://{network_settings.host}"
    return None


def start_server():
    is_dev = config.node_env == NodeEnv.DEV

    ensure_default_settings()
    boot_config = ensure_network_settings()

    console = Console()
    network_settings = boot_config.network_settings
    url = startup_url(network_settings, config.port)

    if network_settings.mode == NetworkModeEnum.LOCAL and network_settings.self_signed:
        console.print(
            "\n[bold yellow]⚠️ Hiba történt a helyi elérés beállításánál. A szerver self-signed tanúsítvánnyal érhető el, ami korlátozza a használhatóságát! Ellenőrizd az internetkapcsolatot és indítsd újra a szervert! ⚠️[/]"
        )

    if url is None:
        console.print(
            "\n[bold red]‼️ Ismeretlen hálózati mód; a szerver címe nem ismerhető le.[/]\n"
        )
    else:
        console.print()
        console.print(
            Panel(
                f"🚀 A szerver a [bold cyan underline]{url}[/] címen érhető el! 🚀",
                border_style="bold green",
                expand=False,
            )
        )
        if network_settings.mode == NetworkModeEnum.MANUAL:
            console.print(
                f"A fordított proxy célcíme: [bold]http://<a szerver címe>:{config.port}[/]"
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
