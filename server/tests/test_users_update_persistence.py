"""Regression tests for audit item HH-3.

UsersService.update and UsersService.regenerate_api_key both end with
UsersRepository.create(user), which is db.add + db.flush. The instance is
always persistent (loaded via get_by_id in the same session), so the call
persists dirty attributes without a PK collision. These tests pin that
behaviour and the post-create side effects (bump_session_epoch,
db.expire(session_epoch), mark_stream_cache_dirty).
"""

from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.common.database import Base
from app.modules.attribute_exclusions.service import AttributeExclusionsService
from app.modules.media_attributes.service import MediaAttributesService
from app.modules.preferences.service import PreferencesService
from app.modules.roles.models import RoleModel
from app.modules.users import service as users_service_module
from app.modules.users.models import UserModel
from app.modules.users.repository import UsersRepository
from app.modules.users.schemas.internal import UserUpdate


@pytest.fixture
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users_update.db'}")
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    with Session(engine) as db:
        db.add(RoleModel(id="user", name="Fixture user"))
        db.add(UserModel(id="u1", username="u1", api_key="old-key"))
        db.commit()
    try:
        yield engine, maker
    finally:
        engine.dispose()


def _make_service(db):
    repo = UsersRepository(db)
    service = users_service_module.UsersService(
        repo,
        Mock(spec=AttributeExclusionsService),
        Mock(spec=MediaAttributesService),
        Mock(spec=PreferencesService),
    )
    return repo, service


def test_two_sequential_updates_both_persist(env):
    _engine, maker = env
    with maker() as db:
        _, service = _make_service(db)
        service.update("u1", UserUpdate(torrent_seed=3))
        service.update("u1", UserUpdate(enable_smart_filter=True))
        db.commit()

    with maker() as fresh:
        user = fresh.query(UserModel).filter_by(id="u1").one()
        assert user.torrent_seed == 3
        assert user.enable_smart_filter is True


def test_regenerate_api_key_changes_and_persists(env):
    _engine, maker = env
    with maker() as db:
        _, service = _make_service(db)
        service.regenerate_api_key("u1")
        db.commit()

    with maker() as fresh:
        user = fresh.query(UserModel).filter_by(id="u1").one()
        assert user.api_key != "old-key"
        assert user.api_key  # non-empty uuid string persisted


def test_password_change_and_cache_side_effects(env, monkeypatch):
    _engine, maker = env

    class RecordingRepository(UsersRepository):
        def __init__(self, db):
            super().__init__(db)
            self.epoch_calls: list[str] = []

        def bump_session_epoch(self, user_id):
            self.epoch_calls.append(user_id)
            super().bump_session_epoch(user_id)

    expire_calls: list[tuple] = []
    cache_calls: list[tuple] = []

    monkeypatch.setattr(
        users_service_module,
        "mark_stream_cache_dirty",
        lambda db, user_id: cache_calls.append((db, user_id)),
    )

    with maker() as db:
        repo = RecordingRepository(db)
        service = users_service_module.UsersService(
            repo,
            Mock(spec=AttributeExclusionsService),
            Mock(spec=MediaAttributesService),
            Mock(spec=PreferencesService),
        )

        original_expire = db.expire

        def recording_expire(obj, attrs):
            expire_calls.append((obj, attrs))
            return original_expire(obj, attrs)

        monkeypatch.setattr(db, "expire", recording_expire)

        service.update("u1", UserUpdate(password="new-secret"))
        service.regenerate_api_key("u1")
        db.commit()

        # bump_session_epoch ran exactly once, with the user id.
        assert repo.epoch_calls == ["u1"]
        # The db.expire(user, ["session_epoch"]) path ran on the same session.
        assert len(expire_calls) == 1
        assert expire_calls[0][1] == ["session_epoch"]
        # mark_stream_cache_dirty was invoked for both operations with (db, user_id).
        assert cache_calls == [(db, "u1"), (db, "u1")]

    with maker() as fresh:
        user = fresh.query(UserModel).filter_by(id="u1").one()
        assert user.session_epoch == 1  # SQL bump persisted
        assert user.password_hash is not None
