"""A 2026-12-18-i átvizsgálás maradék, igazolt hibáinak regressziós tesztjei."""

import asyncio
import stat
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.boot.network import write_certs_to_disk
from app.common.database import Base
from app.config import config
from app.modules.attribute_exclusions.repository import AttributeExclusionsRepository
from app.modules.attribute_exclusions.schemas.internal import AttributeExclusionCreate
from app.modules.attribute_exclusions.service import AttributeExclusionsService
from app.modules.indexer_definitions.models import IndexerDefinitionModel
from app.modules.media_attributes.models import MediaAttributeModel
from app.modules.playbacks.service import PlaybacksService
from app.modules.roles.models import RoleModel
from app.modules.stream import router as stream_router
from app.modules.stream.schemas import StreamToken
from app.modules.stream.service import parse_range_header
from app.modules.stremio.tvdb_resolver import TvdbResolver
from app.modules.users.models import UserModel


@pytest.mark.anyio
@pytest.mark.parametrize("limit", [1, 2, None])
async def test_simultaneous_starts_respect_the_playback_limit(monkeypatch, limit):
    active: list[SimpleNamespace] = []
    removed: list[str] = []
    user = UserModel(id="u", username="u", max_concurrent_streams=limit)

    async def open_stream(**kwargs):
        active.append(SimpleNamespace(user_id=kwargs["user_id"], playback_id=kwargs["playback_id"]))

        async def body():
            yield b"x"

        return body()

    async def prepare(**kwargs):
        await asyncio.sleep(0.01)  # mindkét kérés az első ellenőrzés után jár
        file = Mock(size=1, stream=open_stream)
        file.name = "video.mkv"
        return parse_range_header(1, None), file

    @contextmanager
    def no_db():
        yield None

    relay = SimpleNamespace(get_active_streams=lambda: list(active))
    service = Mock(prepare_for_stream=prepare, save_playback_history=AsyncMock())
    monkeypatch.setattr(stream_router, "isolated_db_session", no_db)
    monkeypatch.setattr(stream_router, "create_auth_service", lambda _: Mock(verify_api_key=Mock(return_value=user)))
    monkeypatch.setattr(stream_router, "create_stream_service", lambda _: service)
    monkeypatch.setattr(stream_router, "create_playback_histories_service", lambda _: None)
    monkeypatch.setattr(stream_router, "get_relay_service", lambda: relay)
    monkeypatch.setattr(stream_router, "create_playbacks_service", lambda **_: PlaybacksService(relay, None))  # type: ignore[arg-type]
    monkeypatch.setattr(stream_router, "record_active_playback", lambda **kwargs: kwargs["torrent_id"])
    monkeypatch.setattr(stream_router, "remove_active_playback_if_matches", lambda *args: removed.append(args[2]))

    def play(id: str):
        token = StreamToken(indexer_id="i", torrent_id=id, file_index=0, playback_id=id)
        request = Mock(headers={}, client=None, method="GET")
        return stream_router.stream(request=request, api_key="k", stream_token=token, range_header=None)

    results = await asyncio.gather(play("a"), play("b"), return_exceptions=True)
    rejected = [r for r in results if isinstance(r, HTTPException)]

    assert len(active) == (1 if limit == 1 else 2)
    assert [r.status_code for r in rejected] == ([403] if limit == 1 else [])
    # Az elutasított indítás nem maradhat aktívként megjelölve.
    assert len(removed) == len(rejected)


@pytest.mark.anyio
async def test_tvmaze_search_keeps_special_characters_of_the_title():
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tvmaze.com":
            queries.append(request.url.params["q"])
            return httpx.Response(404)
        return httpx.Response(200, json={"data": {"attributes": {"canonicalTitle": "Love & Peace #2", "titles": {}}}})

    resolver = TvdbResolver()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver._get_client = lambda: client  # type: ignore[method-assign]
        await resolver._resolve_from_kitsu_tvmaze("1", 1)

    assert queries == ["Love & Peace #2"]


def test_only_existing_media_attributes_can_be_excluded(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'exclusions.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([RoleModel(id="user", name="U"), MediaAttributeModel(id="hun", name="Magyar")])
        db.add(IndexerDefinitionModel(id="ncore", name="nCore", url="https://x.invalid", details_path="/d"))
        db.flush()
        db.add(UserModel(id="u", username="u"))
        db.commit()
        service = AttributeExclusionsService(AttributeExclusionsRepository(db))

        for attribute_id in ["ncore", "nincs"]:
            with pytest.raises(HTTPException) as error:
                service.create(AttributeExclusionCreate(user_id="u", attribute_id=attribute_id))
            assert error.value.status_code == 400
        assert service.create(AttributeExclusionCreate(user_id="u", attribute_id="hun")).attribute_id == "hun"
    engine.dispose()


def test_private_key_is_readable_only_by_its_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(type(config), "certificates_dir", property(lambda _: tmp_path))
    (tmp_path / "privkey.pem").write_text("régi", encoding="utf-8")
    (tmp_path / "privkey.pem").chmod(0o644)

    _, key_path = write_certs_to_disk("cert", "key")

    assert key_path.read_text(encoding="utf-8") == "key"
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
