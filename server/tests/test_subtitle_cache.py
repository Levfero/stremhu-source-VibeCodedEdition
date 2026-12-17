"""BM-2: subtitle cache backend tests (in-process parity, Redis path, fail-open, factory)."""

import asyncio
import struct

import pytest

from app.common.subtitle_cache import (
    SUBTITLE_CACHE_ALIAS_MAX_ENTRIES,
    SUBTITLE_CACHE_MAX_ENTRIES,
    InProcessSubtitleCache,
    RedisSubtitleCache,
    create_subtitle_cache,
)


class FakeRedis:
    """Minimal in-test async stand-in for redis.asyncio.Redis."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.ex_calls: list[tuple[str, int | None]] = []
        self.zadd_calls: list[tuple[str, dict[str, float]]] = []

    async def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    async def set(self, key: str, value: bytes, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ex_calls.append((key, ex))
        return True

    async def zadd(self, key: str, mapping: dict[str, float], **kwargs) -> int:
        # Mirrors the real redis-py signature zadd(name, mapping, ...), so the
        # test fails if the backend regresses to positional score/member.
        self.zadd_calls.append((key, mapping))
        bucket = self.zsets.setdefault(key, {})
        for member, score in mapping.items():
            bucket[member] = score
        return len(mapping)

    async def zcard(self, key: str) -> int:
        return len(self.zsets.get(key, {}))

    async def zrange(self, key: str, start: int, stop: int) -> list[str]:
        ordered = sorted(self.zsets.get(key, {}).items(), key=lambda item: item[1])
        return [member for member, _ in ordered][start : stop + 1]

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self.data.pop(key, None) is not None:
                removed += 1
        return removed

    async def zrem(self, key: str, *members: str) -> int:
        bucket = self.zsets.get(key, {})
        removed = 0
        for member in members:
            if bucket.pop(member, None) is not None:
                removed += 1
        return removed


class ExplodingRedis:
    """Every operation raises; the backend must fail open."""

    async def get(self, key: str):
        raise ConnectionError("fake outage")

    async def set(self, key: str, value: bytes, ex: int | None = None):
        raise ConnectionError("fake outage")

    async def zadd(self, key: str, mapping: dict[str, float], **kwargs):
        raise ConnectionError("fake outage")

    async def zcard(self, key: str):
        raise ConnectionError("fake outage")

    async def zrange(self, key: str, start: int, stop: int):
        raise ConnectionError("fake outage")

    async def delete(self, *keys: str):
        raise ConnectionError("fake outage")

    async def zrem(self, key: str, *members: str):
        raise ConnectionError("fake outage")


# --- In-process parity with the pre-BM-2 router cache -----------------------


@pytest.mark.anyio
async def test_inprocess_put_get_roundtrip_and_miss():
    cache = InProcessSubtitleCache()
    key = ("ncore", "1001", 0, True)
    assert await cache.put(key, "text/vtt", "01.vtt", b"payload") is True
    assert await cache.get(key) == ("text/vtt", "01.vtt", b"payload")
    assert await cache.get(("ncore", "1001", 1, True)) is None


@pytest.mark.anyio
async def test_inprocess_ttl_expiry_pops_entry():
    cache = InProcessSubtitleCache(ttl_seconds=0.01)
    key = ("ncore", "1001", 0, False)
    await cache.put(key, "text/plain", "01.srt", b"x")
    await asyncio.sleep(0.02)
    assert await cache.get(key) is None


@pytest.mark.anyio
async def test_inprocess_entry_bound_evicts_oldest():
    cache = InProcessSubtitleCache(max_bytes=1024 * 1024, max_entries=2)
    await cache.put(("i", "1", 0, False), "text/plain", "a.srt", b"a")
    await cache.put(("i", "2", 0, False), "text/plain", "b.srt", b"b")
    await cache.put(("i", "3", 0, False), "text/plain", "c.srt", b"c")
    assert await cache.get(("i", "1", 0, False)) is None
    assert await cache.get(("i", "2", 0, False)) is not None
    assert await cache.get(("i", "3", 0, False)) is not None


@pytest.mark.anyio
async def test_inprocess_byte_bound_evicts_oldest():
    # max_bytes=1000 -> single-entry cap 250; four 250-byte entries fill the budget,
    # a fifth evicts the oldest to fit.
    cache = InProcessSubtitleCache(max_bytes=1000)
    for index, letter in enumerate("abcd", start=1):
        await cache.put(("i", str(index), 0, False), "text/plain", f"{letter}.srt", letter.encode() * 250)
    await cache.put(("i", "5", 0, False), "text/plain", "e.srt", b"e" * 250)
    assert await cache.get(("i", "1", 0, False)) is None
    assert await cache.get(("i", "2", 0, False)) is not None
    assert await cache.get(("i", "5", 0, False)) is not None


@pytest.mark.anyio
async def test_inprocess_single_entry_over_quarter_cap_is_rejected():
    cache = InProcessSubtitleCache(max_bytes=1000)
    assert await cache.put(("i", "1", 0, False), "text/plain", "a.srt", b"a" * 251) is False
    assert await cache.get(("i", "1", 0, False)) is None


@pytest.mark.anyio
async def test_inprocess_alias_resolution_and_alias_map_bound():
    cache = InProcessSubtitleCache()
    final_key = ("ncore", "1001", 0, True)
    await cache.put(final_key, "text/vtt", "01.vtt", b"payload")
    request_key = ("ncore", "1001", 0, False)
    await cache.register_alias(request_key, final_key)
    aliased = await cache.get(request_key)
    assert aliased is not None
    assert aliased[2] == b"payload"
    # Equal keys are a no-op; the alias map is bounded oldest-first.
    await cache.register_alias(final_key, final_key)
    for index in range(SUBTITLE_CACHE_ALIAS_MAX_ENTRIES + 10):
        await cache.register_alias(("i", str(index), 0, False), final_key)
    assert len(cache._alias) == SUBTITLE_CACHE_ALIAS_MAX_ENTRIES
    assert ("i", "0", 0, False) not in cache._alias


# --- Redis path against the fake client --------------------------------------


@pytest.mark.anyio
async def test_redis_payload_format_ttl_and_keys():
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    key = ("ncore", "1001", 0, True)
    assert await cache.put(key, "text/vtt", "01.vtt", b"payload") is True
    data_key = "stremhu:subtitle:ncore:1001:0:vtt"
    expected = (
        struct.pack(">I", 8)
        + b"text/vtt"
        + struct.pack(">I", 6)
        + b"01.vtt"
        + b"payload"
    )
    assert client.data[data_key] == expected
    assert (data_key, 3600) in client.ex_calls
    assert await cache.get(key) == ("text/vtt", "01.vtt", b"payload")


@pytest.mark.anyio
async def test_redis_payload_roundtrip_nul_in_disp_name():
    # Regression: NUL-separated framing corrupted payloads whose disp_name
    # contained \x00; length-prefix framing must roundtrip it intact.
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    key = ("ncore", "1001", 0, False)
    disp_name = "a\x00b.srt"
    assert await cache.put(key, "text/plain", disp_name, b"x\x00y") is True
    assert await cache.get(key) == ("text/plain", disp_name, b"x\x00y")


@pytest.mark.anyio
async def test_redis_payload_roundtrip_empty_fields():
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    key = ("ncore", "1001", 0, True)
    assert await cache.put(key, "", "", b"") is True
    assert await cache.get(key) == ("", "", b"")


@pytest.mark.anyio
async def test_redis_malformed_payload_decodes_as_miss():
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    key = ("ncore", "1001", 0, False)
    await cache.put(key, "text/plain", "a.srt", b"x")
    client.data["stremhu:subtitle:ncore:1001:0:raw"] = b"\xff\xff"
    assert await cache.get(key) is None


@pytest.mark.anyio
async def test_redis_zadd_called_with_mapping_not_positional():
    # Regression: redis-py 5.x/6.x signature is zadd(name, mapping, ...);
    # positional (name, score, member) would raise TypeError against real Redis.
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    assert await cache.put(("i", "1", 0, False), "text/plain", "a.srt", b"x") is True
    assert len(client.zadd_calls) == 1
    name, mapping = client.zadd_calls[0]
    assert name == "stremhu:subtitle:index"
    assert set(mapping) == {"stremhu:subtitle:i:1:0:raw"}
    assert isinstance(next(iter(mapping.values())), float)


@pytest.mark.anyio
async def test_redis_alias_lookup_falls_back_to_aliased_key():
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    final_key = ("ncore", "1001", 0, True)
    await cache.put(final_key, "text/vtt", "01.vtt", b"payload")
    await cache.register_alias(("ncore", "1001", 0, False), final_key)
    assert await cache.get(("ncore", "1001", 0, False)) == (
        "text/vtt",
        "01.vtt",
        b"payload",
    )


@pytest.mark.anyio
async def test_redis_cross_instance_sharing():
    client = FakeRedis()
    writer = RedisSubtitleCache("redis://fixture", client=client)
    reader = RedisSubtitleCache("redis://fixture", client=client)
    key = ("ncore", "1001", 0, False)
    await writer.put(key, "text/plain", "01.srt", b"shared")
    assert await reader.get(key) == ("text/plain", "01.srt", b"shared")


@pytest.mark.anyio
async def test_redis_trims_oldest_when_over_max_entries():
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client)
    for index in range(SUBTITLE_CACHE_MAX_ENTRIES + 1):
        await cache.put(("i", str(index), 0, False), "text/plain", f"{index}.srt", b"x")
    index_key = "stremhu:subtitle:index"
    assert await client.zcard(index_key) == SUBTITLE_CACHE_MAX_ENTRIES
    assert "stremhu:subtitle:i:0:0:raw" not in client.data
    assert await cache.get(("i", str(SUBTITLE_CACHE_MAX_ENTRIES), 0, False)) is not None


@pytest.mark.anyio
async def test_redis_single_entry_over_quarter_cap_is_rejected():
    client = FakeRedis()
    cache = RedisSubtitleCache("redis://fixture", client=client, max_bytes=1000)
    assert await cache.put(("i", "1", 0, False), "text/plain", "a.srt", b"a" * 251) is False


# --- Fail-open ----------------------------------------------------------------


@pytest.mark.anyio
async def test_redis_outage_fails_open_without_raising():
    cache = RedisSubtitleCache("redis://fixture", client=ExplodingRedis())
    assert await cache.get(("i", "1", 0, False)) is None
    assert await cache.put(("i", "1", 0, False), "text/plain", "a.srt", b"x") is False
    await cache.register_alias(("i", "1", 0, False), ("i", "1", 0, True))


# --- Factory selection ---------------------------------------------------------


def test_factory_selects_backend_from_config(monkeypatch):
    from app.config import config

    monkeypatch.setattr(config, "subtitle_cache_redis_url", None)
    assert isinstance(create_subtitle_cache(), InProcessSubtitleCache)
    monkeypatch.setattr(config, "subtitle_cache_redis_url", "redis://fixture")
    assert isinstance(create_subtitle_cache(), RedisSubtitleCache)
