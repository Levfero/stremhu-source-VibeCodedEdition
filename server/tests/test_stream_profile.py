"""A streamlista DB-bemenete (StreamProfile): a megosztott lekérés nem függ a kezdeményező kérés
Sessionjétől (PA06), és a beolvasás nem elemenkénti lusta betöltés (PA05)."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

import app.modules.stremio.service as stremio_service_module
import app.modules.torrent_streams.dependencies as torrent_streams_dependencies
from app.common import database
from app.common.database import Base
from app.config import config
from app.modules.attribute_exclusions.models import AttributeExclusionModel
from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES
from app.modules.preference_definitions.models import (
    PreferenceDefinitionAttributeModel,
    PreferenceDefinitionModel,
)
from app.modules.preferences.dependencies import create_preferences_service
from app.modules.preferences.seeds import DEFAULT_PREFERENCES
from app.modules.roles.models import RoleModel
from app.modules.stremio.router import router as stremio_router
from app.modules.stremio.schemas import ImdbStreamId, StremioStream
from app.modules.stremio.service import StremioService, invalidate_stream_cache
from app.modules.torrent_streams.profile import StreamProfile
from app.modules.torrent_streams.service import TorrentStreamsService
from app.modules.user_preference_definitions.models import UserPreferenceDefinitionModel
from app.modules.users.models import UserModel
from tests.helpers import create_torrent_source

API_KEY = "fixture-profile-key"
USER_ID = "profile-user"
# A fixture-streameket nem érinti (nem CAM-forrás), így a lista nem ürül ki
EXCLUDED_ATTRIBUTE = "cam"


def _seed(engine, preference_count: int) -> None:
    with Session(engine) as db:
        for preference in DEFAULT_PREFERENCES:
            db.merge(preference)
        for attribute in DEFAULT_ATTRIBUTES:
            db.merge(attribute)
        db.add(RoleModel(id="user", name="Fixture user"))
        db.flush()
        db.add(UserModel(id=USER_ID, username="profile", api_key=API_KEY, role_id="user"))
        db.flush()
        ordered = [p for p in DEFAULT_PREFERENCES if any(a.preference_id == p.id for a in DEFAULT_ATTRIBUTES)]
        assert len(ordered) >= preference_count
        for order, preference in enumerate(ordered[:preference_count]):
            definition = PreferenceDefinitionModel(preference_id=preference.id)
            db.add(definition)
            db.flush()
            attributes = [a for a in DEFAULT_ATTRIBUTES if a.preference_id == preference.id]
            # Fordított sorrend: a rangsor a felhasználó sorrendjét kövesse, ne a seedét
            for attribute_order, attribute in enumerate(reversed(attributes)):
                db.add(
                    PreferenceDefinitionAttributeModel(
                        definition_id=definition.id, attribute_id=attribute.id, order=attribute_order
                    )
                )
            db.add(UserPreferenceDefinitionModel(user_id=USER_ID, definition_id=definition.id, order=order))
        db.add(AttributeExclusionModel(user_id=USER_ID, attribute_id=EXCLUDED_ATTRIBUTE))
        db.commit()


@pytest.fixture
def profile_engine(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'profile.db'}",
        connect_args={"check_same_thread": False},
        hide_parameters=True,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, autoflush=False))
    # Az app URL a környezetből jön, így nem kell hálózati beállítássor
    monkeypatch.setattr(config, "reverse_proxy_domain", "fixture.invalid")
    try:
        yield engine
    finally:
        engine.dispose()


def _streams_service(db: Session) -> TorrentStreamsService:
    from app.modules.settings.dependencies import create_settings_service

    return TorrentStreamsService(
        db=db,
        torrent_source_provider_service=cast(Any, Mock()),
        torrents_service=cast(Any, Mock()),
        settings_service=create_settings_service(db),
        preferences_service=create_preferences_service(db),
    )


def _read_with_statement_count(engine, user_id: str) -> tuple[StreamProfile, int]:
    with Session(engine) as db:
        user = db.get(UserModel, user_id)
        assert user is not None
        statements = 0

        def count(*_args, **_kwargs):
            nonlocal statements
            statements += 1

        event.listen(engine, "before_cursor_execute", count)
        try:
            profile = _streams_service(db).read_stream_profile(user)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return profile, statements


@pytest.mark.parametrize("preference_count", [1, 9])
def test_profile_read_is_constant_and_matches_the_lazily_loaded_user(profile_engine, preference_count):
    _seed(profile_engine, preference_count)

    profile, statements = _read_with_statement_count(profile_engine, USER_ID)

    # Felhasználó + kizárások + preferenciadefiníciók 3 szinten + preferencialista: a
    # preferenciák számától független (korábban 1 + 2 × preferencia lusta betöltés).
    assert statements == 6
    with Session(profile_engine) as db:
        lazy_user = db.get(UserModel, USER_ID)
        expected = StreamProfile.from_user(
            lazy_user,
            app_url="https://fixture.invalid",
            preferences=create_preferences_service(db).get_list(),
        )
    assert profile == expected
    assert len(profile.preference_ranks) == preference_count
    assert profile.excluded_attribute_ids == {EXCLUDED_ATTRIBUTE}


class _GatedProvider:
    def __init__(self, sources):
        self.sources = sources
        self.searching = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def find_by_imdb_id(self, imdb_id, allow_stale=True):
        self.calls += 1
        self.searching.set()
        await self.release.wait()
        return list(self.sources), []

    async def find_by_query(self, query):
        return [], []


class _NoTvdb:
    async def get_episode_mappings(self, imdb_id, season, episode):
        return [], []

    async def get_alternate_imdb_ids(self, imdb_id, is_series, allow_dynamic_search):
        return None

    async def get_title_by_imdb(self, imdb_id, is_series):
        return None


@pytest.mark.anyio
async def test_request_joining_a_cancelled_initiators_search_still_gets_the_streams(profile_engine, monkeypatch):
    """A kliens megszakítja a kérést tracker-keresés közben, majd ugyanaz a felhasználó újra
    kéri: az új kérés a még futó közös lekéréshez csatlakozik. A kezdeményező kérés Sessionjét
    ekkor már visszagörgette és bezárta a FastAPI-lezárás, a közös lekérésnek mégis sikerülnie kell.
    """
    _seed(profile_engine, 3)
    invalidate_stream_cache()
    files = [f"Show.Name.S02E{e:02d}.1080p.WEB-DL.HUN.mkv" for e in range(1, 4)]
    sources = [
        create_torrent_source("ncore", "nCore", f"t{i}", f"Show.Name.S02.1080p.WEB-DL.HUN-G{i}", files=files, seeders=10 + i)
        for i in range(5)
    ]
    provider = _GatedProvider(sources)
    monkeypatch.setattr(torrent_streams_dependencies, "create_torrent_source_provider_service", lambda: provider)
    monkeypatch.setattr(
        torrent_streams_dependencies,
        "create_torrents_service",
        lambda db: SimpleNamespace(is_file_downloaded=lambda **_: False),
    )
    monkeypatch.setattr(torrent_streams_dependencies, "get_indexer_definitions_service", lambda: None)
    monkeypatch.setattr(stremio_service_module, "tvdb_resolver", _NoTvdb())

    shared = stremio_service_module._stream_singleflight
    joined = asyncio.Event()
    original_run = shared.run

    async def observed_run(key, coro_fn, admission=None):
        if shared.is_running(key):
            joined.set()
        return await original_run(key, coro_fn, admission)

    monkeypatch.setattr(shared, "run", observed_run)

    app = FastAPI()
    app.include_router(stremio_router)
    url = f"/{API_KEY}/stremio/stream/series/tt0000001:2:2.json"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        initiator = asyncio.create_task(client.get(url))
        await asyncio.wait_for(provider.searching.wait(), 5)
        initiator.cancel()
        with pytest.raises(asyncio.CancelledError):
            await initiator

        joiner = asyncio.create_task(client.get(url))
        try:
            await asyncio.wait_for(joined.wait(), 5)
        finally:
            provider.release.set()
        response = await asyncio.wait_for(joiner, 5)

    invalidate_stream_cache()
    assert response.status_code == 200
    streams = response.json()["streams"]
    assert len(streams) == len(sources)
    assert all(stream["url"].startswith(f"https://fixture.invalid/api/{API_KEY}/stream/") for stream in streams)
    assert provider.calls == 1


@pytest.mark.anyio
async def test_joining_request_does_not_read_the_profile_again():
    invalidate_stream_cache()
    release = asyncio.Event()
    reads: list[str] = []

    def read_stream_profile(user):
        reads.append(user.id)
        from tests.helpers import stream_profile

        return stream_profile(user)

    service = StremioService(cast(Any, SimpleNamespace(read_stream_profile=read_stream_profile)), cast(Any, Mock()))
    fetches = 0

    async def fetch(profile, parsed_id):
        nonlocal fetches
        fetches += 1
        await release.wait()
        return [StremioStream(name="shared", description="", url="https://fixture.invalid/x")]

    service._get_streams_uncached = fetch
    user = UserModel(id="joiner-user", username="joiner", api_key="fixture-key")
    identity = ImdbStreamId(imdb_id="tt0000002")
    first = asyncio.create_task(service.get_streams(user, identity))
    while fetches == 0:
        await asyncio.sleep(0.001)
    second = asyncio.create_task(service.get_streams(user, identity))
    await asyncio.sleep(0.01)
    release.set()
    try:
        assert [s.name for s in await first] == ["shared"]
        assert [s.name for s in await second] == ["shared"]
    finally:
        invalidate_stream_cache()
    assert reads == ["joiner-user"]
    assert fetches == 1
