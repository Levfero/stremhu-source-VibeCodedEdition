import content_types as _CONTENT_TYPES
import libtorrent as libtorrent
from pydantic import BaseModel

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub"}

# PA09/b: a content_types EXTENSION_TO_CONTENT_TYPE kulcsai pont nélkül, kisbetűsek;
# a videó MIME-típusok kiterjesztéshalmaza, O(1) lekérdezéshez. A common/ rétegben él,
# hogy a modules/ és a relay is innen importálhasson (ne fordított függőség legyen).
VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    extension
    for extension, content_type in _CONTENT_TYPES.EXTENSION_TO_CONTENT_TYPE.items()
    if content_type.startswith("video/")
)


def sanitize_filename_for_content_type(filename: str) -> str:
    """
    Replaces characters in the filename that could be misinterpreted by the
    content_types module's built-in URL parsing logic (like URL fragments or query params).
    """
    unsafe_chars = ["#", "?", " "]
    safe_filename = filename
    for char in unsafe_chars:
        safe_filename = safe_filename.replace(char, "_")
    return safe_filename


def has_video_extension(filename: str) -> bool:
    """
    PA09/b: O(1) kiterjesztés-alapú videó-ellenőrzés, a #/?/space sanitizációs
    szemantikával; a content_types.get_content_type helyett fájlonként.
    """
    safe_filename = sanitize_filename_for_content_type(filename)
    dot = safe_filename.rfind(".")
    if dot < 0:
        return False
    return safe_filename[dot + 1 :].lower() in VIDEO_EXTENSIONS


def is_subtitle_file(filename: str) -> bool:
    name_lower = filename.lower()
    return any(name_lower.endswith(ext) for ext in SUBTITLE_EXTENSIONS)


class TorrentFileInfo(BaseModel):
    name: str
    path: str
    index: int
    size: int
    offset: int
    start_piece_index: int
    end_piece_index: int
    is_video: bool
    is_subtitle: bool = False



class TorrentInfo(BaseModel):
    info_hash: str
    name: str
    size: int
    piece_size: int
    files: list[TorrentFileInfo]


def parse_torrent_info(torrent: bytes | libtorrent.torrent_info) -> TorrentInfo:
    """Parses raw .torrent bytes or a libtorrent.torrent_info object into a shared TorrentInfo structure."""
    if isinstance(torrent, bytes):
        torrent_info = libtorrent.torrent_info(torrent)
    else:
        torrent_info = torrent

    piece_size = torrent_info.piece_length()
    file_storage = torrent_info.layout()
    files_count = file_storage.num_files()

    files = []
    for index in range(files_count):
        file_path = file_storage.file_path(index)
        name = file_storage.file_name(index)
        offset = file_storage.file_offset(index)
        size = file_storage.file_size(index)

        start_piece_index = offset // piece_size
        end_piece_index = (offset + size - 1) // piece_size

        files.append(
            TorrentFileInfo(
                name=name,
                path=file_path,
                index=index,
                size=size,
                offset=offset,
                start_piece_index=start_piece_index,
                end_piece_index=end_piece_index,
                is_video=has_video_extension(file_path),
                is_subtitle=is_subtitle_file(file_path),
            )
        )

    return TorrentInfo(
        info_hash=str(torrent_info.info_hash()),
        name=torrent_info.name(),
        size=torrent_info.total_size(),
        piece_size=piece_size,
        files=files,
    )
