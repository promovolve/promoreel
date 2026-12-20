import asyncio

from ohra.testkit import ActorTestKit
from psycopg_pool import AsyncConnectionPool

from promoreel.sweep import locked, sweeper


async def test_only_one_sweep_runs_at_a_time(pool: AsyncConnectionPool) -> None:
    release = asyncio.Event()
    started = asyncio.Event()
    ran = 0

    async def slow() -> None:
        nonlocal ran
        ran += 1
        started.set()
        await release.wait()

    first = asyncio.create_task(locked(pool, slow))
    await asyncio.wait_for(started.wait(), 2)
    assert await locked(pool, slow) is False
    release.set()
    assert await first is True
    assert ran == 1


async def test_the_lock_is_free_after_a_run(pool: AsyncConnectionPool) -> None:
    async def nop() -> None:
        pass

    assert await locked(pool, nop) is True
    assert await locked(pool, nop) is True


async def test_the_sweeper_skips_a_tick_while_running() -> None:
    release = asyncio.Event()
    starts = 0
    finished = asyncio.Event()

    async def run() -> bool:
        nonlocal starts
        starts += 1
        await release.wait()
        finished.set()
        return True

    async with ActorTestKit() as kit:
        kit.spawn(sweeper(run, every_s=0.05), "sweeper")
        await asyncio.sleep(0.3)
        assert starts == 1
        release.set()
        await asyncio.wait_for(finished.wait(), 1)


async def test_stopping_the_sweeper_cancels_a_run_in_flight() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def run() -> bool:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return True

    async with ActorTestKit() as kit:
        kit.spawn(sweeper(run, every_s=0.05), "sweeper")
        await asyncio.wait_for(started.wait(), 1)
    await asyncio.wait_for(cancelled.wait(), 1)
