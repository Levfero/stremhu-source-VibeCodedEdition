"""Érvénytelen .torrent: a napló megnevezi az okot (HTML-oldal, üres, gzip, JSON, hibás
bencode), de a tracker válaszának tartalmát nem idézi."""

import gzip
import logging

import libtorrent as lt
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.common import database
from app.common.database import Base
from app.modules.torrent_files.exceptions import InvalidTorrentFileException
from app.modules.torrent_files.isolated_service import IsolatedTorrentFilesService
from app.modules.torrent_files.models import TorrentFileModel

SECRET = "fixture-passkey-0123456789abcdef"


def _valid_torrent_bytes() -> bytes:
    # Egyfájlos v1-torrent, kézzel bencode-olva (mint a tesztsegédben)
    return lt.bencode(
        {b"info": {b"name": b"Film.2024.1080p.mkv", b"piece length": 16384, b"pieces": b"\0" * 20, b"length": 1}}
    )


def _reason(data: bytes) -> InvalidTorrentFileException:
    with pytest.raises(InvalidTorrentFileException) as caught:
        TorrentFileModel(indexer_id="ncore", torrent_id="1", torrent_bytes=data)
    return caught.value


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", "üres válasz"),
        (f"<!DOCTYPE html><html><body>Belépve: {SECRET}</body></html>".encode(), "HTML-oldal jött torrent helyett"),
        (f"  \n<html><a href='?passkey={SECRET}'>".encode(), "HTML-oldal jött torrent helyett"),
        (gzip.compress(f"d4:info{SECRET}e".encode()), "tömörített (gzip) adat"),
        (f'{{"error": "limit", "user": "{SECRET}"}}'.encode(), "JSON jött torrent helyett"),
        (f"Hiba: {SECRET}".encode(), "nem torrent (bencode) adat"),
        (b"d3:foo3:bare", "hibás torrent: "),
    ],
)
def test_invalid_torrent_names_the_reason_without_the_content(data, expected):
    error = _reason(data)

    assert expected in error.reason
    assert str(error) == error.reason
    assert SECRET not in error.reason
    if data:
        assert f"{len(data)} bájt" in error.reason
    # Az eredeti feldolgozási hiba láncolva marad a hibakereséshez
    assert error.__cause__ is not None


def test_valid_torrent_still_parses():
    model = TorrentFileModel(indexer_id="ncore", torrent_id="2", torrent_bytes=_valid_torrent_bytes())
    assert model.info.files[0].name == "Film.2024.1080p.mkv"


def test_exception_without_reason_keeps_working():
    assert InvalidTorrentFileException().reason == "ismeretlen ok"


def test_batch_store_logs_the_reason_without_the_response(tmp_path, monkeypatch, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 'files.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, autoflush=False))
    caplog.set_level(logging.WARNING)
    try:
        stored = IsolatedTorrentFilesService().create_many(
            [("ncore", "4276470", f"<html>Bejelentkezés {SECRET}</html>".encode())]
        )
    finally:
        engine.dispose()

    assert stored == []
    warnings = [record.getMessage() for record in caplog.records if "Érvénytelen torrent fájl" in record.getMessage()]
    assert len(warnings) == 1
    assert "torrent_id: 4276470" in warnings[0]
    assert "HTML-oldal jött torrent helyett" in warnings[0]
    assert SECRET not in caplog.text
