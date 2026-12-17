import asyncio
import logging
from datetime import timedelta

import pytest
from apscheduler.triggers.base import BaseTrigger

from app.scheduler import ManagedScheduler, ScheduledWorkError


class FastIntervalTrigger(BaseTrigger):
    """Sub-second interval trigger: APScheduler 3.x IntervalTrigger has no ms unit."""

    def __init__(self, interval: float):
        self.interval = interval

    def get_next_fire_time(self, previous_fire_time, now):
        return now + timedelta(seconds=self.interval)


@pytest.mark.anyio
async def test_interval_job_fires_repeatedly_within_a_bounded_window():
    scheduler = ManagedScheduler()
    counter = 0

    async def tick():
        nonlocal counter
        counter += 1

    scheduler.add_owned_job(tick, trigger=FastIntervalTrigger(0.025))
    scheduler.start()
    try:
        await asyncio.wait_for(asyncio.sleep(0.3), 3)
    finally:
        await asyncio.wait_for(scheduler.aclose(), 5)
    # Generous lower bound: no exact-timing assertion, only "it really fires".
    assert counter >= 3


@pytest.mark.anyio
async def test_overlapping_ticks_never_run_the_job_body_concurrently():
    scheduler = ManagedScheduler()
    running = False
    reentered = False
    done = 0
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked():
        nonlocal running, reentered, done
        if running:
            reentered = True
        running = True
        entered.set()
        await release.wait()
        running = False
        done += 1

    scheduler.add_owned_job(blocked, trigger=FastIntervalTrigger(0.025))
    scheduler.start()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        # Many 25ms ticks elapse while the body is blocked; max_instances=1
        # must skip them instead of stacking concurrent bodies.
        await asyncio.wait_for(asyncio.sleep(0.15), 3)
        release.set()
        await asyncio.wait_for(_wait_until(lambda: done >= 1), 3)
    finally:
        await asyncio.wait_for(scheduler.aclose(), 5)
    assert not reentered
    assert done >= 1


@pytest.mark.anyio
async def test_blocked_job_does_not_storm_execute_missed_ticks():
    scheduler = ManagedScheduler()
    runs = 0
    entered = asyncio.Event()
    release = asyncio.Event()
    done = asyncio.Event()

    async def blocked():
        nonlocal runs
        runs += 1
        entered.set()
        await release.wait()
        done.set()

    scheduler.add_owned_job(blocked, trigger=FastIntervalTrigger(0.025))
    scheduler.start()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        # ~0.2s of 25ms ticks elapse while blocked (about 8 ticks).
        await asyncio.wait_for(asyncio.sleep(0.2), 3)
        release.set()
        await asyncio.wait_for(done.wait(), 3)
        scheduler.pause()
    finally:
        await asyncio.wait_for(scheduler.aclose(), 5)
    # No backlog storm: at most the blocked run plus a couple of post-release ticks.
    assert 1 <= runs <= 3


@pytest.mark.anyio
async def test_stop_admission_blocks_new_jobs_and_start():
    scheduler = ManagedScheduler()
    scheduler.start()
    scheduler.stop_admission()
    with pytest.raises(RuntimeError, match="Scheduler is stopping"):
        scheduler.add_owned_job(lambda: None, trigger=FastIntervalTrigger(0.025))
    with pytest.raises(RuntimeError, match="Scheduler is closed"):
        scheduler.start()
    await asyncio.wait_for(scheduler.aclose(), 5)


@pytest.mark.anyio
async def test_aclose_cancels_a_running_owned_job_and_is_idempotent():
    scheduler = ManagedScheduler()
    entered = asyncio.Event()
    finished = asyncio.Event()

    async def blocked():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    scheduler.add_owned_job(blocked, trigger=FastIntervalTrigger(0.025))
    scheduler.start()
    await asyncio.wait_for(entered.wait(), 3)
    await asyncio.wait_for(scheduler.aclose(), 5)
    assert finished.is_set()
    assert not scheduler.running
    # Second aclose must be a prompt no-op.
    await asyncio.wait_for(scheduler.aclose(), 1)


@pytest.mark.anyio
async def test_job_error_is_wrapped_without_leaking_the_original_message(caplog):
    scheduler = ManagedScheduler()
    caplog.set_level(logging.ERROR, logger="app.scheduler")

    async def boom():
        raise ValueError("synthetic-secret-message")

    job = scheduler.add_owned_job(boom, trigger=FastIntervalTrigger(0.025))
    with pytest.raises(ScheduledWorkError) as error:
        await job.func()
    assert "ValueError" in str(error.value)
    assert "synthetic-secret-message" not in str(error.value)
    assert "Scheduled work failed: kind=ValueError" in caplog.text


@pytest.mark.anyio
async def test_cancelled_error_from_a_job_is_not_wrapped():
    scheduler = ManagedScheduler()

    async def cancelled():
        raise asyncio.CancelledError

    job = scheduler.add_owned_job(cancelled, trigger=FastIntervalTrigger(0.025))
    with pytest.raises(asyncio.CancelledError):
        await job.func()


async def _wait_until(predicate) -> None:
    while not predicate():
        await asyncio.sleep(0.01)
