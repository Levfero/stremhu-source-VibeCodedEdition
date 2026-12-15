import datetime
from types import SimpleNamespace

import libtorrent
import pytest
from sqlalchemy import create_engine, event, insert
from sqlalchemy.orm import Session, sessionmaker

from app.common import database
from app.common.database import Base
from app.common.torrent_info import parse_torrent_info
from app.modules.indexer_accounts.models import IndexerAccountModel
from app.modules.indexer_definitions.models import IndexerDefinitionModel
from app.modules.torrent_files import models as torrent_file_models
from app.modules.torrent_files.isolated_service import IsolatedTorrentFilesService
from app.modules.torrent_files.schemas import TorrentFileIdentifier

NOW = datetime.datetime(2026, 1, 1, 12)

TORRENT_BYTES = libtorrent.bencode(
    {
        b"info": {
            b"name": b"fixture.mkv",
            b"length": 1,
            b"piece length": 16384,
            b"pieces": b"\0" * 20,
        }
    }
)
INFO = parse_torrent_info(TORRENT_BYTES)
IDENTIFIER = TorrentFileIdentifier(indexer_id="ncore", torrent_id="1")


@pytest.fixture
def blob_fixture(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'blob.db'}",
        connect_args={"check_same_thread": False},
        hide_parameters=True,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        database, "SessionLocal", sessionmaker(bind=engine, autoflush=False)
    )
    with Session(engine) as db:
        db.add(
            IndexerDefinitionModel(
                id="ncore",
                name="ncore",
                url="https://fixture.invalid",
                details_path="details",
                requires_full_download=False,
                supports_totp=False,
            )
        )
        db.flush()
        db.add(
            IndexerAccountModel(indexer_id="ncore", username="synthetic", password="synthetic")
        )
        db.execute(
            insert(torrent_file_models.TorrentFileModel),
            dict(
                indexer_id="ncore",
                torrent_id="1",
                info_hash=INFO.info_hash,
                torrent_bytes=TORRENT_BYTES,
                last_used_at=NOW,
                created_at=NOW,
            ),
        )
        db.commit()

    torrent_file_models._TORRENT_INFO_CACHE.clear()
    try:
        yield SimpleNamespace(engine=engine)
    finally:
        torrent_file_models._TORRENT_INFO_CACHE.clear()
        engine.dispose()


def selects_during(engine):
    statements: list[str] = []

    def trace(connection, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", trace)
    return statements


def test_find_snapshots_skips_blob_on_cache_hit(blob_fixture):
    torrent_file_models._cache_torrent_info(INFO)
    statements = selects_during(blob_fixture.engine)

    snapshots = IsolatedTorrentFilesService().find_snapshots([IDENTIFIER])

    assert len(snapshots) == 1
    assert snapshots[0].info_hash == INFO.info_hash
    assert snapshots[0].info.name == INFO.name
    assert all("torrent_bytes" not in statement for statement in statements)


def test_find_snapshots_falls_back_to_blob_inside_open_session(blob_fixture):
    # Hideg tár: az ``info`` a deferelt BLOB lútas betöltéséből jön, még a
    # Session zárása előtt, tehát DetachedInstanceError nélkül.
    statements = selects_during(blob_fixture.engine)

    snapshots = IsolatedTorrentFilesService().find_snapshots([IDENTIFIER])

    assert len(snapshots) == 1
    assert snapshots[0].info.name == INFO.name
    assert any("torrent_bytes" in statement for statement in statements)


def test_create_many_snapshots_survives_cold_cache_duplicate(blob_fixture):
    # Meglévő sor + hideg tár: a snapshot még a nyitott Sessionben épül.
    torrent_file_models._TORRENT_INFO_CACHE.clear()

    snapshots = IsolatedTorrentFilesService().create_many_snapshots(
        [("ncore", "1", TORRENT_BYTES)]
    )

    assert len(snapshots) == 1
    assert snapshots[0].info_hash == INFO.info_hash
    assert snapshots[0].info.name == INFO.name


def test_create_many_snapshots_inserts_and_reads_back(blob_fixture):
    snapshots = IsolatedTorrentFilesService().create_many_snapshots(
        [("ncore", "2", TORRENT_BYTES)]
    )

    assert [snapshot.torrent_id for snapshot in snapshots] == ["2"]
    assert snapshots[0].info.name == INFO.name


def test_find_by_id_still_exposes_blob_after_session_close(blob_fixture):
    model = IsolatedTorrentFilesService().find_by_id("ncore", "1")

    assert model is not None
    assert model.torrent_bytes == TORRENT_BYTES
