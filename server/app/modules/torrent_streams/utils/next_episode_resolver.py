from __future__ import annotations

from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import TorrentFileInfo, TorrentInfo
from app.modules.torrent_streams.utils.resolver_helpers import is_sample_or_trash
from app.modules.torrent_streams.utils.stream_file_resolver import StreamFileResolver


def resolve_next_episode_file(
    torrent_info: TorrentInfo,
    current_file: TorrentFileInfo,
    series: SeriesInfo,
    imdb_id: str | None = None,
) -> TorrentFileInfo | None:
    """A következő epizód fájlja UGYANABAN a torrentben, vagy ``None``.

    A feloldás a meglévő ``StreamFileResolver``-re épül (mappa-fa, ``Extras``/``OVA``
    kizárás, ``SeriesParser`` LRU, anime alternatív számozás), ezért itt csak a
    szigorú őrök élnek: sorozat nélkül (film), egyetlen videófájlnál, találat
    nélkül vagy az aktuális fájlnál nem ad semmit. A következő epizód alternatív
    epizódjai a jelenlegiek ``+1``-je (abszolút pakkokhoz, pl. ``Ep 39`` -> ``Ep 40``).
    """
    if series.episode is None:
        return None
    videos = [f for f in torrent_info.files if f.is_video and not is_sample_or_trash(f.name)]
    if len(videos) < 2:
        return None
    next_series = SeriesInfo(
        season=series.season,
        episode=series.episode + 1,
        alternate_episodes=[a + 1 for a in series.alternate_episodes],
        alternate_seasons=series.alternate_seasons,
    )
    resolved = StreamFileResolver(torrent_info, next_series, imdb_id=imdb_id).resolve()
    if resolved is None or resolved.index == current_file.index:
        return None
    return resolved
