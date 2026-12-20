"""The periodic sweep: expire IOs, pay days, refund, pay out, purge plays, release files. One
singleton actor ticks it, and a Postgres lock keeps two runs from overlapping (a singleton alone
has no lease)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from ohra import ActorContext, Behavior, Behaviors, PostStop, Signal, TimerScheduler
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import assets, closing, delivery, install, ios, settlement
from promoreel.media import Media
from promoreel.payments import Stripe

SWEEP_LOCK = 0x73776570  # "swep"; not db._LOCK, the migration lock


class _Tick:
    pass


async def locked(pool: AsyncConnectionPool, run: Callable[[], Awaitable[None]]) -> bool:
    """Run `run` while holding the sweep lock; False, without running, when another has it.
    The lock is the connection's transaction, so it frees if the pod dies."""
    async with pool.connection() as conn:
        cur = await conn.execute("select pg_try_advisory_xact_lock(%s)", (SWEEP_LOCK,))
        row = await cur.fetchone()
        if row is None or not row[0]:
            return False
        await run()
        return True


async def steps(
    pool: AsyncConnectionPool,
    stripe: Stripe | None,
    now: Callable[[], datetime],
    media: Media | None = None,  # None: files are not released
) -> None:
    log = logging.getLogger("promoreel")
    gone: list[str] = []  # released files, whose bytes go once that step has committed

    async def release_files(conn: AsyncConnection) -> None:
        # Once a day, on the sweeps of 18:00-18:10 UTC (03:00 in Tokyo): it holds the file lock
        # and reads every IO. Twice does no harm, and a day missed is made up the next.
        at = now().astimezone(UTC)
        if media and at.hour == 18 and at.minute < 10:
            gone.extend(await assets.release_settled(conn, at))

    async def pay_out(conn: AsyncConnection) -> None:
        if stripe:
            await settlement.refresh_accounts(conn, stripe)
            await settlement.pay_out(conn, stripe, now())

    # In this order: a stopped org's waiting IO closes for that reason before expiry closes it;
    # closing orgs and paying out come after the refunds, so one made this run neither holds its
    # organisation open nor sits in the balance. One step failing doesn't stop the rest.
    run: list[tuple[str, Callable[[AsyncConnection], Awaitable[object]]]] = [
        ("Closing stopped orgs' IOs failed", lambda c: ios.close_stopped(c, stripe=stripe)),
        ("IO expiry sweep failed", lambda c: ios.expire_overdue(c, stripe=stripe)),
        ("Paying days failed", lambda c: settlement.pay_passed_days(c, stripe=stripe)),
        ("Refunding days failed", lambda c: settlement.refund_owed(c, stripe)),
        ("Closing organisations failed", lambda c: closing.close_finished(
            c, now(), stripe=stripe
        )),
        ("Paying out failed", pay_out),
        ("Purging plays failed", lambda c: delivery.purge(c, now())),
        ("Releasing settled IOs' files failed", release_files),
    ]
    async with pool.connection() as conn:
        if not install.CURRENCY and not await install.load(conn):
            return  # not set up yet: nothing can be owed
    for failed, step in run:
        try:
            async with pool.connection() as conn:
                await step(conn)
        except Exception:
            log.exception(failed)
    if media:
        await assets.unlink(pool, gone, media.delete)


def sweeper(run: Callable[[], Awaitable[bool]], every_s: float = 300.0) -> Behavior[Any]:
    """Calls `run` every `every_s`, the first time after one period; a tick while a run is
    still going is skipped."""

    def start(timers: TimerScheduler[Any]) -> Behavior[Any]:
        timers.start_timer_with_fixed_delay("sweep", _Tick(), every_s)
        running: asyncio.Task[bool] | None = None

        def on_tick(_msg: Any) -> Behavior[Any]:
            nonlocal running
            if running is None or running.done():
                running = asyncio.create_task(_logged(run), name="sweep-run")
            return Behaviors.same

        def on_signal(_ctx: ActorContext[Any], sig: Signal) -> Behavior[Any]:
            if sig is PostStop and running is not None:
                running.cancel()  # a run in flight must not outlive the pool
            return Behaviors.same

        return Behaviors.receive_message(on_tick).receive_signal(on_signal)

    return Behaviors.with_timers(start)


async def _logged(run: Callable[[], Awaitable[bool]]) -> bool:
    try:
        return await run()
    except Exception:
        logging.getLogger("promoreel").exception("Sweep failed")
        return False
