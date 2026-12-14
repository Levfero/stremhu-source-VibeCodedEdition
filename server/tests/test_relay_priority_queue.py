import asyncio
import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.modules.relay import service as relay_module
from app.modules.relay.service import RelayService

pytestmark = pytest.mark.anyio

HASH_A = "a" * 40
HASH_B = "b" * 40


def _relay() -> RelayService:
    # A teljes konstruktor libtorrent sessiont indítana; a prioritás-queue-hoz
    # csak ezek a mezők kellenek (ugyanaz a megközelítés, mint a többi relay-tesztben).
    relay = object.__new__(RelayService)
    relay._accepting = True
    relay._closed = False
    relay._loop = asyncio.get_running_loop()
    relay.priority_update_queue = asyncio.Queue()
    relay._torrents = {}
    return relay


async def test_repeated_trigger_coalesces_into_one_queue_entry():
    relay = _relay()
    for _ in range(3):
        relay.trigger_priority_update(HASH_A)
    await asyncio.sleep(0)
    assert relay.priority_update_queue.qsize() == 1
    assert relay._priority_pending == {HASH_A}


async def test_distinct_triggers_both_stay_queued():
    relay = _relay()
    relay.trigger_priority_update(HASH_A)
    relay.trigger_priority_update(HASH_B)
    await asyncio.sleep(0)
    assert relay.priority_update_queue.qsize() == 2
    assert relay._priority_pending == {HASH_A, HASH_B}


async def test_trigger_during_processing_is_not_lost():
    relay = _relay()
    entered = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def priority_manager():
        calls.append(1)
        entered.set()
        release.wait()

    relay._torrents[relay_module.libtorrent.sha1_hash(bytes.fromhex(HASH_A))] = cast(
        Any, SimpleNamespace(priority_manager=priority_manager)
    )
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(relay.priority_manager_loop())
    relay.trigger_priority_update(HASH_A)
    await loop.run_in_executor(None, entered.wait)

    # Az await közben érkező trigger nem dobható el: a kulcs már ki van véve a setből,
    # ezért újra bekerül a queue-ba, és a loop másodikszor is feldolgozza.
    relay.trigger_priority_update(HASH_A)
    # A call_soon_threadsafe garantált lefutása: a loop adhassa vissza a vezérlést,
    # mielőtt a worker szál elengedtetik, nagy terhelés alatt is.
    await asyncio.sleep(0)
    release.set()
    loop_time = loop.time
    deadline = loop_time() + 5
    while len(calls) < 2 and loop_time() < deadline:
        await asyncio.sleep(0.01)
    assert len(calls) == 2
    assert relay._priority_pending == set()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_pending_set_is_lazy_for_object_new_instances():
    relay = object.__new__(RelayService)
    assert relay._priority_pending == set()
    relay._priority_pending.add(HASH_A)
    relay._priority_pending.clear()
    assert relay._priority_pending == set()
