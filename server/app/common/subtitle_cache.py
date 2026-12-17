"""BM-2: pluggable subtitle cache for the stream subtitle path.

The subtitle cache used to live inside ``app.modules.stream.router`` as a
process-local dict. Under multi-worker deployments (several Hypercorn worker
processes) that memory multiplies per worker and the hit rate drops, because
each worker only ever sees its own entries.

Backends:

- ``InProcessSubtitleCache`` (default): exact mirror of the old router-local
  behaviour — bounded entry count, aggregate byte cap, TTL and oldest-first
  eviction. Its state is process-local ONLY: it does NOT share cached
  subtitles across worker processes.
- ``RedisSubtitleCache`` (optional, active when
  ``config.subtitle_cache_redis_url`` is set): the ONLY backend that shares
  cached subtitles across worker processes. Every Redis operation fails open
  (logged warning, miss/False) so a Redis outage never breaks the stream path.
"""

from __future__ import annotations

import struct
import time
from typing import Any, Protocol

from app.common.log_safety import network_error_fields
from app.common.logger import logger
from app.config import config

# Key: (indexer_id, torrent_id, file_index, is_vtt_converted) -> actual representation.
SubtitleCacheKey = tuple[str, str, int, bool]
# Value: (media_type, disp_name, content_bytes).
SubtitleCacheValue = tuple[str, str, bytes]

SUBTITLE_CACHE_MAX_ENTRIES = 128
SUBTITLE_CACHE_TTL_SECONDS = 3600.0
SUBTITLE_CACHE_ALIAS_MAX_ENTRIES = SUBTITLE_CACHE_MAX_ENTRIES * 4

_SUBTITLE_REDIS_INDEX_KEY = "stremhu:subtitle:index"


class SubtitleCacheBackend(Protocol):
    async def get(self, cache_key: SubtitleCacheKey) -> SubtitleCacheValue | None: ...

    async def put(
        self,
        cache_key: SubtitleCacheKey,
        media_type: str,
        disp_name: str,
        content_bytes: bytes,
    ) -> bool: ...

    async def register_alias(
        self, request_key: SubtitleCacheKey, final_key: SubtitleCacheKey
    ) -> None: ...

    def clear(self) -> None: ...


class InProcessSubtitleCache:
    """Process-local cache; exact mirror of the pre-BM-2 router behaviour.

    Shared state (entries, byte counter, alias map) is only mutated by sync,
    await-free operations, so it stays atomic on the event loop thread; the
    per-key KeyedLock in the router only serializes parallel downloads.
    """

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        max_entries: int = SUBTITLE_CACHE_MAX_ENTRIES,
        ttl_seconds: float = SUBTITLE_CACHE_TTL_SECONDS,
    ) -> None:
        self._max_bytes = (
            config.subtitle_cache_max_bytes if max_bytes is None else max_bytes
        )
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds
        self._entries: dict[SubtitleCacheKey, tuple[float, str, str, bytes]] = {}
        # Request key (based on the requested extension) -> final representation key.
        self._alias: dict[SubtitleCacheKey, SubtitleCacheKey] = {}
        self._bytes = 0

    def _pop(self, cache_key: SubtitleCacheKey) -> None:
        entry = self._entries.pop(cache_key, None)
        if entry is not None:
            self._bytes -= len(entry[3])

    async def get(self, cache_key: SubtitleCacheKey) -> SubtitleCacheValue | None:
        final_key = self._alias.get(cache_key, cache_key)
        entry = self._entries.get(final_key)
        if entry is None:
            return None
        ts, media_type, disp_name, content_bytes = entry
        if time.monotonic() - ts > self._ttl_seconds:
            self._pop(final_key)
            return None
        return media_type, disp_name, content_bytes

    async def put(
        self,
        cache_key: SubtitleCacheKey,
        media_type: str,
        disp_name: str,
        content_bytes: bytes,
    ) -> bool:
        """Store with an aggregate byte budget. Returns: did it get in."""
        size = len(content_bytes)
        # A single entry may take at most a quarter of the budget.
        if size > self._max_bytes // 4:
            return False

        self._pop(cache_key)
        while self._entries and (
            len(self._entries) >= self._max_entries
            or self._bytes + size > self._max_bytes
        ):
            self._pop(next(iter(self._entries)))

        self._entries[cache_key] = (
            time.monotonic(),
            media_type,
            disp_name,
            content_bytes,
        )
        self._bytes += size
        return True

    async def register_alias(
        self, request_key: SubtitleCacheKey, final_key: SubtitleCacheKey
    ) -> None:
        if request_key == final_key:
            return
        if len(self._alias) >= SUBTITLE_CACHE_ALIAS_MAX_ENTRIES:
            self._alias.pop(next(iter(self._alias)), None)
        self._alias[request_key] = final_key

    def clear(self) -> None:
        self._entries.clear()
        self._alias.clear()
        self._bytes = 0


