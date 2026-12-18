from __future__ import annotations

import re

from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import TorrentFileInfo, TorrentInfo
from app.modules.torrent_streams.utils.resolver_helpers import (
    is_extra_file,
    is_extra_folder,
    is_sample_or_trash,
)
from app.modules.torrent_streams.utils.series_parser import SeriesParser
from app.modules.torrent_streams.utils.stream_file_resolver import StreamFileResolver

_LEADING_SEASON_FOLDER_RE = re.compile(r"^0*([1-9]\d?)[ ._\-]+")


def _infer_folder_season(path: str, root_season: int | None) -> int | None:
    folder_season = root_season
    for part in path.split("/")[:-1]:
        if is_extra_folder(part):
            return 0
        p_seas, _ = SeriesParser(part).parse(allow_standalone_episode=False)
        if p_seas and len(p_seas) == 1:
            folder_season = p_seas[0]
        elif not p_seas:
            lead = _LEADING_SEASON_FOLDER_RE.match(part.strip())
            if lead:
                folder_season = int(lead.group(1))
    return folder_season


def _has_higher_episode_in_season(
    torrent_info: TorrentInfo,
    videos: list[TorrentFileInfo],
    current_file: TorrentFileInfo,
    series: SeriesInfo,
) -> bool:
    """Igaz, ha az aktuális évadban létezik még magasabb sorszámú videófájl a torrentben.

    Megakadályozza, hogy egy hiányzó epizód (pl. S01E01, S01E03, S02E01) miatt
    az évad közepéről tévesen a következő évad 1. részére ugorjon a feloldó.
    """
    current_seasons = {series.season, *series.alternate_seasons}
    torrent_seasons, _ = SeriesParser(torrent_info.name).parse(allow_standalone_episode=False)
    root_season = torrent_seasons[0] if len(torrent_seasons) == 1 else None

    for candidate in videos:
        if candidate.index == current_file.index:
            continue
        if is_extra_file(candidate.name):
            continue
        folder_season = _infer_folder_season(candidate.path, root_season)
        if folder_season == 0:
            continue
        file_seasons, file_episodes = SeriesParser(candidate.name).parse(
            context_seasons=[folder_season] if folder_season is not None else None
        )
        if not file_episodes:
            continue
        if len(file_seasons) == 1:
            effective_seasons = {file_seasons[0]}
        elif file_seasons:
            effective_seasons = set(file_seasons)
        elif folder_season is not None:
            effective_seasons = {folder_season}
        else:
            effective_seasons = {1}

        if effective_seasons & current_seasons and any(ep > series.episode for ep in file_episodes):
            return True
    return False


def build_same_season_next_series(series: SeriesInfo) -> SeriesInfo:
    return SeriesInfo(
        season=series.season,
        episode=series.episode + 1,
        alternate_episodes=[a + 1 for a in series.alternate_episodes],
        alternate_seasons=series.alternate_seasons,
    )


def build_next_season_series(series: SeriesInfo) -> SeriesInfo:
    return SeriesInfo(
        season=series.season + 1,
        episode=1,
        alternate_episodes=[],
        alternate_seasons=[s + 1 for s in series.alternate_seasons if s >= 1],
    )


def resolve_next_episode_target(
    torrent_info: TorrentInfo,
    current_file: TorrentFileInfo,
    series: SeriesInfo,
    imdb_id: str | None = None,
) -> tuple[TorrentFileInfo, SeriesInfo] | None:
    """A következő epizód ``(TorrentFileInfo, SeriesInfo)`` párja UGYANABAN a torrentben, vagy ``None``.

    Először ugyanazon évad következő epizódját keresi (``E+1`` és anime ``alt+1``).
    Ha az nem létezik (``None``), ``season >= 1``, az aktuális évadban nincs magasabb
    epizód, és a következő évad 1. részére (``S+1, E01``) **pontosan egy**
    találat van ugyanabban a torrentben, akkor azt adja vissza (TODO-05). Kétértelműség,
    hiányzó köztes rész vagy önmagára mutató többepizódos fájl esetén ``None``.
    """
    if series.episode is None:
        return None
    videos = [f for f in torrent_info.files if f.is_video and not is_sample_or_trash(f.name)]
    if len(videos) < 2:
        return None

    same_season = build_same_season_next_series(series)
    resolved = StreamFileResolver(torrent_info, same_season, imdb_id=imdb_id).resolve()
    if resolved is not None:
        if resolved.index == current_file.index:
            return None
        return resolved, same_season

    # TODO-05: évadközi átlépés többévados csomagban (S01E13 -> S02E01), csak ha
    # valóban évadzáróról van szó és pontosan egy egyértelmű S+1 E01 találat van.
    if series.season < 1:
        return None
    if _has_higher_episode_in_season(torrent_info, videos, current_file, series):
        return None

    next_season = build_next_season_series(series)
    matches = StreamFileResolver(torrent_info, next_season, imdb_id=imdb_id).resolve_matches()
    if len(matches) != 1 or matches[0].index == current_file.index:
        return None
    return matches[0], next_season


def resolve_next_episode_file(
    torrent_info: TorrentInfo,
    current_file: TorrentFileInfo,
    series: SeriesInfo,
    imdb_id: str | None = None,
) -> TorrentFileInfo | None:
    """A következő epizód fájlja UGYANABAN a torrentben, vagy ``None``."""
    target = resolve_next_episode_target(torrent_info, current_file, series, imdb_id=imdb_id)
    return target[0] if target is not None else None


def resolve_next_episode_series(
    torrent_info: TorrentInfo,
    next_file: TorrentFileInfo,
    series: SeriesInfo,
    imdb_id: str | None = None,
) -> SeriesInfo:
    """Megállapítja, hogy a ``next_file`` az évad következő része (``E+1``) vagy a következő évad első része (``S+1 E01``)."""
    same_season = build_same_season_next_series(series)
    same_match = StreamFileResolver(torrent_info, same_season, imdb_id=imdb_id).resolve()
    if same_match is not None and same_match.index == next_file.index:
        return same_season
    if series.season >= 1:
        next_season = build_next_season_series(series)
        next_matches = StreamFileResolver(torrent_info, next_season, imdb_id=imdb_id).resolve_matches()
        if len(next_matches) == 1 and next_matches[0].index == next_file.index:
            return next_season
    return same_season
