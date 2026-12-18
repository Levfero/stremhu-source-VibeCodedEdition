"""A child deadline can detect a blocked loop; an asyncio timeout cannot."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("finish_mode", ["result", "cancel"])
def test_drain_yields_to_queued_completion_callbacks(finish_mode):
    code = f"""
import asyncio
from app.common import async_utils

async def main():
    entered, released = asyncio.Event(), asyncio.Event()

    async def work():
        entered.set()
        await released.wait()
        if {finish_mode!r} == 'cancel':
            raise asyncio.CancelledError

    async_utils.fire_and_forget(work())
    await entered.wait()
    # Ready order: work completes, then drain starts, then discard callback.
    # A synchronous gather(done task) must not starve that callback.
    released.set()
    await async_utils.drain_background_tasks()
    assert not async_utils._background_tasks

asyncio.run(main())
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "STREMHU_LOAD_DOTENV": "false"},
        capture_output=True, text=True, timeout=3,
    )
    assert result.returncode == 0, "Synthetic background drain did not complete"


def test_drain_task_raises_exception():
    # Kivételt dobó feladat: a gather(return_exceptions=True) elnyeli a hibát, a drain befejeződik.
    code = """
import asyncio
from app.common import async_utils

async def main():
    async def boom():
        raise ValueError("boom")

    async_utils.fire_and_forget(boom())
    await async_utils.drain_background_tasks()
    assert not async_utils._background_tasks

asyncio.run(main())
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "STREMHU_LOAD_DOTENV": "false"},
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, "Drain did not survive a failing background task"


def test_drain_task_cancelled():
    # Kívülről megszakított feladat: a befejezési callback megszakításkor is lefut.
    code = """
import asyncio
from app.common import async_utils

async def main():
    async def work():
        await asyncio.sleep(30)

    task = asyncio.create_task(work())
    async_utils._background_tasks.add(task)
    task.add_done_callback(lambda t: async_utils._background_tasks.discard(t))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await async_utils.drain_background_tasks()
    assert not async_utils._background_tasks

asyncio.run(main())
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "STREMHU_LOAD_DOTENV": "false"},
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, "Drain did not survive a cancelled background task"


def test_drain_mixed_failing_ok_cancelled():
    # Hibás, sikeres és megszakított feladat vegyesen: a drain befejeződik, a halmaz kiürül.
    code = """
import asyncio
from app.common import async_utils

async def main():
    async def boom():
        raise ValueError("boom")

    async def ok():
        await asyncio.sleep(0)

    slow = asyncio.create_task(asyncio.sleep(30))
    async_utils.fire_and_forget(boom())
    async_utils.fire_and_forget(ok())
    async_utils._background_tasks.add(slow)
    slow.add_done_callback(lambda t: async_utils._background_tasks.discard(t))
    slow.cancel()
    await async_utils.drain_background_tasks()
    assert not async_utils._background_tasks

asyncio.run(main())
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "STREMHU_LOAD_DOTENV": "false"},
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, "Drain did not terminate on a mixed failing/cancelled/ok set"