class RedisSubtitleCache:
    """Optional cross-worker backend; active only with a configured Redis URL.

    Fails open: every Redis operation is wrapped, errors log a warning and
    yield a miss/False so the stream path recomputes instead of raising.
    ``clear()`` is a no-op: the Redis TTL bounds entry lifetime, so there is
    no local state to reset.
    """

    def __init__(
        self,
        url: str,
        *,
        client: Any = None,
        max_bytes: int | None = None,
        ttl_seconds: float = SUBTITLE_CACHE_TTL_SECONDS,
    ) -> None:
        # Eager construction (redis-py connects lazily on the first command):
        # avoids duplicate clients under concurrent first use without a lock.
        if client is None:
            import redis.asyncio

            client = redis.asyncio.Redis.from_url(
                url,
                socket_connect_timeout=2.0,
                socket_timeout=2.0,
                decode_responses=False,
            )
        self._client: Any = client
        self._max_bytes = (
            config.subtitle_cache_max_bytes if max_bytes is None else max_bytes
        )
        self._ttl_seconds = ttl_seconds

    @staticmethod
    def _data_key(cache_key: SubtitleCacheKey) -> str:
        indexer_id, torrent_id, file_index, is_vtt_converted = cache_key
        return (
            f"stremhu:subtitle:{indexer_id}:{torrent_id}:{file_index}:"
            f"{'vtt' if is_vtt_converted else 'raw'}"
        )

    @staticmethod
    def _alias_key(request_key: SubtitleCacheKey) -> str:
        indexer_id, torrent_id, file_index, is_vtt_converted = request_key
        return (
            f"stremhu:subtitle:alias:{indexer_id}:{torrent_id}:{file_index}:"
            f"{'vtt' if is_vtt_converted else 'raw'}"
        )

    @staticmethod
    def _encode_payload(
        media_type: str, disp_name: str, content_bytes: bytes
    ) -> bytes:
        """Length-prefix framing: NUL-safe even when disp_name contains \\x00."""
        media_type_bytes = media_type.encode("utf-8")
        disp_name_bytes = disp_name.encode("utf-8")
        return (
            struct.pack(">I", len(media_type_bytes))
            + media_type_bytes
            + struct.pack(">I", len(disp_name_bytes))
            + disp_name_bytes
            + content_bytes
        )

    @staticmethod
    def _decode_payload(payload: bytes) -> SubtitleCacheValue | None:
        """Inverse of _encode_payload; None on malformed input (fail-open)."""
        if len(payload) < 8:
            return None
        (media_type_len,) = struct.unpack(">I", payload[:4])
        media_type_end = 4 + media_type_len
        if len(payload) < media_type_end + 4:
            return None
        disp_len_start = media_type_end
        if len(payload) < disp_len_start + 4:
            return None
        (disp_name_len,) = struct.unpack(
            ">I", payload[disp_len_start : disp_len_start + 4]
        )
        disp_name_start = disp_len_start + 4
        disp_name_end = disp_name_start + disp_name_len
        if len(payload) < disp_name_end:
            return None
        try:
            return (
                payload[4:media_type_end].decode("utf-8"),
                payload[disp_name_start:disp_name_end].decode("utf-8"),
                payload[disp_name_end:],
            )
        except UnicodeDecodeError:
            return None

    async def get(self, cache_key: SubtitleCacheKey) -> SubtitleCacheValue | None:
        try:
            client = self._client
            data_key = self._data_key(cache_key)
            data = await client.get(data_key)
            if data is None:
                aliased_key = await client.get(self._alias_key(cache_key))
                if aliased_key is None:
                    return None
                data = await client.get(aliased_key)
            if data is None:
                return None
            return self._decode_payload(data)
        except Exception as e:
            logger.warning(
                "operation=subtitle-cache-redis op=get %s", network_error_fields(e)
            )
            return None

    async def put(
        self,
        cache_key: SubtitleCacheKey,
        media_type: str,
        disp_name: str,
        content_bytes: bytes,
    ) -> bool:
        size = len(content_bytes)
        # Mirror of the in-process single-entry cap.
        if size > self._max_bytes // 4:
            return False
        data_key = self._data_key(cache_key)
        payload = self._encode_payload(media_type, disp_name, content_bytes)
        try:
            client = self._client
            await client.set(data_key, payload, ex=int(self._ttl_seconds))
            await client.zadd(_SUBTITLE_REDIS_INDEX_KEY, {data_key: time.time()})
            count = await client.zcard(_SUBTITLE_REDIS_INDEX_KEY)
            if count > SUBTITLE_CACHE_MAX_ENTRIES:
                excess = count - SUBTITLE_CACHE_MAX_ENTRIES
                stale = await client.zrange(
                    _SUBTITLE_REDIS_INDEX_KEY, 0, excess - 1
                )
                if stale:
                    await client.delete(*stale)
                    await client.zrem(_SUBTITLE_REDIS_INDEX_KEY, *stale)
            return True
        except Exception as e:
            logger.warning(
                "operation=subtitle-cache-redis op=put %s", network_error_fields(e)
            )
            return False

    async def register_alias(
        self, request_key: SubtitleCacheKey, final_key: SubtitleCacheKey
    ) -> None:
        if request_key == final_key:
            return
        try:
            await self._client.set(
                self._alias_key(request_key),
                self._data_key(final_key),
                ex=int(self._ttl_seconds),
            )
        except Exception as e:
            logger.warning(
                "operation=subtitle-cache-redis op=alias %s", network_error_fields(e)
            )

    def clear(self) -> None:
        """No-op: the Redis TTL bounds entry lifetime; there is no local state."""


def create_subtitle_cache() -> SubtitleCacheBackend:
    """Select the backend: Redis when a URL is configured, else in-process."""
    url = config.subtitle_cache_redis_url
    if url:
        return RedisSubtitleCache(url)
    return InProcessSubtitleCache()
