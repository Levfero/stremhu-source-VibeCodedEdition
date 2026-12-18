"""Néma hibák a stream modulban: üres feliratkonverzió és régi felépítésű token."""

import logging
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.stream import router as stream_router
from app.modules.stream.schemas import StreamToken
from app.modules.stream.service import parse_range_header
from app.modules.stream.utils.stream_token import generate_stream_token, serializer
from app.modules.users.models import UserModel

DIALOGUE = b"Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Szia\n"


@pytest.fixture
def get_subtitle(monkeypatch):
    """A valódi feliratvégpont hívása; csak a hitelesítés, az adatbázis és a relay helyettesített."""

    @contextmanager
    def fixture_db():
        yield None

    auth = Mock()
    auth.verify_api_key.return_value = UserModel(id="fixture", username="fixture")
    monkeypatch.setattr(stream_router, "isolated_db_session", fixture_db)
    monkeypatch.setattr(stream_router, "create_auth_service", lambda db: auth)

    def call(source: bytes):
        async def read(**_):
            async def chunks():
                yield source

            return chunks()

        file = Mock(size=len(source), stream=AsyncMock(side_effect=read))
        file.name = "titkos-cim.ass"
        service = Mock()
        service.prepare_for_stream = AsyncMock(return_value=(parse_range_header(len(source), None), file))
        monkeypatch.setattr(stream_router, "create_stream_service", lambda db: service)
        token = generate_stream_token(
            StreamToken(indexer_id="ncore", torrent_id="123", file_index=4, playback_id="p")
        )
        return TestClient(app).get(f"/api/secret-key/subtitles/{token}/x.vtt")

    stream_router._subtitle_cache.clear()
    yield call
    stream_router._subtitle_cache.clear()


@pytest.mark.parametrize(
    ("source", "warned"),
    [
        (b"[Script Info]\n" + DIALOGUE, True),  # nincs [Events] szakasz
        (b"[Events]\n" + DIALOGUE, False),
        (b"  \n", False),  # az üres forrásból várhatóan üres felirat lesz
    ],
)
def test_empty_conversion_is_logged_without_names_or_keys(get_subtitle, caplog, source, warned):
    with caplog.at_level(logging.WARNING):
        response = get_subtitle(source)

    assert response.status_code == 200
    messages = [r.getMessage() for r in caplog.records if "operation=subtitle-convert" in r.getMessage()]
    assert len(messages) == int(warned)
    if warned:
        assert "indexer=ncore torrent=123 file_index=4" in messages[0]
    assert "titkos-cim" not in caplog.text
    assert "secret-key" not in caplog.text


@pytest.mark.parametrize("path", ["stream", "subtitles"])
def test_signed_token_with_an_old_layout_is_a_client_error(path):
    token = serializer.dumps({"indexer_id": "ncore", "torrent": "123"})

    response = TestClient(app, raise_server_exceptions=False).get(f"/api/fixture/{path}/{token}")

    assert response.status_code == 400
    assert response.json()["detail"] == "Érvénytelen vagy lejárt stream token!"
