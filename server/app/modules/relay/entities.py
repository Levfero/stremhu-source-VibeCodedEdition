from __future__ import annotations

import asyncio
import itertools
import math
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

import anyio

if TYPE_CHECKING:
    from app.modules.relay.service import RelayService

import libtorrent as libtorrent
from fastapi import Request

from app.common.async_utils import fire_and_forget
from app.common.constants import (
    CHUNK_SIZE,
    PRIO_0,
)
from app.common.logger import logger
from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import TorrentFileInfo, TorrentInfo, has_video_extension
from app.config import config
from app.modules.relay.schemas import cache_total_size
from app.modules.torrent_streams.utils.next_episode_resolver import (
    resolve_next_episode_file,
    resolve_next_episode_series,
)
from app.modules.torrent_streams.utils.resolver_helpers import detect_subtitle_language
from app.modules.torrent_streams.utils.stream_file_resolver import StreamFileResolver

_WATCH_PROGRESS_MAX = 64
_WATCH_PROGRESS_TTL_SECONDS = 6 * 3600.0
_PREFETCH_ATTEMPTED_MAX = 256
_PREFETCH_DEADLINE_STEP_MS = 1000
_SEQ_TOLERANCE_BYTES = 4 * 1024 * 1024
_TAIL_PROBE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class NextEpisodePrefetchPlan:
    """Korlátos, csak darabokat tartalmazó előtöltési terv; a loop és a worker is olvassa."""

    playback_id: str
    file_index: int
    pieces: tuple[int, ...]
    source_file_index: int | None = None


@dataclass
class _WatchProgress:
    """Playbackenkénti nézési előrehaladás (Fix 1): nem Stream-enként."""

    first_seen_at: float
    delivered_bytes: int
    highest_seq_byte: int


