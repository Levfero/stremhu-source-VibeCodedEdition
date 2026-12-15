import libtorrent as libtorrent
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.modules.settings.enums import RelayEncryptionEnum

# A torrent teljes mérete info_hash szerint; a pollonkénti natív torrent_file()
# hívás ehhez helyettesíti. FIFO-val korlátos, mint a többi process-szintű tárnál.
_TOTAL_SIZE_CACHE_MAX = 1024
_total_size_cache: dict[str, int] = {}


def cached_total_size(info_hash: str) -> int | None:
    return _total_size_cache.get(info_hash)


def cache_total_size(info_hash: str, total: int) -> None:
    # A 0-t és a hiányzó metaadatot nem tároljuk: az később érvényessé válhat.
    if total <= 0:
        return
    if len(_total_size_cache) >= _TOTAL_SIZE_CACHE_MAX:
        for old_key in list(_total_size_cache)[:250]:
            _total_size_cache.pop(old_key, None)
    _total_size_cache[info_hash] = total


class RelaySettingsUpdate(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        alias_generator=to_camel,
    )

    download_limit: int | None = None
    upload_limit: int | None = None
    port: int | None = None
    connections_limit: int | None = None
    torrent_connections_limit: int | None = None
    enable_upnp_and_natpmp: bool | None = None
    encryption: RelayEncryptionEnum | None = None
    enable_utp: bool | None = None


class RelayTorrentUpdate(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        alias_generator=to_camel,
    )

    priority: int | None = None


class RelayTorrent(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        alias_generator=to_camel,
    )

    name: str
    info_hash: str
    download_speed: int
    upload_speed: int
    downloaded: int
    uploaded: int
    total: int
    max_connections: int
    connections: int

    @classmethod
    def from_libtorrent_handle(cls, torrent_handle: libtorrent.torrent_handle):
        status = torrent_handle.status()
        info_hash = str(status.info_hash)

        # A total_size a torrent metaadatából jön és változatlan; a klienspoll
        # 1,5–5 s-onként hív, ezért info_hash szerint cache-eljük. A 0/hiányzó
        # értéket nem tároljuk, amíg a metaadat meg nem érkezik.
        total = cached_total_size(info_hash)
        if total is None:
            total = 0
            torrent_info = torrent_handle.torrent_file()
            if torrent_info:
                total = torrent_info.total_size()
            cache_total_size(info_hash, total)

        return cls(
            name=status.name,
            info_hash=info_hash,
            download_speed=status.download_payload_rate,
            upload_speed=status.upload_payload_rate,
            downloaded=status.total_done,
            uploaded=status.all_time_upload,
            total=total,
            max_connections=status.connections_limit,
            connections=status.num_connections,
        )


class PieceOrFileAvailable(BaseModel):
    piece_available: bool
    file_available: bool
