from collections.abc import Collection
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.common.commit_actions import mark_stream_cache_dirty
from app.common.schemas.pagination import PaginationParams
from app.modules.playback_histories.models import PlaybackHistoryModel
from app.modules.playback_histories.schemas.internal import PlaybackHistoryCreate

_LAST_USED_CHUNK_SIZE = 400


class PlaybackHistoryRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, payload: PlaybackHistoryCreate) -> PlaybackHistoryModel:
        playback_history = PlaybackHistoryModel(**payload.model_dump())
        self.db.add(playback_history)
        self.db.flush()
        mark_stream_cache_dirty(self.db, payload.user_id)
        return playback_history

    def get_or_create(self, payload: PlaybackHistoryCreate) -> PlaybackHistoryModel:
        existing = self.find_by_id(payload.playback_id)
        if existing is not None:
            return existing

        playback_history = PlaybackHistoryModel(**payload.model_dump())
        try:
            with self.db.begin_nested():
                self.db.add(playback_history)
                self.db.flush()
                mark_stream_cache_dirty(self.db, payload.user_id)
        except IntegrityError:
            existing = self.find_by_id(payload.playback_id)
            if existing is None:
                raise RuntimeError(
                    "A playback_histories savepoint IntegrityError után nem található a sor."
                ) from None
            return existing

        return playback_history

    def find_list(
        self,
        params: PaginationParams | None = None,
    ) -> tuple[list[PlaybackHistoryModel], int]:
        query = self.db.query(PlaybackHistoryModel).options(
            joinedload(PlaybackHistoryModel.user),
            joinedload(PlaybackHistoryModel.indexer_definition),
        )

        total = query.count()
        query = query.order_by(PlaybackHistoryModel.created_at.desc())

        if params is not None:
            query = query.offset(params.offset).limit(params.limit)

        items = query.all()

        return items, total

    def find_by_id(self, playback_id: str) -> PlaybackHistoryModel | None:
        return (
            self.db.query(PlaybackHistoryModel)
            .options(
                joinedload(PlaybackHistoryModel.user),
                joinedload(PlaybackHistoryModel.indexer_definition),
            )
            .filter_by(playback_id=playback_id)
            .first()
        )

    def find_latest_torrent_for_user(
        self,
        user_id: str,
        candidates: Collection[tuple[str, str]],
    ) -> tuple[str, str] | None:
        """A jelölt (indexer_id, torrent_id) párok közül a felhasználó legutóbb elindított torrentje.

        Indexerenként csoportosítva kérdez le, így az SQLite közvetlenül a kétoszlopos
        ``ix_playback_history_indexer_torrent`` (indexer_id, torrent_id) indexet használja.
        """
        if not user_id or not candidates:
            return None

        by_indexer: dict[str, list[str]] = {}
        seen: set[tuple[str, str]] = set()
        for indexer_id, torrent_id in candidates:
            key = (indexer_id, torrent_id)
            if not indexer_id or not torrent_id or key in seen:
                continue
            seen.add(key)
            by_indexer.setdefault(indexer_id, []).append(torrent_id)

        if not by_indexer:
            return None

        best: tuple[datetime, str, tuple[str, str]] | None = None
        for indexer_id, torrent_ids in by_indexer.items():
            for offset in range(0, len(torrent_ids), _LAST_USED_CHUNK_SIZE):
                chunk = torrent_ids[offset : offset + _LAST_USED_CHUNK_SIZE]
                row = self.db.execute(
                    sa.select(
                        PlaybackHistoryModel.indexer_id,
                        PlaybackHistoryModel.torrent_id,
                        PlaybackHistoryModel.created_at,
                        PlaybackHistoryModel.playback_id,
                    )
                    .where(
                        # SQLite-ban ANALYZE nélkül a sima user_id = ? az összes user-sort
                        # végigpásztázná; a coalesce kizárja az 1-oszlopos user_id indexet,
                        # így a kompozit (indexer_id, torrent_id) B-fa keresés fut.
                        sa.func.coalesce(PlaybackHistoryModel.user_id, "") == user_id,
                        PlaybackHistoryModel.indexer_id == indexer_id,
                        PlaybackHistoryModel.torrent_id.in_(chunk),
                    )
                    .order_by(
                        PlaybackHistoryModel.created_at.desc(),
                        PlaybackHistoryModel.playback_id.desc(),
                    )
                    .limit(1)
                ).first()
                if row is None:
                    continue
                candidate_best = (
                    row.created_at,
                    row.playback_id,
                    (row.indexer_id, row.torrent_id),
                )
                if best is None or candidate_best[:2] > best[:2]:
                    best = candidate_best

        return best[2] if best is not None else None

    def delete_older_than(
        self,
        cutoff: datetime,
        *,
        exclude_playback_ids: Collection[str] = (),
    ) -> int:
        """Törli a ``cutoff`` előtti lejátszási előzményeket, az aktívakat kímélve."""
        query = self.db.query(PlaybackHistoryModel).filter(
            PlaybackHistoryModel.created_at < cutoff
        )
        excluded = tuple(dict.fromkeys(exclude_playback_ids))
        if excluded:
            query = query.filter(PlaybackHistoryModel.playback_id.not_in(excluded))
        deleted = query.delete(synchronize_session=False)
        self.db.flush()
        if deleted > 0:
            mark_stream_cache_dirty(self.db)
        return deleted

    def delete(self, playback_history: PlaybackHistoryModel) -> None:
        user_id = playback_history.user_id
        self.db.delete(playback_history)
        self.db.flush()
        mark_stream_cache_dirty(self.db, user_id)
