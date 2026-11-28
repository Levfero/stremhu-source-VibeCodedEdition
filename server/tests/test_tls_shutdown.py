"""A TLS-kapcsolat lezárása nem várhat 30 s-ot egy tétlen (nem olvasó) kliensre."""

import asyncio
import datetime
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.common.tls_shutdown import (
    _quiet_after_tls_timeout,
    install_tls_shutdown_timeout,
)

pytestmark = pytest.mark.anyio


def _self_signed(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return cert_path, key_path


async def test_closing_a_tls_connection_does_not_wait_for_an_idle_client(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "start_server", asyncio.start_server)
    install_tls_shutdown_timeout(0.5)
    cert_path, key_path = _self_signed(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)
    closed = asyncio.Event()
    unhandled: list[dict] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unhandled.append(context))

    async def handle(reader, writer):
        # Mint a Hypercorn `_close()`-a leálláskor: lezárja a tétlen kapcsolatot, és a
        # `wait_closed()` időkorlát miatti TimeoutError-ját nem fogja el.
        try:
            writer.close()
            await writer.wait_closed()
        finally:
            closed.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=server_context)
    port = server.sockets[0].getsockname()[1]
    release = threading.Event()

    def idle_client():
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port)) as raw, context.wrap_socket(raw):
            release.wait(40)  # a kézfogás után nem olvas, így a close_notify-ra sem válaszol

    client = threading.Thread(target=idle_client, daemon=True)
    client.start()
    try:
        loop = asyncio.get_running_loop()
        started = loop.time()
        await asyncio.wait_for(closed.wait(), 10)
        server.close()
        await asyncio.wait_for(server.wait_closed(), 10)
        assert loop.time() - started < 5
        await asyncio.sleep(0.1)
        # Az időkorlát utáni TimeoutError nem kerül a naplóba "Unhandled exception"-ként.
        assert unhandled == []
    finally:
        release.set()
        client.join(5)


async def test_a_timeout_on_an_open_connection_is_not_hidden():
    class Writer:
        def __init__(self, closing: bool):
            self.closing = closing

        def is_closing(self) -> bool:
            return self.closing

    async def times_out(reader, writer):
        raise TimeoutError

    guarded = _quiet_after_tls_timeout(times_out)
    await guarded(None, Writer(closing=True))
    with pytest.raises(TimeoutError):
        await guarded(None, Writer(closing=False))


async def test_only_tls_servers_get_the_default_and_an_explicit_value_wins(monkeypatch):
    calls = []

    async def fake_start_server(*args, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(asyncio, "start_server", fake_start_server)
    install_tls_shutdown_timeout(2.0)
    install_tls_shutdown_timeout(1.5)  # ismételt telepítés nem csomagol kétszer
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    await asyncio.start_server(lambda r, w: None, ssl=context)
    await asyncio.start_server(lambda r, w: None)
    await asyncio.start_server(lambda r, w: None, ssl=context, ssl_shutdown_timeout=9.0)
    assert calls == [
        {"ssl": context, "ssl_shutdown_timeout": 1.5},
        {},
        {"ssl": context, "ssl_shutdown_timeout": 9.0},
    ]