class Torrent:
    def __init__(
        self,
        torrent_handle: libtorrent.torrent_handle,
        torrent_info: TorrentInfo,
        service: RelayService,
        default_priority: int,
    ):
        self.torrent_handle = torrent_handle
        self.torrent_info = torrent_info
        self.service = service

        self.info_hash = torrent_info.info_hash
        self.name = torrent_info.name
        self.total_size = torrent_info.size
        # A RelayTorrent poll a metaadat nélküli natív hívás helyett innen olvashat.
        cache_total_size(self.info_hash, self.total_size)

        self.piece_size = torrent_info.piece_size
        self.piece_count = math.ceil(self.total_size / self.piece_size) if self.piece_size else 0

        self.critical_piece_count = max(
            1,
            min(
                math.ceil((1024 * 1024) / self.piece_size),
                2,
            ),
        )

        self.prefetch_piece_count = self.critical_piece_count * 4

        self._default_piece_priority = default_priority

        self._current_piece_priority = default_priority

        self._last_applied_limit: int | None = None
        self._last_applied_handle: libtorrent.torrent_handle | None = None

        self._active_deadlines: dict[int, int] = {}

        # Next-episode prefetch állapot: a loop (note_watch_progress) és a worker
        # (priority_manager/get_deadlines) is írja; rövid zárral védve (Fix 5).
        self._prefetch_lock = threading.Lock()
        self._watch_progress: dict[tuple[str, int], _WatchProgress] = {}
        self._prefetch_plan: NextEpisodePrefetchPlan | None = None
        self._prefetch_pieces: set[int] = set()
        self._prefetch_attempted: dict[tuple[str, int], None] = {}
        self._prefetch_grace_until: float | None = None

        self.files: dict[int, File] = {}

        for file_info in torrent_info.files:
            self.files[file_info.index] = File(
                file_info=file_info,
                torrent=self,
            )

    @property
    def has_active_streams(self) -> bool:
        return any(file.has_active_streams for file in self.files.values())

    @property
    def is_prefetch_active(self) -> bool:
        return getattr(self, "_prefetch_plan", None) is not None

    def _schedule_prefetch_grace_wakeup(self, delay_seconds: float) -> None:
        schedule = getattr(self.service, "schedule_prefetch_grace_wakeup", None)
        if schedule is not None:
            schedule(self.info_hash, delay_seconds)

    def _cancel_prefetch_grace_wakeup(self) -> None:
        cancel = getattr(self.service, "cancel_prefetch_grace_wakeup", None)
        if cancel is not None:
            cancel(self.info_hash)

    def _update_prioritize_pieces(self, priority: int) -> None:
        priorities = self.torrent_handle.piece_priorities()
        self.torrent_handle.prioritize_pieces([priority] * len(priorities))
        self._current_piece_priority = priority

    def priority_manager(self):
        try:
            has_streams = self.has_active_streams
            if self._prefetch_plan is not None:
                if has_streams:
                    clear_wakeup = False
                    with self._prefetch_lock:
                        if getattr(self, "_prefetch_grace_until", None) is not None:
                            self._prefetch_grace_until = None
                            clear_wakeup = True
                        plan = self._prefetch_plan
                        if (
                            plan is not None
                            and plan.source_file_index is not None
                            and not (
                                (src := self.files.get(plan.source_file_index)) is not None
                                and src.has_active_streams
                            )
                            and not (
                                (dst := self.files.get(plan.file_index)) is not None
                                and dst.has_active_streams
                            )
                        ):
                            # A lejátszó egy másik, a tervtől független epizódra váltott: az elavult terv törlődik.
                            self._prefetch_plan = None
                            self._prefetch_grace_until = None
                            clear_wakeup = True
                    if clear_wakeup:
                        self._cancel_prefetch_grace_wakeup()
                else:
                    grace_seconds = config.next_episode_prefetch_grace_seconds
                    if grace_seconds <= 0.0:
                        with self._prefetch_lock:
                            self._prefetch_plan = None
                            self._prefetch_grace_until = None
                        self._cancel_prefetch_grace_wakeup()
                    else:
                        now = time.monotonic()
                        arm_delay: float | None = None
                        cancel_wakeup = False
                        with self._prefetch_lock:
                            if self._prefetch_plan is not None:
                                grace_until = getattr(self, "_prefetch_grace_until", None)
                                if grace_until is None:
                                    # A lejátszó a LAN-on a fájl végéig pufferelt, vagy két Range-kérés
                                    # között szünet van: a már rögzített, korlátos terv legfeljebb
                                    # grace_seconds ideig töltheti még le a darabjait.
                                    self._prefetch_grace_until = now + grace_seconds
                                    arm_delay = grace_seconds
                                elif now >= grace_until:
                                    self._prefetch_plan = None
                                    self._prefetch_grace_until = None
                                    cancel_wakeup = True
                        if arm_delay is not None:
                            self._schedule_prefetch_grace_wakeup(arm_delay)
                        elif cancel_wakeup:
                            self._cancel_prefetch_grace_wakeup()

            plan_was_active = self._prefetch_plan is not None
            if (has_streams or plan_was_active) and self._current_piece_priority != PRIO_0:
                self._update_prioritize_pieces(PRIO_0)

            self.service.apply_torrent_connection_policy(self)

            target_deadlines = self.get_deadlines()

            restore_priority = config.relay_readahead_policy in ("window", "focus", "startfocus")
            with self._prefetch_lock:
                prefetch_pieces = frozenset(self._prefetch_pieces)
            for piece_index in list(self._active_deadlines.keys()):
                if piece_index not in target_deadlines:
                    self.torrent_handle.reset_piece_deadline(piece_index)
                    self._active_deadlines.pop(piece_index)
                    if (
                        restore_priority or piece_index in prefetch_pieces
                    ) and not self.torrent_handle.have_piece(piece_index):
                        # G0: a reset_piece_deadline a be nem fejezett darabot 1-es prioritáson hagyja;
                        # tekerés után a régi ablak így tovább töltődne. Visszaállítjuk a háttérértékre.
                        self.torrent_handle.piece_priority(piece_index, self._current_piece_priority)

            for piece_index, deadline in target_deadlines.items():
                self.torrent_handle.set_piece_deadline(
                    piece_index,
                    deadline,
                )
                self._active_deadlines[piece_index] = deadline

            if (
                not has_streams
                and self._prefetch_plan is None
                and self._current_piece_priority != self._default_piece_priority
            ):
                self._update_prioritize_pieces(self._default_piece_priority)

            if plan_was_active and self._prefetch_plan is None:
                # Ha a get_deadlines() most zárta le a befejezett tervet, azonnal álljon vissza a kapcsolati keret.
                self.service.apply_torrent_connection_policy(self)

            if self._prefetch_plan is None and self._prefetch_pieces:
                # A terv lezárult, és a prioritások visszaálltak: a darabok már nem az előtöltéshez tartoznak.
                with self._prefetch_lock:
                    if self._prefetch_plan is None:
                        self._prefetch_pieces.clear()

        except Exception:
            logger.exception("Hiba történt a prioritáskezelőben.")

    def update_default_priority(
        self,
        priority: int,
    ) -> None:
        self._default_piece_priority = priority
        self.service.trigger_priority_update(self.info_hash)

    def _cap_prefetch_attempted(self) -> None:
        # Beszúrási sorrendű dict: a legrégibb kulcs először esik ki (FIFO).
        while len(self._prefetch_attempted) > _PREFETCH_ATTEMPTED_MAX:
            self._prefetch_attempted.pop(next(iter(self._prefetch_attempted)), None)

    def note_watch_progress(
        self,
        *,
        playback_id: str,
        file: File,
        series_info: SeriesInfo | None,
        imdb_id: str | None,
        range_start_byte: int,
        delivered_bytes: int,
        now: float,
    ) -> None:
        """Nézési előrehaladás playbackenként (Fix 1 + 1. jegyzet).

        A szigorú szekvencia-ellenőrzés nem zárja ki véglegesen az előtöltést:
        resume/seek után, ha a kumulatív kiszolgált bájt eléri a ``min_bytes``-t
        és az eltelt idő a ``min_seconds``-t, a further play előrehaladást hoz.
        A kis, fájlvég közeli indító tail-próbákat (még a min-küszöbök alatt)
        figyelmen kívül hagyjuk. A terv epizódonként legfeljebb egyszer indul.
        """
        if not config.next_episode_prefetch or series_info is None or not file.is_video:
            return
        key = (playback_id, file.file_info.index)
        with self._prefetch_lock:
            # TTL-pruning (5. jegyzet): a lejárt megfigyelések kidőlnek, nem csak a max-szám.
            for stale_key in [
                k for k, p in self._watch_progress.items()
                if now - p.first_seen_at > _WATCH_PROGRESS_TTL_SECONDS
            ]:
                self._watch_progress.pop(stale_key, None)
            prog = self._watch_progress.get(key)
            if prog is None:
                if len(self._watch_progress) >= _WATCH_PROGRESS_MAX:
                    self._watch_progress.pop(next(iter(self._watch_progress)), None)
                prog = _WatchProgress(first_seen_at=now, delivered_bytes=0, highest_seq_byte=-1)
                self._watch_progress[key] = prog
            prog.delivered_bytes += delivered_bytes
            # 3. jegyzet: a kis, fájlvég közeli próbát soha nem használjuk highest_seq_byte-höz,
            # amíg az valódi nézés még nem ért oda a fájlvéghez (akkor sem, ha -1).
            near_eof_reached = (
                prog.highest_seq_byte >= file.size - _TAIL_PROBE_BYTES - _SEQ_TOLERANCE_BYTES
            )
            tail_probe = (
                range_start_byte + _TAIL_PROBE_BYTES >= file.size
                and delivered_bytes <= _TAIL_PROBE_BYTES
                and not near_eof_reached
            )
            if tail_probe:
                prog.delivered_bytes -= delivered_bytes
                return
            seq_end = range_start_byte + delivered_bytes
            if (
                prog.highest_seq_byte < 0
                or range_start_byte <= prog.highest_seq_byte + _SEQ_TOLERANCE_BYTES
                or (
                    prog.delivered_bytes >= config.next_episode_prefetch_min_bytes
                    and now - prog.first_seen_at >= config.next_episode_prefetch_min_seconds
                )
            ):
                prog.highest_seq_byte = max(prog.highest_seq_byte, seq_end)
        progress_ratio = min(1.0, prog.highest_seq_byte / file.size) if file.size else 0.0
        if (
            progress_ratio < config.next_episode_prefetch_threshold
            or prog.delivered_bytes < config.next_episode_prefetch_min_bytes
            or now - prog.first_seen_at < config.next_episode_prefetch_min_seconds
            or self._prefetch_plan is not None
            or key in self._prefetch_attempted
        ):
            return
        # A névfeldolgozáson és a feliratos darabokon NE tartsuk a zárat (5. jegyzet).
        next_file = resolve_next_episode_file(self.torrent_info, file.file_info, series_info, imdb_id)
        if next_file is not None and next_file.index in self.files:
            next_series = resolve_next_episode_series(
                self.torrent_info, next_file, series_info, imdb_id
            )
            subtitle_pieces = self.files[next_file.index].get_matched_subtitle_pieces(
                series_info=next_series,
                imdb_id=imdb_id,
            )
        else:
            subtitle_pieces = set()
        with self._prefetch_lock:
            self._prefetch_attempted[key] = None
            self._cap_prefetch_attempted()
            if next_file is None:
                return
            # Újra-ellenőrzés zárlaton belül: a terv/élő streamek közben változhatnak.
            if self._prefetch_plan is not None or not self.has_active_streams:
                return
            head_pieces = min(
                math.ceil(config.next_episode_prefetch_head_bytes / self.piece_size),
                config.next_episode_prefetch_max_pieces,
            )
            # 4. jegyzet: a head-tartomány soha ne lógjon át a következő fájl végén.
            head_end = min(next_file.start_piece_index + head_pieces, next_file.end_piece_index + 1)
            # Indításkritikus prioritási sorrend: első darab -> utolsó peremdarab (MKV Cues / MP4 moov)
            # -> párosított feliratdarabok -> a fájl elejének többi darabja, sorrendben.
            ordered_pieces = tuple(
                dict.fromkeys(
                    (
                        next_file.start_piece_index,
                        next_file.end_piece_index,
                        *sorted(subtitle_pieces),
                        *range(next_file.start_piece_index + 1, head_end),
                    )
                )
            )
            self._prefetch_plan = NextEpisodePrefetchPlan(
                playback_id=playback_id,
                file_index=next_file.index,
                pieces=ordered_pieces,
                source_file_index=file.file_info.index,
            )
            self._prefetch_pieces = set(self._prefetch_plan.pieces)
            self._prefetch_grace_until = None
        self.service.trigger_priority_update(self.info_hash)

    def get_deadlines(self) -> dict[int, int]:
        start_policy = config.relay_start_policy
        readahead_policy = config.relay_readahead_policy
        # Az új policy-k frissítésenként egyetlen darabtérkép-lekérdezést használnak (G0: a
        # darabonkénti have_piece natív hívás ~55 µs); a legacy út változatlan.
        have = (
            self._piece_bitfield()
            if start_policy != "legacy" or readahead_policy != "legacy"
            else None
        )

        target_deadlines: dict[int, int] = {}

        for file in self.files.values():
            if not file.has_active_streams:
                continue

            if start_policy == "graded" and have is not None:
                self._set_graded_boundary_deadlines(file, have, target_deadlines)
            elif start_policy == "edges" and have is not None:
                self._set_edge_deadlines(file, have, target_deadlines)
            else:
                self._set_file_boundary_priorities(file, target_deadlines)
            self._set_matched_subtitle_priorities(file, target_deadlines)

            for stream in list(file.streams.values()):
                if stream.is_destroying:
                    continue
                if readahead_policy == "window" and have is not None:
                    self._set_window_deadlines(stream, file, have, target_deadlines)
                elif readahead_policy == "upstream" and have is not None:
                    self._set_upstream_stream_deadlines(stream, file, have, target_deadlines)
                elif readahead_policy == "focus" and have is not None:
                    self._set_focus_stream_deadlines(stream, file, have, target_deadlines)
                elif readahead_policy == "startfocus" and have is not None:
                    self._set_focus_stream_deadlines(
                        stream, file, have, target_deadlines, only_first_piece=True
                    )
                else:
                    self._set_legacy_stream_deadlines(stream, file, target_deadlines)

        plan = self._prefetch_plan
        if plan is not None:
            target_file = self.files.get(plan.file_index)
            if target_file is not None and target_file.has_active_streams:
                # A következő epizód elindult: a normál mechanizmus veszi át a darabjait.
                with self._prefetch_lock:
                    if self._prefetch_plan is plan:
                        self._prefetch_plan = None
                        self._prefetch_grace_until = None
                self._cancel_prefetch_grace_wakeup()
            else:
                if have is not None and all(have[piece] for piece in plan.pieces):
                    # 5. jegyzet: a befejezett terv nem blokkol egy másik nézőt ugyanazon a packon.
                    with self._prefetch_lock:
                        if self._prefetch_plan is plan:
                            self._prefetch_plan = None
                            self._prefetch_grace_until = None
                    self._cancel_prefetch_grace_wakeup()
                elif have is not None:
                    # Csak az azonnali lejátszási pufferre nézünk (a meglévő have bitfielden),
                    # MINDEN aktív streamre, nem darabonkénti natív hívással (Fix 2 + 5. jegyzet).
                    healthy = True
                    for gate_file in self.files.values():
                        if not gate_file.has_active_streams:
                            continue
                        for gate_stream in list(gate_file.streams.values()):
                            if gate_stream.is_destroying:
                                continue
                            gate_end = min(
                                gate_file.end_piece_index,
                                gate_stream.current_stream_piece + self.critical_piece_count - 1,
                            )
                            if not all(
                                have[piece]
                                for piece in range(
                                    gate_stream.current_stream_piece, gate_end + 1
                                )
                            ):
                                healthy = False
                    if healthy:
                        base = (max(target_deadlines.values()) if target_deadlines else 0) + 2000
                        for offset, piece_index in enumerate(plan.pieces):
                            if not have[piece_index]:
                                target_deadlines[piece_index] = base + offset * _PREFETCH_DEADLINE_STEP_MS

        return target_deadlines

    def _piece_bitfield(self) -> list[bool] | None:
        """A torrent darabtérképe egy natív hívással; hibánál vagy eltérő hossznál a legacy út fut."""
        try:
            status = self.torrent_handle.status(libtorrent.status_flags_t.query_pieces)
            pieces = [bool(piece) for piece in status.pieces]
        except Exception:
            return None
        return pieces if len(pieces) == getattr(self, "piece_count", None) else None

    def _set_legacy_stream_deadlines(
        self,
        stream: Stream,
        file: File,
        target_deadlines: dict[int, int],
    ) -> None:
        pieces_to_fetch: list[tuple[int, int]] = []

        for piece_index in range(
            stream.current_stream_piece, file.end_piece_index + 1
        ):
            if not self.torrent_handle.have_piece(piece_index):
                distance = piece_index - stream.current_stream_piece
                pieces_to_fetch.append((piece_index, distance))
                if len(pieces_to_fetch) >= self.prefetch_piece_count:
                    break

        if len(pieces_to_fetch) < self.prefetch_piece_count:
            distance_to_end_of_file = (
                file.end_piece_index - stream.current_stream_piece
            ) + 1

            for piece_index in range(
                file.start_piece_index, stream.current_stream_piece
            ):
                if not self.torrent_handle.have_piece(piece_index):
                    piece_distance = distance_to_end_of_file + (
                        piece_index - file.start_piece_index
                    )
                    pieces_to_fetch.append((piece_index, piece_distance))
                    if len(pieces_to_fetch) >= self.prefetch_piece_count:
                        break

        for piece_index, piece_distance in pieces_to_fetch:
            if piece_index == stream.current_stream_piece:
                deadline = 0
            elif piece_distance == 1:
                deadline = 300
            else:
                deadline = 1000 + (piece_distance * 500)

            if (
                piece_index not in target_deadlines
                or deadline < target_deadlines[piece_index]
            ):
                target_deadlines[piece_index] = deadline

    def _set_window_deadlines(
        self,
        stream: Stream,
        file: File,
        have: list[bool],
        target_deadlines: dict[int, int],
    ) -> None:
        """SP01: bájtalapú, korlátos előtöltési ablak, darabméret-független határidőkkel.

        A sorrend és a fájlvégi körbefordulás a legacy úttal azonos. Az ablak
        ``relay_readahead_bytes`` (legalább 4, legfeljebb ``relay_readahead_max_pieces`` darab),
        a határidő a bájtban mért távolságból, ``relay_readahead_assumed_rate_bytes`` sebességgel.
        """
        window = min(
            config.relay_readahead_max_pieces,
            max(4, math.ceil(config.relay_readahead_bytes / self.piece_size)),
        )
        ms_per_byte = 1000 / config.relay_readahead_assumed_rate_bytes
        current = stream.current_stream_piece
        distance_to_end_of_file = (file.end_piece_index - current) + 1
        candidates = itertools.chain(
            ((index, index - current) for index in range(current, file.end_piece_index + 1)),
            (
                (index, distance_to_end_of_file + (index - file.start_piece_index))
                for index in range(file.start_piece_index, current)
            ),
        )
        fetched = 0
        for piece_index, distance in candidates:
            if have[piece_index]:
                continue
            if distance == 0:
                deadline = 0
            elif distance == 1:
                deadline = 300
            else:
                deadline = 1000 + int(distance * self.piece_size * ms_per_byte)
            if piece_index not in target_deadlines or deadline < target_deadlines[piece_index]:
                target_deadlines[piece_index] = deadline
            fetched += 1
            if fetched >= window:
                break

    def _set_upstream_stream_deadlines(
        self,
        stream: Stream,
        file: File,
        have: list[bool],
        target_deadlines: dict[int, int],
    ) -> None:
        """GSP02-v2 jelölt: a legacy ablak (darabszám, körbefordulás), az upstream határidő-képletével.

        ``s4pp1/stremhu-source@8c99c7d``: az aktuális darab 0 ms, a többi ``2000 + 1000·d`` ms.
        """
        current = stream.current_stream_piece
        distance_to_end_of_file = (file.end_piece_index - current) + 1
        candidates = itertools.chain(
            ((index, index - current) for index in range(current, file.end_piece_index + 1)),
            (
                (index, distance_to_end_of_file + (index - file.start_piece_index))
                for index in range(file.start_piece_index, current)
            ),
        )
        fetched = 0
        for piece_index, distance in candidates:
            if have[piece_index]:
                continue
            deadline = 0 if piece_index == current else 2000 + distance * 1000
            if piece_index not in target_deadlines or deadline < target_deadlines[piece_index]:
                target_deadlines[piece_index] = deadline
            fetched += 1
            if fetched >= self.prefetch_piece_count:
                break

    def _set_focus_stream_deadlines(
        self,
        stream: Stream,
        file: File,
        have: list[bool],
        target_deadlines: dict[int, int],
        only_first_piece: bool = False,
    ) -> None:
        """GSP02-v3/v4 jelölt: a lejátszó által várt darab kizárólagos elsőbbsége.

        ``only_first_piece`` (``startfocus``): csak a stream első darabjára (indulás, illetve
        tekerés utáni első darab) érvényes; a ``focus`` minden várt darabra, ami a gsp02-v3
        szerint egyesével töltéshez és akadáshoz vezet.

        Ha a stream aktuális darabja még hiányzik, csak az kap határidőt (0 ms), így minden
        peer azon dolgozik (a diagnózis szerint különben a következő darabbal osztozik a
        sávszélességen). Ha megvan, a legacy ablak fut (azonos darabszám, körbefordulás és
        határidők: 300 ms, majd ``1000 + 500·d``). Az ablakból kieső darab a háttérprioritásra
        áll vissza (``priority_manager``).
        """
        current = stream.current_stream_piece
        exclusive = not have[current] and (
            not only_first_piece or current == stream.stream_start_piece_index
        )
        if exclusive:
            target_deadlines[current] = 0
            return
        distance_to_end_of_file = (file.end_piece_index - current) + 1
        candidates = itertools.chain(
            ((index, index - current) for index in range(current, file.end_piece_index + 1)),
            (
                (index, distance_to_end_of_file + (index - file.start_piece_index))
                for index in range(file.start_piece_index, current)
            ),
        )
        fetched = 0
        for piece_index, distance in candidates:
            if have[piece_index]:
                continue
            if distance == 0:
                deadline = 0
            elif distance == 1:
                deadline = 300
            else:
                deadline = 1000 + distance * 500
            if piece_index not in target_deadlines or deadline < target_deadlines[piece_index]:
                target_deadlines[piece_index] = deadline
            fetched += 1
            if fetched >= self.prefetch_piece_count:
                break

    def _set_edge_deadlines(
        self,
        file: File,
        have: list[bool],
        target_deadlines: dict[int, int],
    ) -> None:
        """GSP02-v2 jelölt: csak a fájl első és utolsó darabja sürgős (az upstream 1+1 viselkedése)."""
        for piece_index in {file.start_piece_index, file.end_piece_index}:
            if not have[piece_index]:
                target_deadlines[piece_index] = 0

    def _set_graded_boundary_deadlines(
        self,
        file: File,
        have: list[bool],
        target_deadlines: dict[int, int],
    ) -> None:
        """SP02: a fájl eleje és vége bájtkorlátosan, fokozatos határidővel.

        Csak az aktuális streamdarab kap 0 ms-ot (az ablakból). A fájl elejét az ablak
        adja, ha a stream ott indul; különben 1000 ms-tól fokozatos. A fájl vége: az utolsó
        darab 200 ms, a többi 1000 ms-tól fokozatosan, ``relay_tail_bytes`` erejéig.
        """
        total = file.end_piece_index - file.start_piece_index + 1
        head = min(total, max(1, math.ceil(config.relay_head_bytes / self.piece_size)))
        tail = min(total, max(1, math.ceil(config.relay_tail_bytes / self.piece_size)))
        starts_in_head = any(
            not stream.is_destroying
            and stream.current_stream_piece < file.start_piece_index + head
            for stream in file.streams.values()
        )

        def offer(piece_index: int, deadline: int) -> None:
            if have[piece_index]:
                return
            if piece_index not in target_deadlines or deadline < target_deadlines[piece_index]:
                target_deadlines[piece_index] = deadline

        if not starts_in_head:
            for i in range(head):
                offer(file.start_piece_index + i, 1000 + 200 * i)
        for i in range(tail):
            offer(file.end_piece_index - i, 200 if i == 0 else 1000 + 200 * i)

    def _set_file_boundary_priorities(
        self,
        file: File,
        target_deadlines: dict[int, int],
    ) -> None:
        total_pieces = file.end_piece_index - file.start_piece_index + 1
        boundary_count = min(3, total_pieces // 2) if total_pieces > 1 else 1
        for i in range(boundary_count):
            start_p = file.start_piece_index + i
            end_p = file.end_piece_index - i
            if not self.torrent_handle.have_piece(start_p):
                target_deadlines[start_p] = 0
            if not self.torrent_handle.have_piece(end_p):
                target_deadlines[end_p] = 0

    def _set_matched_subtitle_priorities(
        self,
        file: File,
        target_deadlines: dict[int, int],
    ) -> None:
        series_info: SeriesInfo | None = None
        imdb_id: str | None = None
        for stream in list(file.streams.values()):
            if getattr(stream, "is_destroying", False):
                continue
            stream_series = getattr(stream, "series_info", None)
            stream_imdb = getattr(stream, "imdb_id", None)
            if stream_series is not None:
                series_info = stream_series
                imdb_id = stream_imdb
                break
            if imdb_id is None and stream_imdb is not None:
                imdb_id = stream_imdb
        for piece_index in file.get_matched_subtitle_pieces(
            series_info=series_info,
            imdb_id=imdb_id,
        ):
            if not self.torrent_handle.have_piece(piece_index):
                if (
                    piece_index not in target_deadlines
                    or 500 < target_deadlines[piece_index]
                ):
                    target_deadlines[piece_index] = 500


class File:
    def __init__(
        self,
        file_info: TorrentFileInfo,
        torrent: Torrent,
    ):
        self.torrent = torrent
        self.file_info = file_info
        self.name = file_info.name
        self.size = file_info.size
        self.offset = file_info.offset

        self.start_piece_index = file_info.offset // torrent.piece_size
        self.end_piece_index = (file_info.offset + self.size - 1) // torrent.piece_size

        self.is_video = has_video_extension(self.name)
        self.is_subtitle = getattr(file_info, "is_subtitle", False)
        self._matched_subtitle_pieces: list[int] | None = None
        self._matched_subtitle_cache: dict[tuple[object, ...], list[int]] = {}

        self.streams: dict[str, Stream] = {}

    def has_byte(self, position: int) -> bool:
        """Megvan-e helyben a fájl adott bájtját tartalmazó darab (VPN-terv R10)."""
        piece_index = (self.offset + max(0, position)) // self.torrent.piece_size
        return bool(self.torrent.torrent_handle.have_piece(piece_index))

    @staticmethod
    def _subtitle_cache_key(
        series_info: SeriesInfo | None,
        imdb_id: str | None,
    ) -> tuple[object, ...]:
        if series_info is None:
            return (None, imdb_id)
        return (
            series_info.season,
            series_info.episode,
            tuple(series_info.alternate_episodes),
            tuple(series_info.alternate_seasons),
            imdb_id,
        )

    def get_matched_subtitle_pieces(
        self,
        series_info: SeriesInfo | None = None,
        imdb_id: str | None = None,
    ) -> list[int]:
        cache_key = self._subtitle_cache_key(series_info, imdb_id)
        cache: dict[tuple[object, ...], list[int]] = self.__dict__.setdefault(
            "_matched_subtitle_cache", {}
        )
        if cache_key in cache:
            return cache[cache_key]

        if (
            not self.is_video
            or not hasattr(self.torrent, "torrent_info")
            or not self.torrent.piece_size
        ):
            result: list[int] = []
            cache[cache_key] = result
            self._matched_subtitle_pieces = result
            return result

        try:
            matched_subs = StreamFileResolver(
                self.torrent.torrent_info,
                series=series_info,
                imdb_id=imdb_id,
            ).resolve_subtitles(self.file_info)

            # Magyar feliratok előre sorolása a darabok (piece-ek) előtöltésénél
            hun_subs: list[TorrentFileInfo] = []
            other_subs: list[TorrentFileInfo] = []
            for sub_info in matched_subs:
                lang, _ = detect_subtitle_language(sub_info.name, sub_info.path)
                if lang == "hun":
                    hun_subs.append(sub_info)
                else:
                    other_subs.append(sub_info)

            pieces: set[int] = set()
            for sub_info in hun_subs + other_subs:
                if sub_info.size > 2 * 1024 * 1024:
                    continue
                sub_start = sub_info.offset // self.torrent.piece_size
                sub_end = (
                    sub_info.offset + max(sub_info.size - 1, 0)
                ) // self.torrent.piece_size
                for p in range(sub_start, sub_end + 1):
                    pieces.add(p)
                    if len(pieces) >= 6:
                        break
                if len(pieces) >= 6:
                    break
            result = sorted(pieces)
        except Exception:
            result = []

        if len(cache) >= 4:
            cache.pop(next(iter(cache)), None)
        cache[cache_key] = result
        self._matched_subtitle_pieces = result
        return result

    @property
    def has_active_streams(self) -> bool:
        return len(self.streams) > 0

    async def stream(
        self,
        playback_id: str,
        user_id: str,
        stream_start_byte: int,
        stream_end_byte: int,
        request: Request,
        raise_errors: bool = False,
        series_info: SeriesInfo | None = None,
        imdb_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        stream = Stream(
            stream_id=str(uuid4()),
            playback_id=playback_id,
            user_id=user_id,
            torrent=self.torrent,
            file=self,
            stream_start_byte=stream_start_byte,
            stream_end_byte=stream_end_byte,
            series_info=series_info,
            imdb_id=imdb_id,
        )

        return await stream.start(request, raise_errors=raise_errors)


class Stream:
    def __init__(
        self,
        stream_id: str,
        playback_id: str,
        user_id: str,
        torrent: Torrent,
        file: File,
        stream_start_byte: int,
        stream_end_byte: int,
        series_info: SeriesInfo | None = None,
        imdb_id: str | None = None,
    ):

        self.id = stream_id
        self.playback_id = playback_id
        self.user_id = user_id
        self.torrent = torrent
        self.file = file
        self.start_byte = stream_start_byte
        self.end_byte = stream_end_byte
        self.series_info = series_info
        self.imdb_id = imdb_id

        stream_start_piece_index, stream_end_piece_index = self._get_byte_to_piece(
            stream_start_byte=stream_start_byte,
            stream_end_byte=stream_end_byte,
        )

        self.stream_start_piece_index = stream_start_piece_index
        self.stream_end_piece_index = stream_end_piece_index
        self.current_stream_piece = stream_start_piece_index

        self.is_destroying = False

        self.file.streams[self.id] = self

    @property
    def stream_pieces_range(self) -> range:
        return range(self.current_stream_piece, self.stream_end_piece_index + 1)

    @property
    def current_stream_byte(self) -> int:
        byte_offset = (
            self.current_stream_piece * self.torrent.piece_size
        ) - self.file.offset
        return max(0, min(byte_offset, self.file.size))

    async def destroy(self):
        self.is_destroying = True
        self.torrent.service.trigger_priority_update(self.torrent.info_hash)

        await asyncio.sleep(0.25)

        if self.id in self.file.streams:
            del self.file.streams[self.id]

        self.torrent.service.trigger_priority_update(self.torrent.info_hash)

    def _get_byte_to_piece(
        self,
        stream_start_byte: int,
        stream_end_byte: int,
    ):
        stream_start_piece_index = (
            stream_start_byte + self.file.offset
        ) // self.torrent.piece_size

        stream_end_piece_index = (
            stream_end_byte + self.file.offset
        ) // self.torrent.piece_size

        return stream_start_piece_index, stream_end_piece_index

    def get_critical_pieces(self) -> list[int]:
        prefetch_end = min(
            self.stream_end_piece_index,
            self.current_stream_piece + self.torrent.prefetch_piece_count,
        )

        critical_pieces: list[int] = []
        for piece_index in range(self.current_stream_piece, prefetch_end + 1):
            if not self.torrent.torrent_handle.have_piece(piece_index):
                critical_pieces.append(piece_index)
                if len(critical_pieces) >= self.torrent.critical_piece_count:
                    break

        return critical_pieces

    async def start(
        self,
        request: Request,
        raise_errors: bool = False,
    ) -> AsyncIterator[bytes]:
        return self._stream_inner(request, raise_errors=raise_errors)

    async def _stream_inner(
        self,
        request: Request,
        raise_errors: bool = False,
    ) -> AsyncIterator[bytes]:
        """Darabonkénti adatfolyam.

        `raise_errors=False` (videó): a fejlécek már elküldésre kerültek, ezért a hiba
        csak naplózásra kerül és az adatfolyam rendezetten lezárul.
        `raise_errors=True` (feliratgyűjtés): a hiba továbbterjed, hogy a fogyasztó
        ne kezelje a részleges tartalmat teljesként.
        """
        try:
            for piece_index in range(
                self.stream_start_piece_index, self.stream_end_piece_index + 1
            ):
                self.current_stream_piece = piece_index

                self.torrent.service.trigger_priority_update(self.torrent.info_hash)

                if await request.is_disconnected():
                    break

                piece_buffer = await self.torrent.service.get_piece_data(
                    self.torrent.torrent_handle, piece_index
                )

                start_offset = 0
                end_offset = len(piece_buffer)

                if piece_index == self.stream_start_piece_index:
                    start_offset = (
                        self.start_byte + self.file.offset
                    ) % self.torrent.piece_size

                if piece_index == self.stream_end_piece_index:
                    end_offset = (
                        self.end_byte + self.file.offset
                    ) % self.torrent.piece_size + 1

                view = memoryview(piece_buffer)[start_offset:end_offset]

                piece_file_start = max(
                    0,
                    (piece_index * self.torrent.piece_size + start_offset) - self.file.offset,
                )
                disconnected = False
                yielded_bytes = 0
                for chunk_start in range(0, len(view), CHUNK_SIZE):
                    if await request.is_disconnected():
                        disconnected = True
                        break
                    chunk = view[chunk_start : chunk_start + CHUNK_SIZE].tobytes()
                    yielded_bytes += len(chunk)
                    yield chunk

                # A nézési előrehaladást a ténylegesen kiszolgált bájtokkal jegyezzük fel
                # (1. + 2. jegyzet): részleges darab és mid-piece lecsatlakozás is számít.
                if yielded_bytes > 0:
                    self.torrent.note_watch_progress(
                        playback_id=self.playback_id,
                        file=self.file,
                        series_info=self.series_info,
                        imdb_id=self.imdb_id,
                        range_start_byte=piece_file_start,
                        delivered_bytes=yielded_bytes,
                        now=time.monotonic(),
                    )

                if disconnected:
                    break

        except anyio.get_cancelled_exc_class():
            if raise_errors:
                raise
        except Exception:
            if raise_errors:
                raise
            logger.exception("Hiba történt a fájl streamelése közben.")
        finally:
            fire_and_forget(self.destroy())
