"""A bejelentkezés közbeni „lejárt munkamenet” jelzés nem várhat önmagára, és nem lehet belőle „0 találat”."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.modules.indexer_definitions.exceptions import (
    AuthenticationException,
    IndexerDefinitionException,
)
from app.modules.indexer_definitions.integrations.bithumen import (
    BithumenIndexerDefinition,
)
from app.modules.indexer_definitions.integrations.filelist import (
    FilelistIndexerDefinition,
)
from app.modules.indexer_definitions.integrations.huntorrent import (
    HunTorrentIndexerDefinition,
)
from app.modules.indexer_definitions.integrations.insane import (
    InsaneIndexerDefinition,
)
from app.modules.indexer_definitions.integrations.iptorrents import (
    IptorrentsIndexerDefinition,
)
from app.modules.indexer_definitions.integrations.majomparade import (
    MajomparadeIndexerDefinition,
)
from app.modules.indexer_definitions.integrations.ncore import NcoreIndexerDefinition
from app.modules.indexer_definitions.schemas.internal import IndexerDefinitionLogin

LOGIN_FORM = '<html><form id="loginForm"><input name="username"><input name="csrf_token" value="t"><input name="validator" value="v"></form></html>'
TRACKERS = [
    (BithumenIndexerDefinition, "/login.php"),
    (FilelistIndexerDefinition, "/login.php"),
    (HunTorrentIndexerDefinition, "/login/"),
    (InsaneIndexerDefinition, "/login.php"),
    (IptorrentsIndexerDefinition, "/login.php"),
    (MajomparadeIndexerDefinition, "/login"),
    (NcoreIndexerDefinition, "/login.php"),
]


def build(cls, handler):
    account = SimpleNamespace(username="u", password="p", totp_secret=None, cookies=None)
    adapter = cls(SimpleNamespace(get_credentials=lambda _: account, save_cookies=lambda *_: None))
    adapter._client._transport = httpx.MockTransport(handler)
    adapter._client._mounts = {}
    return adapter


@pytest.mark.anyio
@pytest.mark.parametrize(("cls", "login_page"), TRACKERS)
async def test_rejected_login_fails_quickly_and_the_tracker_recovers(cls, login_page):
    rejecting = True

    def handler(request: httpx.Request) -> httpx.Response:
        if rejecting:
            if request.url.path == login_page and request.method == "GET":
                return httpx.Response(200, text=LOGIN_FORM)
            return httpx.Response(302, headers={"location": login_page})
        return httpx.Response(200, text="<html></html>")

    adapter = build(cls, handler)
    try:
        for _ in range(2):
            with pytest.raises(IndexerDefinitionException):
                await asyncio.wait_for(adapter.find_hit_and_run_ids(), 2)
        rejecting = False
        response = await asyncio.wait_for(adapter._client.get("/"), 2)
        assert response.status_code == 200
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_filelist_login_reads_its_form_and_signs_in():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(f"{request.method} {request.url.path}")
        if request.url.path == "/login.php":
            return httpx.Response(200, text=LOGIN_FORM)
        if request.url.path == "/takelogin.php":
            return httpx.Response(302, headers={"location": "/my.php", "set-cookie": "uid=1"})
        return httpx.Response(200, text="<html></html>")

    adapter = build(FilelistIndexerDefinition, handler)
    try:
        await asyncio.wait_for(adapter.login(IndexerDefinitionLogin(username="u", password="p")), 2)
        assert requests == ["GET /login.php", "POST /takelogin.php", "GET /my.php"]
        assert adapter.cookies == {"uid": "1"}
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_login_page_after_a_successful_relogin_is_an_error_not_an_empty_result():
    logins = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal logins
        if request.url.path == "/takelogin.php":
            logins += 1
            return httpx.Response(302, headers={"location": "/"})
        if request.url.path in ("/", "/login.php"):
            return httpx.Response(200, text=LOGIN_FORM)
        return httpx.Response(302, headers={"location": "/login.php"})

    adapter = build(BithumenIndexerDefinition, handler)
    try:
        with pytest.raises(AuthenticationException):
            await asyncio.wait_for(adapter._client.get("/browse.php"), 2)
        assert logins == 1
    finally:
        await adapter.close()
