import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, PrivateAttr
from pydantic.alias_generators import to_camel

from app.common.schemas.internal import SeriesInfo
from app.modules.indexer_accounts.schemas import IndexerAccountRef, IndexerDefinitionRef
from app.modules.indexers.schemas.internal import IndexerTorrent
from app.modules.media_attributes.models import MediaAttributeModel
from app.modules.media_attributes.parser import parse_torrent_name
from app.modules.stream.schemas import SUBTITLE_PLAYBACK_ID, StreamToken
from app.modules.stream.utils.stream_token import generate_stream_token
from app.modules.torrent_files.schemas import TorrentFileSnapshot
from app.modules.torrent_streams.utils.resolver_helpers import (
    detect_subtitle_language,
    is_sample_or_trash,
)
from app.modules.torrent_streams.utils.stream_file_resolver import StreamFileResolver


@dataclass(slots=True)
class StreamSignSpec:
    """PA09/a: a lusta aláírás bemenete; slots, hogy ne legyen dict a példányonként.
    A playback_id lusta: az ensure_urls() állítja elő, és utána a spec lekerül."""

    indexer_id: str
    torrent_id: str
    file_index: int
    app_url: str
    api_key: str
    imdb_id: str | None = None
    series_info: Any = None
    playback_id: str | None = None


@dataclass(slots=True)
class SubSignSpec(StreamSignSpec):
    encoded_name: str = ""


def _served_subtitle_names(file_name: str) -> tuple[str, str | None]:
    """A kiszolgált fájlnév, és ASS/SSA esetén az eredeti fájl neve.

    Az ASS/SSA WebVTT-re alakítva minden lejátszóban működik, de elveszti a pozíciókat és a
    stílust. Az eredetit ezért külön is felajánljuk. Azt, hogy egy feliratban van-e pozicionált
    tábla, itt nem tudhatjuk: a lista a .torrent adataiból készül, a felirat még nincs letöltve.
    """
    path = Path(file_name)
    if path.suffix.lower() in (".ass", ".ssa"):
        return path.stem + ".vtt", file_name
    return file_name, None


class TorrentStreamSubtitle(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        alias_generator=to_camel,
    )

    id: str
    file_name: str
    file_index: int
    file_size: int
    url: str
    lang: str
    label: str | None = None
    # Annak az indexernek a neve, amelynek a torrentjéből a felirat származik
    indexer_name: str | None = None
    # Konvertált (ASS/SSA) feliratnál az eredeti fájl neve
    original_file_name: str | None = None

    # PA09/a: a felirat-URL lusta aláírása; a spec a slots dataclassban él, nincs
    # __init__-csomagolás és nincs kulcs-os dict a példányonként.
    _sub_sign: SubSignSpec | None = PrivateAttr(default=None)

    def ensure_url(self) -> None:
        """Aláírja a felirat-URL-t, ha még nem történt meg (a szűrés után hívjuk)."""
        if self.url or self._sub_sign is None:
            return
        spec = self._sub_sign
        sub_stream_token = generate_stream_token(
            StreamToken(
                indexer_id=spec.indexer_id,
                torrent_id=spec.torrent_id,
                file_index=self.file_index,
                playback_id=SUBTITLE_PLAYBACK_ID,
                imdb_id=spec.imdb_id,
                series_info=spec.series_info,
            )
        )
        self.url = (
            f"{spec.app_url}/api/{spec.api_key}/subtitles/"
            f"{sub_stream_token}/{spec.encoded_name}"
        )
        self._sub_sign = None

    @property
    def original_url(self) -> str | None:
        """Az eredeti ASS/SSA címe: a token ugyanaz, a kért formátumot a fájlnév dönti el."""
        if not self.original_file_name or not self.url:
            return None
        return f"{self.url.rsplit('/', 1)[0]}/{quote(self.original_file_name)}"


