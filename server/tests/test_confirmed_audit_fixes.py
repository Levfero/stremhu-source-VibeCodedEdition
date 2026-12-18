"""A 2026-12-18-i átvizsgálás igazolt hibáinak regressziós tesztjei."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, insert
from sqlalchemy.orm import Session

from app.common.constants import PRIO_0
from app.common.database import Base
from app.modules.indexer_accounts.models import IndexerAccountModel
from app.modules.indexer_accounts.repository import IndexerAccountsRepository
from app.modules.indexer_accounts.schemas import IndexerAccountUpdate
from app.modules.indexer_accounts.service import IndexerAccountsService
from app.modules.indexer_definitions.integrations.bithumen import (
    BithumenIndexerDefinition,
)
from app.modules.indexer_definitions.models import IndexerDefinitionModel
from app.modules.indexer_definitions.schemas.internal import (
    IndexerDefinitionLoginPayload,
)
from app.modules.indexers.service import IndexersService
from app.modules.preferences.models import PreferenceModel
from app.modules.roles.models import RoleModel
from app.modules.stremio.utils import parse_extra
from app.modules.torrent_files.models import TorrentFileModel
from app.modules.torrent_streams.utils.series_parser import SeriesParser
from app.modules.torrents.models import TorrentModel
from app.modules.torrents.repository import TorrentRepository
from app.modules.torrents.schemas.internal import TorrentUpdate
from app.modules.torrents.service import TorrentsService
from app.modules.users.models import UserModel
from app.modules.users.repository import UsersRepository
from app.modules.users.schemas.internal import UserCreate, UserUpdate
from app.modules.users.service import UsersService

NOW = datetime(2026, 12, 18, tzinfo=UTC)
RUNNING, MISSING, CUSTOM = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([RoleModel(id="admin", name="A"), RoleModel(id="user", name="U")])
        session.add(PreferenceModel(id="resolution", name="R", description="R", allow_best_torrent_grouping=True))
        session.flush()
        session.add(UserModel(id="anna", username="anna", role_id="admin"))
        session.commit()
        yield session
    engine.dispose()


# --- Indexer: teljes letöltés átállítása ---


@pytest.fixture
def indexer(db):
    """Valódi indexer- és torrentszolgáltatás; csak a letöltőmotor és a definíció helyettesített."""
    db.add(IndexerDefinitionModel(id="x", name="X", url="https://x.invalid", details_path="/d"))
    db.flush()
    db.add(IndexerAccountModel(indexer_id="x", username="u", password="p", download_full_torrent=True))
    db.flush()
    rows = [(MISSING, "1", True), (RUNNING, "2", True), (CUSTOM, "3", False)]
    db.execute(
        insert(TorrentFileModel),
        [
            {"indexer_id": "x", "torrent_id": id, "info_hash": h, "torrent_bytes": b"x", "last_used_at": NOW, "created_at": NOW}
            for h, id, _ in rows
        ],
    )
    db.add_all(TorrentModel(info_hash=h, indexer_id="x", torrent_id=id, full_download=full) for h, id, full in rows)
    db.commit()

    running = Mock()
    relay = Mock()
    relay.get_torrent_or_raise.side_effect = HTTPException(404)
    definitions = Mock()
    definitions.get_by_id.return_value = SimpleNamespace(name="X", requires_full_download=False)
    accounts = IndexerAccountsService(IndexerAccountsRepository(db), Mock())
    torrents = TorrentsService(TorrentRepository(db), Mock(), accounts, definitions, relay)
    relay._torrents = {torrents.parse_info_hash(RUNNING): running}
    service = IndexersService(definitions, accounts, torrents, Mock())

    def stored():
        db.expire_all()
        return {t.info_hash: t.full_download for t in db.query(TorrentModel)}

    return SimpleNamespace(service=service, running=running, stored=stored, torrents=torrents)


@pytest.mark.anyio
async def test_turning_full_download_off_reaches_existing_torrents(indexer):
    account = await indexer.service.update("x", IndexerAccountUpdate(download_full_torrent=False))

    assert account.download_full_torrent is False
    # A letöltőmotorból hiányzó torrent sem akasztja meg a többit.
    assert indexer.stored() == {RUNNING: False, MISSING: False, CUSTOM: False}
    indexer.running.update_default_priority.assert_called_once_with(PRIO_0)


@pytest.mark.anyio
async def test_saving_an_unchanged_value_keeps_individual_torrent_settings(indexer):
    account = await indexer.service.update(
        "x", IndexerAccountUpdate(download_full_torrent=True, keep_seed_seconds=60)
    )

    assert account.keep_seed_seconds == 60
    assert indexer.stored() == {RUNNING: True, MISSING: True, CUSTOM: False}
    indexer.running.update_default_priority.assert_not_called()


def test_single_torrent_update_still_reports_a_missing_torrent(indexer):
    with pytest.raises(HTTPException) as error:
        indexer.torrents.update(MISSING, TorrentUpdate(full_download=False))
    assert error.value.status_code == 404


# --- BitHUmen: fiókváltás ---


@pytest.mark.anyio
async def test_bithumen_hit_and_run_list_follows_the_logged_in_account():
    session = {"id": "111"}
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/hitnrun.php":
            requested.append(request.url.params["id"])
            return httpx.Response(200, text="<html></html>")
        return httpx.Response(200, text=f'<div id="status"><a href="/userdetails.php?id={session["id"]}">x</a></div>')

    adapter = BithumenIndexerDefinition(None)
    await adapter._client.aclose()
    adapter._client = httpx.AsyncClient(  # type: ignore[assignment]
        transport=httpx.MockTransport(handler), base_url=adapter.url
    )
    try:
        await adapter._fetch_hit_and_run_ids()
        await adapter._fetch_hit_and_run_ids()
        session["id"] = "222"
        await adapter._login(IndexerDefinitionLoginPayload(username="masik", password="p"))
        await adapter._fetch_hit_and_run_ids()
    finally:
        await adapter._client.aclose()

    assert requested == ["111", "111", "222"]


# --- Névelemző és katalógusparaméter ---


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Sorozat.1999-2000.S01.1080p", ([1], [])),
        ("Show 1999-2000 1080p", ([], [])),
        ("Film (2019 – 2020) BluRay", ([], [])),
        ("Sorozat 1999-2000 S01E05", ([1], [5])),
        ("Show 2019-2020 - 07 [1080p]", ([], [7])),
        ("One Piece 890-895.mkv", ([], [890, 891, 892, 893, 894, 895])),
        ("One Piece 1089-1091", ([], [1089, 1090, 1091])),
    ],
)
def test_year_range_is_not_an_episode_range(name, expected):
    assert SeriesParser(name).parse() == expected


def test_catalog_skip_must_be_a_number():
    assert parse_extra("search=a&skip=20").skip == 20
    with pytest.raises(HTTPException) as error:
        parse_extra("skip=abc")
    assert error.value.status_code == 400


# --- Felhasználók ---


@pytest.fixture
def users(db):
    preferences = Mock()
    preferences.find_by_id.side_effect = lambda id: (
        SimpleNamespace(allow_best_torrent_grouping=id == "resolution") if id != "nincs" else None
    )
    return UsersService(UsersRepository(db), Mock(), Mock(), preferences)


def test_create_keeps_every_requested_setting(users):
    user = users.create(
        UserCreate(
            username="bela",
            smart_filter_grouping_preference_id="resolution",
            smart_filter_limit=5,
            enable_fallback_subtitles=True,
            max_concurrent_streams=2,
        )
    )

    assert user.smart_filter_grouping_preference_id == "resolution"
    assert user.smart_filter_limit == 5
    assert user.enable_fallback_subtitles is True
    assert user.max_concurrent_streams == 2


def test_own_username_can_be_sent_back_but_a_taken_one_cannot(users):
    users.create(UserCreate(username="bela"))

    assert users.update("anna", UserUpdate(username="anna")).username == "anna"
    with pytest.raises(HTTPException) as error:
        users.update("anna", UserUpdate(username="bela"))
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        UserUpdate(role_id=None),
        UserUpdate(role_id="nincs-ilyen"),
        UserUpdate(username=None),
        UserUpdate(enable_smart_filter=None),
    ],
)
def test_invalid_update_is_rejected_before_the_database(users, payload):
    with pytest.raises(HTTPException) as error:
        users.update("anna", payload)
    assert error.value.status_code == 400


@pytest.mark.parametrize("preference_id", ["nincs", "language"])
def test_create_validates_role_and_grouping_preference(users, preference_id):
    with pytest.raises(HTTPException) as error:
        users.create(UserCreate(username="bela", smart_filter_grouping_preference_id=preference_id))
    assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        users.create(UserCreate(username="bela", password="p", role_id="nincs-ilyen"))
    assert error.value.status_code == 400


def test_last_admin_keeps_the_role(users):
    with pytest.raises(HTTPException) as error:
        users.update("anna", UserUpdate(role_id="user"))
    assert error.value.status_code == 400

    users.create(UserCreate(username="bela", password="p", role_id="admin"))
    assert users.update("anna", UserUpdate(role_id="user")).role_id == "user"


def test_nullable_fields_can_still_be_cleared(users):
    users.update("anna", UserUpdate(torrent_seed=3, max_concurrent_streams=2))
    user = users.update("anna", UserUpdate(torrent_seed=None, max_concurrent_streams=None))
    assert (user.torrent_seed, user.max_concurrent_streams) == (None, None)
