import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.common.database import db_session
from app.common.log_safety import network_error_fields
from app.common.logger import logger
from app.config import config
from app.modules.indexer_accounts.models import IndexerAccountModel
from app.modules.playback_histories.dependencies import (
    create_playback_histories_service,
)
from app.modules.relay.dependencies import get_relay_service
from app.modules.settings.dependencies import create_settings_service


def _max_keep_seed_seconds(db: Session) -> int:
    """A rendszer- és indexer-szintű seedidők maximuma, hogy a takarítás ne rövidítse le őket."""
    system_settings = create_settings_service(db).find_system()
    system_keep_seed = system_settings.keep_seed_seconds if system_settings else 0
    indexer_max = db.execute(
        sa.select(sa.func.max(IndexerAccountModel.keep_seed_seconds))
    ).scalar_one_or_none()
    return max(0, system_keep_seed or 0, indexer_max or 0)


def _active_playback_ids() -> set[str]:
    return {
        stream.playback_id
        for stream in get_relay_service().get_active_streams()
        if stream.playback_id
    }


def run_playback_histories_retention_cleanup() -> int:
    """Napi tisztítás a félévnél (alapból 180 napnál) régebbi lejátszási előzményekhez."""
    retention_days = config.playback_history_retention_days
    if retention_days <= 0:
        return 0

    logger.info(
        "⏰ Automatikus lejátszási előzmény (playback_histories) tisztítás indítása (retention_days=%d)...",
        retention_days,
    )
    try:
        active_ids = _active_playback_ids()
        with db_session() as db:
            service = create_playback_histories_service(db)
            deleted = service.cleanup_expired(
                retention_days=retention_days,
                max_keep_seed_seconds=_max_keep_seed_seconds(db),
                active_playback_ids=active_ids,
            )
        logger.info(
            "✅ Automatikus lejátszási előzmény tisztítás befejeződött (deleted=%d).",
            deleted,
        )
        return deleted
    except Exception as e:
        logger.error(
            "operation=playback-history-retention-cleanup %s",
            network_error_fields(e),
        )
        return 0
