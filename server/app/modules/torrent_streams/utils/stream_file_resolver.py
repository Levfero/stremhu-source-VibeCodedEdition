from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import (
    TorrentFileInfo,
    TorrentInfo,
    is_subtitle_file,
)
from app.modules.torrent_streams.utils.resolver_helpers import (
    is_extra_file,
    is_extra_folder,
    is_sample,
    is_sample_or_trash,
)
from app.modules.torrent_streams.utils.series_parser import SeriesParser

_CLEAN_STEM_REGEX = re.compile(
    r"[\._\-\[]\s*(?:hun|hu|hungarian|magyar|eng|en|english|forced|hunsub|engsub)\b.*$",
    re.IGNORECASE,
)


@dataclass
class FileNode:
    name: str
    file_info: TorrentFileInfo


@dataclass
class FolderNode:
    name: str
    children: dict[str, FileNode | FolderNode] = field(default_factory=dict)


class StreamFileResolver:
    def __init__(
        self,
        torrent_info: TorrentInfo,
        series: SeriesInfo | None = None,
        imdb_id: str | None = None,
    ):
        self.torrent_info = torrent_info
        self.series = series
        self.imdb_id = imdb_id

        self.valid_files = [
            file for file in torrent_info.files if not is_sample_or_trash(file.name)
        ]

        self.target_seasons: set[int] = set()
        self.target_episodes: set[int] = set()
        self.alt_episodes_set: set[int] = set()
        self.alt_seasons_set: set[int] = set()
        self._is_multiseason_folder_pack: bool = False
        if self.series:
            self.target_seasons.add(self.series.season)
            if self.series.alternate_seasons:
                self.target_seasons.update(self.series.alternate_seasons)
                self.alt_seasons_set.update(self.series.alternate_seasons)
            if self.series.episode is not None:
                self.target_episodes.add(self.series.episode)
            if self.series.alternate_episodes:
                self.target_episodes.update(self.series.alternate_episodes)
                self.alt_episodes_set.update(self.series.alternate_episodes)

    @staticmethod
    def _get_largest_video_file(
        valid_files: list[TorrentFileInfo],
    ) -> TorrentFileInfo:
        return max(valid_files, key=lambda f: f.size)

    def _build_tree(self) -> FolderNode:
        root = FolderNode(
            name=self.torrent_info.name,
        )

        for file in self.valid_files:
            parts = file.path.split("/")
            current_node = root

            for index, part in enumerate(parts):
                if index == len(parts) - 1:
                    current_node.children[part] = FileNode(
                        name=part,
                        file_info=file,
                    )
                else:
                    if part not in current_node.children:
                        current_node.children[part] = FolderNode(name=part)

                    next_node = current_node.children[part]

                    if isinstance(next_node, FolderNode):
                        current_node = next_node
        return root

    def _get_all_files_in_folder(self, folder: FolderNode) -> list[TorrentFileInfo]:
        files: list[TorrentFileInfo] = []
        for child in folder.children.values():
            if isinstance(child, FileNode):
                files.append(child.file_info)
            elif isinstance(child, FolderNode):
                files.extend(self._get_all_files_in_folder(child))
        return files

    def _get_target_seasons(self) -> set[int]:
        return self.target_seasons

    def _get_target_episodes(self) -> set[int]:
        return self.target_episodes

    def _traverse_tree(
        self,
        node: FolderNode | FileNode,
        inherited_season: int | None,
    ) -> list[tuple[int, TorrentFileInfo]]:
        if self.series is None:
            return []

        if isinstance(node, FileNode):
            # Extrák/minta fájlok szűrése, kivéve ha kifejezetten a 0. évadot keressük
            if 0 not in self.target_seasons and is_extra_file(node.name):
                return []

            parser = SeriesParser(node.name)
            seasons, episodes = parser.parse(
                context_seasons=[inherited_season] if inherited_season else None
            )

            file_season = inherited_season

            if seasons and len(seasons) == 1:
                file_season = seasons[0]

            priority = self._episode_match_priority(
                file_info=node.file_info,
                file_season=file_season,
                seasons=seasons,
                episodes=episodes,
            )
            if priority > 0:
                return [(priority, node.file_info)]
            return []

        elif isinstance(node, FolderNode):
            seasons: list[int] = []
            episodes: list[int] = []

            # Ha a mappa neve extrákra/különkiadásokra utal (pl. Extras, Specials, Bonus, NCED...)
            if is_extra_folder(node.name):
                if 0 not in self.target_seasons:
                    return []
                folder_season = 0
            else:
                parser = SeriesParser(node.name)
                seasons, episodes = parser.parse(allow_standalone_episode=False)

                folder_season = inherited_season

                if seasons and len(seasons) == 1:
                    folder_season = seasons[0]
                elif not seasons:
                    # Számozott évadmappa felismerése (pl. "01. Noragami" -> 1. évad, "02. Noragami Aragoto" -> 2. évad)
                    lead_match = re.match(r"^0*([1-9]\d?)[ ._\-]+", node.name.strip())
                    if lead_match:
                        folder_season = int(lead_match.group(1))

            if folder_season is not None and folder_season not in self.target_seasons:
                if 0 in self.target_seasons:
                    # Különkiadások (0. évad) keresésekor az évadmappákban is lehetnek Extrák almappák
                    pass
                elif folder_season == 0 or not self.alt_episodes_set:
                    # Ha a mappa kifejezetten a 0. évad (extrák/specials), vagy nincs alternatív számozás,
                    # akkor azonnal elvetjük (a különkiadások sosem kapnak abszolút TV anime számozást!)
                    return []

            # Először megnézzük, hogy az almappákban/fájlokban van-e közvetlen találat
            matches: list[tuple[int, TorrentFileInfo]] = []
            for child in node.children.values():
                matches.extend(
                    self._traverse_tree(
                        child,
                        folder_season,
                    )
                )

            if matches:
                return matches

            # Csak ha a gyermekelemek nem adtak konkrét találatot, akkor vizsgáljuk,
            # hogy maga a mappa képviseli-e a keresett epizódot (pl. S01E01 nevű mappa egy videóval)
            folder_season_ok = (
                folder_season in self.target_seasons
                if folder_season is not None
                else (self.series.season == 1 or 1 in self.target_seasons)
            )
            if (
                folder_season_ok
                and episodes
                and len(episodes) == 1
                and (
                    episodes[0] in self.alt_episodes_set
                    or (episodes[0] == self.series.episode and folder_season_ok)
                )
            ):
                folder_priority = 2 if episodes[0] == self.series.episode and folder_season_ok else 1
                return [(folder_priority, f) for f in self._get_all_files_in_folder(node)]

            return []

    def _episode_match_priority(
        self,
        file_info: TorrentFileInfo,
        file_season: int | None,
        seasons: list[int],
        episodes: list[int],
    ) -> int:
        """Találati prioritás: 0 = nincs egyezés, 1 = abszolút fallback, 2 = közvetlen évad+epizód."""
        if not self.series or not episodes:
            return 0

        # 1. Relatív epizód közvetlen egyezése a megfelelő évadban (pl. S02E01 vagy Season 2 mappában "01.mkv")
        if self.series.episode in episodes:
            if file_season is not None:
                if file_season in self.target_seasons:
                    return 2
            elif seasons:
                if any(s in self.target_seasons for s in seasons):
                    return 2
            else:
                # Nincs megadva évad sehol (pl. "Anime - 02.mkv") -> csak akkor egyezhet,
                # ha az 1. évadot keressük!
                if self.series.season == 1 or 1 in self.target_seasons:
                    return 2

        # 3. Alternatív évad és epizód párok egyezése (pl. One Piece S21E01 amikor S1E892 a kérés)
        if self.alt_seasons_set and self.alt_episodes_set:
            if any(e in self.alt_episodes_set for e in episodes):
                if file_season is not None:
                    if file_season in self.alt_seasons_set:
                        return 2
                elif seasons:
                    if any(s in self.alt_seasons_set for s in seasons):
                        return 2
                else:
                    if 1 in self.alt_seasons_set:
                        return 2

        # 2. Abszolút epizódszámozás egyezése (pl. anime: Ep 39, vagy évadmappa nélküli csomagban az Ep 13, ami valójában S02E01)
        # Csak akkor engedjük, ha nincsenek alternatív évadpárok (azokat a 3. pont kezeli).
        # Ha a fájlnév kifejezetten megadja az évadot (pl. S06E08, S07E08, S01E08), ha a fájl a
        # keresett, nem első évad mappájában van (Noragami S02/13), vagy ha egy több évadmappából
        # álló csomag (pl. Family Guy Season 1..8) későbbi évadmappájában van, a számozás relatív!
        if (
            not self.alt_seasons_set
            and self.alt_episodes_set
            and any(alt in self.alt_episodes_set for alt in episodes)
        ):
            if seasons and any(s > 0 for s in seasons):
                return 0
            if file_season is not None and file_season > 1 and (
                file_season in self.target_seasons or self._is_multiseason_folder_pack
            ):
                return 0
            return 1

        return 0

    def _is_episode_match(
        self,
        file_info: TorrentFileInfo,
        file_season: int | None,
        seasons: list[int],
        episodes: list[int],
    ) -> bool:
        return (
            self._episode_match_priority(
                file_info=file_info,
                file_season=file_season,
                seasons=seasons,
                episodes=episodes,
            )
            > 0
        )

    def resolve_matches(self) -> list[TorrentFileInfo]:
        if not self.valid_files:
            return []

        # Filmek esetén: csak visszaadjuk a legnagyobbat
        if not self.series:
            return [self._get_largest_video_file(self.valid_files)]

        # Torrent root feldolgozása (gyökér kontextus) egyszer
        torrent_seasons, torrent_episodes = SeriesParser(self.torrent_info.name).parse(
            allow_standalone_episode=False
        )

        if torrent_seasons:
            season_allowed = any(s in self.target_seasons for s in torrent_seasons)
            # Ha a torrent évada nem egyezik a célévaddal, de a torrent neve konkrétan egy abszolút
            # epizódot jelöl, vagy egy teljes pakk (nincs konkrét epizód a torrent nevében), engedélyezzük.
            # DE ha a torrent címében explicit más évad és más epizód van (pl. S01E02 mikor S03E02-t keresünk),
            # akkor nem engedélyezzük!
            if not season_allowed and self.alt_episodes_set:
                if torrent_episodes and any(
                    ep in self.alt_episodes_set for ep in torrent_episodes
                ):
                    season_allowed = True
                elif not torrent_episodes:
                    season_allowed = True
            if not season_allowed and 0 in self.target_seasons and not torrent_episodes:
                season_allowed = True
            if not season_allowed:
                return []

        # Early optimization: Ha a torrent címe maga egyetlen konkrét epizódot jelöl és egyetlen fájl
        if (
            len(self.valid_files) == 1
            and torrent_episodes
            and len(torrent_episodes) == 1
        ):
            ep = torrent_episodes[0]
            is_absolute_match = ep in self.alt_episodes_set
            season_ok = (
                any(s in self.target_seasons for s in torrent_seasons)
                if torrent_seasons
                else (self.series.season == 1 or 1 in self.target_seasons)
            )
            is_relative_match = ep == self.series.episode and season_ok

            is_alt_pair_match = False
            if self.alt_seasons_set and self.alt_episodes_set:
                alt_season_ok = (
                    any(s in self.alt_seasons_set for s in torrent_seasons)
                    if torrent_seasons
                    else (1 in self.alt_seasons_set)
                )
                if ep in self.alt_episodes_set and alt_season_ok:
                    is_alt_pair_match = True

            if is_absolute_match or is_relative_match or is_alt_pair_match:
                return [self._get_largest_video_file(self.valid_files)]
            else:
                return []

        # Fa felépítése
        folder_seasons = {
            fs
            for f in self.valid_files
            if (fs := self._extract_folder_season(f.path)) is not None and fs > 0
        }
        self._is_multiseason_folder_pack = len(folder_seasons) >= 2

        root_node = self._build_tree()

        inherited_season = torrent_seasons[0] if len(torrent_seasons) == 1 else None

        raw_matches: list[tuple[int, TorrentFileInfo]] = []

        for child in root_node.children.values():
            raw_matches.extend(
                self._traverse_tree(
                    child,
                    inherited_season,
                )
            )

        if not raw_matches:
            return []

        # A közvetlen (évad, epizód) egyezések (2) mindig megelőzik az abszolút fallback (1) találatokat.
        best_priority = max(prio for prio, _ in raw_matches)
        deduped: list[TorrentFileInfo] = []
        seen: set[int] = set()
        for prio, match in raw_matches:
            if prio == best_priority and match.index not in seen:
                seen.add(match.index)
                deduped.append(match)
        return deduped

    def resolve(self) -> TorrentFileInfo | None:
        matches = self.resolve_matches()
        if matches:
            return self._get_largest_video_file(matches)
        return None

    def resolve_subtitles(
        self,
        target_video_file: TorrentFileInfo,
    ) -> list[TorrentFileInfo]:
        """
        Feloldja a megadott videófájlhoz tartozó feliratfájlokat a torrentből.
        """
        subtitle_files = [
            f
            for f in self.torrent_info.files
            if is_subtitle_file(f.name) and not is_sample(f.name)
        ]
        if not subtitle_files:
            return []

        # Ha normál évadot keresünk (nem a 0. évadot), kiszűrjük az extrák mappában lévő feliratokat
        if 0 not in self.target_seasons:
            subtitle_files = [
                f
                for f in subtitle_files
                if not any(is_extra_folder(part) for part in f.path.split("/")[:-1])
                and not is_extra_file(f.name)
            ]

        # 1. eset: Ha a torrentben csak 1 videófájl van (film vagy egyetlen epizód)
        if len(self.valid_files) <= 1:
            return subtitle_files

        # 2. eset: Több fájlos torrent (pakk) - a feliratokat a konkrét videófájlhoz illesztjük
        video_stem = target_video_file.name.rsplit(".", 1)[0].lower()
        clean_video_stem = _CLEAN_STEM_REGEX.sub("", video_stem).strip()
        video_folder_season = self._extract_folder_season(target_video_file.path)

        matched: list[TorrentFileInfo] = []

        # 2/a. Név/stem egyezés (pl. video.mkv -> video.ass, video.hun.ass, video [HunSub].ass)
        for sub in subtitle_files:
            sub_folder_season = self._extract_folder_season(sub.path)
            if (
                video_folder_season is not None
                and sub_folder_season is not None
                and sub_folder_season != video_folder_season
            ):
                continue

            sub_stem = sub.name.rsplit(".", 1)[0].lower()
            clean_sub_stem = _CLEAN_STEM_REGEX.sub("", sub_stem).strip()

            is_exact = clean_sub_stem == clean_video_stem or sub_stem == video_stem
            is_prefix = False
            if not is_exact and clean_video_stem:
                for stem in (sub_stem, clean_sub_stem):
                    if stem.startswith(clean_video_stem):
                        remainder = stem[len(clean_video_stem) :]
                        if not remainder or remainder[0] in " ._-[(":
                            is_prefix = True
                            break

            if not is_exact and not is_prefix:
                continue

            # Ha nem 1:1 fájlnév-törzs egyezés és van célzott epizód, ellenőrizzük, hogy nem más epizódot jelöl-e
            if sub_stem != video_stem and self.series and self.series.episode is not None:
                _, sub_episodes = SeriesParser(sub.name).parse()
                if sub_episodes:
                    target_eps = self.target_episodes
                    is_ep_match = any(e in target_eps for e in sub_episodes) or (
                        bool(self.alt_episodes_set)
                        and any(e in self.alt_episodes_set for e in sub_episodes)
                    )
                    if not is_ep_match:
                        continue

            matched.append(sub)

        if matched:
            return self._deduplicate_subtitles(matched)

        # 2/b. Epizódszám szerinti egyezés sorozatoknál (pl. Subs/01.ass vagy Subs/Noragami - 01.ass)
        if self.series and self.series.episode is not None:
            target_eps = self.target_episodes
            target_seas = self.target_seasons
            folder_season_cache: dict[str, int | None] = {}

            for sub in subtitle_files:
                sub_dir = sub.path.rsplit("/", 1)[0] if "/" in sub.path else ""
                if sub_dir in folder_season_cache:
                    sub_folder_season = folder_season_cache[sub_dir]
                else:
                    sub_parts = sub_dir.split("/") if sub_dir else []
                    sub_folder_season = None
                    for part in sub_parts:
                        p_seas, _ = SeriesParser(part).parse(allow_standalone_episode=False)
                        if p_seas and len(p_seas) == 1:
                            sub_folder_season = p_seas[0]
                            break
                    folder_season_cache[sub_dir] = sub_folder_season

                if (
                    sub_folder_season is not None
                    and sub_folder_season not in target_seas
                ):
                    continue

                sub_seasons, sub_episodes = SeriesParser(sub.name).parse(
                    context_seasons=[sub_folder_season]
                    if sub_folder_season
                    else list(target_seas)
                )
                if not sub_episodes:
                    continue

                is_ep_match = any(e in target_eps for e in sub_episodes)
                if self.alt_episodes_set and any(
                    e in self.alt_episodes_set for e in sub_episodes
                ):
                    is_ep_match = True

                if is_ep_match:
                    if sub_seasons:
                        if any(s in target_seas for s in sub_seasons):
                            matched.append(sub)
                    elif sub_folder_season is not None:
                        if sub_folder_season in target_seas:
                            matched.append(sub)
                    else:
                        matched.append(sub)

        return self._deduplicate_subtitles(matched)

    @staticmethod
    def _extract_folder_season(path: str) -> int | None:
        folder_season: int | None = None
        for part in path.split("/")[:-1]:
            if is_extra_folder(part):
                return 0
            p_seas, _ = SeriesParser(part).parse(allow_standalone_episode=False)
            if p_seas and len(p_seas) == 1:
                folder_season = p_seas[0]
            elif not p_seas:
                lead_match = re.match(r"^0*([1-9]\d?)[ ._\-]+", part.strip())
                if lead_match:
                    folder_season = int(lead_match.group(1))
        return folder_season

    @staticmethod
    def _deduplicate_subtitles(subtitles: list[TorrentFileInfo]) -> list[TorrentFileInfo]:
        deduped: list[TorrentFileInfo] = []
        seen: set[int] = set()
        for f in subtitles:
            if f.index not in seen:
                seen.add(f.index)
                deduped.append(f)
        return deduped

