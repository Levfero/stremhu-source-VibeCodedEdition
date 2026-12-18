"""AW-1: a boot sync fail-closed viselkedése — ha egy lépés hibázik, a hiba továbbterjed."""

import pytest
from fastapi import FastAPI

from app import sync


def test_boot_sync_reraises_a_failing_step(monkeypatch):
    def boom(_db):
        raise RuntimeError("szinkronizacios hiba")

    monkeypatch.setattr(sync, "create_roles_service", boom)
    with pytest.raises(RuntimeError):
        sync.sync_database_and_settings(FastAPI())