class TorrentStream(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        alias_generator=to_camel,
        arbitrary_types_allowed=True,
    )

    indexer_account: IndexerAccountRef
    torrent_id: str
    info_hash: str
    torrent_name: str
    file_name: str
    file_size: int
    file_index: int
    play_url: str
    seeders: int | None = None
    attributes: list[MediaAttributeModel | IndexerDefinitionRef] = []
    subtitles: list[TorrentStreamSubtitle] | None = None
    has_hungarian_sub: bool = False
    is_persisted_torrent: bool = False
    is_last_used: bool = False
    extra_indexer_names: list[str] = []
    combined_seeders: int | None = None

    # PA09/a: a lejátszási URL lusta aláírása; a spec a slots dataclassban él, nincs
    # __init__-csomagolás és nincs kulcs-os dict a példányonként.
    _sign: StreamSignSpec | None = PrivateAttr(default=None)

    def ensure_play_url(self) -> None:
        """Aláírja a lejátszási URL-t, ha még nem történt meg (a szűrés után hívjuk)."""
        if self.play_url or self._sign is None:
            return
        spec = self._sign
        if spec.playback_id is None:
            spec.playback_id = str(uuid.uuid4())
        stream_token = generate_stream_token(
            StreamToken(
                indexer_id=spec.indexer_id,
                torrent_id=spec.torrent_id,
                file_index=spec.file_index,
                playback_id=spec.playback_id,
                imdb_id=spec.imdb_id,
                series_info=spec.series_info,
            )
        )
        self.play_url = f"{spec.app_url}/api/{spec.api_key}/stream/{stream_token}"
        self._sign = None

    def ensure_urls(self) -> None:
        """A stream és a feliratai URL-jeinek lusta aláírása egyetlen hívással."""
        self.ensure_play_url()
        for subtitle in self.subtitles or []:
            subtitle.ensure_url()

    def copy_play_url_from(self, other: "TorrentStream") -> None:
        """
        A deduplikáció átveszi a primary play_url-jét anélkül, hogy a másolt stream
        aláírná: a spec és az esetleg már aláírt URL is átkerül. A file_index a specben
        él, így nem csúszhat el a primary file_indexétől.
        """
        self.play_url = other.play_url
        self._sign = other._sign

    @classmethod
    def from_torrent_id(
        cls,
        indexer_torrent: IndexerTorrent,
        torrent_file: TorrentFileSnapshot,
        app_url: str,
        api_key: str,
        file_index: int | None = None,
    ) -> list["TorrentStream"]:
        indexer_id = indexer_torrent.indexer_account.indexer_id

        torrent_streams: list[TorrentStream] = []

        for file in torrent_file.info.files:
            if not file.is_video:
                continue

            if is_sample_or_trash(file.name):
                continue

            if file_index is not None and file.index != file_index:
                continue

            playback_id = str(uuid.uuid4())
            stream_token = generate_stream_token(
                StreamToken(
                    indexer_id=indexer_id,
                    torrent_id=torrent_file.torrent_id,
                    file_index=file.index,
                    playback_id=playback_id,
                )
            )

            matched_subs = StreamFileResolver(torrent_file.info).resolve_subtitles(file)
            subtitles: list[TorrentStreamSubtitle] = []
            for sub_file in matched_subs:
                lang, label = detect_subtitle_language(sub_file.name, sub_file.path)
                # Csak magyar feliratokat támogatunk
                if lang != "hun":
                    continue

                sub_stream_token = generate_stream_token(
                    StreamToken(
                        indexer_id=indexer_id,
                        torrent_id=torrent_file.torrent_id,
                        file_index=sub_file.index,
                        playback_id=SUBTITLE_PLAYBACK_ID,
                    )
                )

                target_name, original_name = _served_subtitle_names(sub_file.name)
                encoded_name = quote(target_name)

                subtitles.append(
                    TorrentStreamSubtitle(
                        id=f"{torrent_file.torrent_id}-{sub_file.index}",
                        file_name=target_name,
                        file_index=sub_file.index,
                        file_size=sub_file.size,
                        url=f"{app_url}/api/{api_key}/subtitles/{sub_stream_token}/{encoded_name}",
                        lang=lang,
                        label=label,
                        indexer_name=indexer_torrent.indexer_account.indexer_definition.name,
                        original_file_name=original_name,
                    )
                )

            torrent_streams.append(
                cls(
                    indexer_account=indexer_torrent.indexer_account,
                    torrent_id=torrent_file.torrent_id,
                    info_hash=torrent_file.info_hash,
                    torrent_name=torrent_file.info.name,
                    file_name=file.name,
                    file_size=file.size,
                    file_index=file.index,
                    play_url=f"{app_url}/api/{api_key}/stream/{stream_token}",
                    seeders=indexer_torrent.seeders,
                    attributes=[],
                    subtitles=subtitles if subtitles else None,
                    has_hungarian_sub=bool(subtitles),
                    is_persisted_torrent=False,
                )
            )

        return torrent_streams

    @staticmethod
    def resolve_attributes(
        torrent_name: str,
        file_name: str,
        external_fallbacks: list[MediaAttributeModel] | None = None,
    ) -> list[MediaAttributeModel]:
        torrent_attributes = parse_torrent_name(
            name=torrent_name,
            external_fallbacks=external_fallbacks or [],
        )

        file_attributes = parse_torrent_name(
            name=file_name,
            use_fallbacks=False,
        )

        torrent_attr_ids = {attribute.id for attribute in torrent_attributes}
        file_attr_ids = {attribute.id for attribute in file_attributes}

        if not file_attributes:
            return torrent_attributes

        if file_attr_ids == torrent_attr_ids:
            return torrent_attributes

        # Intelligens összefésülés: a fájl attribútumai felülírják a torrent azonos kategóriájú (preference_id) attribútumait
        parsed_attributes = []
        file_pref_ids = {
            file_attribute.preference_id
            for file_attribute in file_attributes
            if file_attribute.preference_id is not None
        }

        for attr in torrent_attributes:
            # Ha a fájl tartalmaz attribútumot ebből a kategóriából, akkor a torrent-szintűt eldobjuk (felülíródik)
            if attr.preference_id is not None and attr.preference_id in file_pref_ids:
                continue
            # Ha nincs kategória, de a fájl már pont tartalmazza ezt az attribútumot, akkor elkerüljük a duplikációt
            if attr.id in file_attr_ids:
                continue
            parsed_attributes.append(attr)

        # Hozzáadjuk a fájl saját attribútumait
        parsed_attributes.extend(file_attributes)

        return parsed_attributes

    @classmethod
    def from_imdb_id(
        cls,
        indexer_torrent: IndexerTorrent,
        torrent_file: TorrentFileSnapshot,
        app_url: str,
        api_key: str,
        series: SeriesInfo | None = None,
    ) -> "TorrentStream | None":
        resolver = StreamFileResolver(
            torrent_file.info, series, imdb_id=indexer_torrent.imdb_id
        )
        torrent_file_info = resolver.resolve()

        if torrent_file_info is None:
            return None

        parsed_attributes = cls.resolve_attributes(
            torrent_name=torrent_file.info.name,
            file_name=torrent_file_info.name,
            external_fallbacks=indexer_torrent.media_attributes,
        )

        indexer_id = indexer_torrent.indexer_account.indexer_id
        torrent_id = torrent_file.torrent_id
        file_index = torrent_file_info.index
        indexer_name = indexer_torrent.indexer_account.indexer_definition.name

        matched_subs = resolver.resolve_subtitles(torrent_file_info)
        subtitles: list[TorrentStreamSubtitle] = []
        for sub_file in matched_subs:
            lang, label = detect_subtitle_language(sub_file.name, sub_file.path)
            # Csak magyar feliratokat támogatunk
            if lang != "hun":
                continue

            target_name, original_name = _served_subtitle_names(sub_file.name)
            encoded_name = quote(target_name)

            subtitle = TorrentStreamSubtitle(
                id=f"{torrent_id}-{sub_file.index}",
                file_name=target_name,
                file_index=sub_file.index,
                file_size=sub_file.size,
                url="",
                lang=lang,
                label=label,
                indexer_name=indexer_name,
                original_file_name=original_name,
            )
            subtitle._sub_sign = SubSignSpec(
                indexer_id=indexer_id,
                torrent_id=torrent_id,
                file_index=sub_file.index,
                app_url=app_url,
                api_key=api_key,
                imdb_id=indexer_torrent.imdb_id,
                series_info=series,
                encoded_name=encoded_name,
            )
            subtitles.append(subtitle)

        real_info_hash = (
            torrent_file.info.info_hash
            if getattr(torrent_file, "info", None) and torrent_file.info.info_hash
            else getattr(torrent_file, "info_hash", "")
        )

        stream = TorrentStream(
            indexer_account=indexer_torrent.indexer_account,
            torrent_id=torrent_id,
            info_hash=real_info_hash,
            seeders=indexer_torrent.seeders,
            torrent_name=torrent_file.info.name,
            attributes=[
                *parsed_attributes,
                indexer_torrent.indexer_account.indexer_definition,
            ],
            file_name=torrent_file_info.name,
            file_size=torrent_file_info.size,
            file_index=file_index,
            play_url="",
            subtitles=subtitles if subtitles else None,
            has_hungarian_sub=bool(subtitles),
            is_persisted_torrent=False,
            extra_indexer_names=[indexer_name] if indexer_name else [],
            combined_seeders=indexer_torrent.seeders,
        )
        stream._sign = StreamSignSpec(
            indexer_id=indexer_id,
            torrent_id=torrent_id,
            file_index=file_index,
            app_url=app_url,
            api_key=api_key,
            imdb_id=indexer_torrent.imdb_id,
            series_info=series,
        )
        return stream
