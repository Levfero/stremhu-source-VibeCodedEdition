"""KeyedLock: a kulcsonkénti lockok életciklusa, referenciaszámlálása és takarítása."""

import asyncio

import pytest

from app.common.keyed_lock import KeyedLock

# Megjegyzés: az azonos korutinon belüli egymásba ágyazást NEM teszteljük — az asyncio.Lock
# nem reentráns, ezért ugyanannak a kulcsnak az ismételt zárolása holtpontot okozna.


@pytest.mark.anyio
async def test_acquire_release_cleans_up_at_zero():
    lock = KeyedLock()
    async with lock("a"):
        assert "a" in lock._locks
        assert lock._ref_counts["a"] == 1
    assert "a" not in lock._locks
    assert "a" not in lock._ref_counts
    # Az újabb belépés ismét létrehozza a bejegyzést.
    async with lock("a"):
        assert "a" in lock._locks
        assert lock._ref_counts["a"] == 1


@pytest.mark.anyio
async def test_distinct_keys_do_not_block_each_other():
    lock = KeyedLock()
    held = asyncio.Event()
    release = asyncio.Event()

    async def holder():
        async with lock("a"):
            held.set()
            await release.wait()

    async def other():
        async with lock("b"):
            pass

    task_a = asyncio.create_task(holder())
    await asyncio.wait_for(held.wait(), timeout=1.0)
    # A „b” kulcsra nem kell várni, amíg egy másik task az „a” kulcsot fogja.
    await asyncio.wait_for(other(), timeout=1.0)
    release.set()
    await asyncio.wait_for(task_a, timeout=1.0)


@pytest.mark.anyio
async def test_same_key_serializes_across_tasks():
    lock = KeyedLock()
    order: list[str] = []

    async def first():
        async with lock("a"):
            order.append("first")
            await asyncio.sleep(0)  # hagyjuk, hogy a második task várakozni kezdjen

    async def second():
        async with lock("a"):
            order.append("second")

    await asyncio.wait_for(asyncio.gather(first(), second()), timeout=1.0)
    assert order == ["first", "second"]


@pytest.mark.anyio
async def test_cleanup_deferred_until_last_holder_releases():
    lock = KeyedLock()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def holder():
        async with lock("a"):
            entered.set()
            await release.wait()

    task_a = asyncio.create_task(holder())
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    assert lock._ref_counts["a"] == 1

    # B elindul: a referenciaszám 2 lesz, B pedig a lockra vár.
    release_b = asyncio.Event()
    task_b = asyncio.create_task(_second_holder(lock, "a", release_b))
    for _ in range(100):
        if lock._ref_counts.get("a") == 2:
            break
        await asyncio.sleep(0.01)
    assert lock._ref_counts["a"] == 2

    # A elengedi a lockot: a referenciaszám 1, a bejegyzés megmarad (most már B birtokolja).
    release.set()
    await asyncio.wait_for(task_a, timeout=1.0)
    assert lock._ref_counts["a"] == 1
    assert "a" in lock._locks

    # B is végez: a referenciaszám 0, a bejegyzés törlődik.
    release_b.set()
    await asyncio.wait_for(task_b, timeout=1.0)
    assert "a" not in lock._locks
    assert "a" not in lock._ref_counts


async def _second_holder(lock: KeyedLock, key: str, release_b: asyncio.Event) -> None:
    async with lock(key):
        await release_b.wait()
