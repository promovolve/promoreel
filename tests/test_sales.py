from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, ios, sales
from promoreel.dayparts import Daypart
from promoreel.ios import Io, accept
from helpers import paint
from test_ios import AT, MON, Market, _sent, _sha, kinds, market  # pyright: ignore
from fake_stripe import PAY


async def _two(conn: AsyncConnection, m: Market, rush: Daypart) -> tuple[Io, Io]:
    """One accepted IO on MON..MON+2 and one pending on MON+1..MON+3, both Rush."""
    a = await _sent(conn, m, [("day", MON, 3)], daypart=rush.id)
    await accept(conn, m.owner.id, a.id, {}, AT, stripe=PAY)
    b = await _sent(conn, m, [("day", MON + timedelta(1), 3)], daypart=rush.id)
    return a, b


async def test_grid_counts_sold_pending_and_free(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        await _two(conn, m, rush)
        rows = {r.daypart.name: r for r in await sales.grid(conn, m.slot.id, MON, 7)}
        c = rows["Rush"].cells
        assert [(x.sold, x.pending, x.free) for x in c[:4]] == [
            (1, 0, 1),
            (1, 1, 0),
            (1, 1, 0),
            (0, 1, 1),
        ]
        assert [x.runs for x in c] == [True] * 5 + [False] * 2  # Sat, Sun: no hours
        assert c[0].day == MON and c[0].positions == 2


async def test_contested_day_counts(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        a = await _sent(conn, m, [("day", MON, 1)], daypart=rush.id)
        await accept(conn, m.owner.id, a.id, {}, AT, stripe=PAY)
        await _sent(conn, m, [("day", MON, 1), ("day", MON, 1)], daypart=rush.id)
        cell = (await sales.counts(conn, rush.id, [MON]))[MON]
        assert cell == (1, 2)
        c = next(
            r for r in await sales.grid(conn, m.slot.id, MON, 1) if r.daypart.id == rush.id
        ).cells[0]
        assert (c.free, c.contested) == (0, 1)


async def test_runs_and_summary(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        a, b = await _two(conn, m, rush)
        out = await sales.runs(conn, m.slot.id, MON, MON + timedelta(6))
        assert [(r.io_id, r.status) for r in out] == [(a.id, "accepted"), (b.id, "pending")]
        r = out[0]
        assert (r.advertiser, r.number, r.first, r.last) == (
            "Foods",
            a.number,
            MON,
            MON + timedelta(2),
        )
        assert r.dates == [MON + timedelta(i) for i in range(3)] and r.hours == [5, 5, 5]
        assert r.share == 2400 and r.expires_at is None
        assert out[1].expires_at == b.expires_at
        s = await sales.summary(conn, m.slot.id, MON, 7)
        assert (s.sold, s.pending) == (3, 1)
        assert (
            s.total == 5 * 2 + 5 + 7 and s.upcoming == 2400
        )  # Rush 2, Noon 1, Night 1 (closed, daily)
        assert await sales.upcoming(conn, m.slot.id) == 2400


async def test_line_shares_match_share(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        a, b = await _two(conn, m, rush)
        for io in (a, b):
            got = await sales.line_shares(conn, io.id, io.fee_pct)
            assert sum(got.values()) == 2400 == await ios.share(conn, io)


async def test_only_open_pending_ios_count_as_pending(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        gone = [await _sent(conn, m, [("day", MON, 1)], daypart=rush.id) for _ in range(3)]
        await ios.decline(conn, m.owner.id, gone[0].id, "no", AT, stripe=PAY)
        await ios.withdraw(conn, m.advertiser.id, gone[1].id, AT, stripe=PAY)
        await ios.expire_overdue(conn, datetime(2027, 6, 1, tzinfo=UTC), stripe=PAY)
        assert (await sales.counts(conn, rush.id, [MON]))[MON] == (
            0,
            0,
        )  # declined, withdrawn, expired
        await _sent(conn, m, [("day", MON, 1)], daypart=rush.id)
        assert (await sales.counts(conn, rush.id, [MON]))[MON] == (0, 1)
        assert (await sales.summary(conn, m.slot.id, MON, 7)).pending == 1


async def test_cancelled_booking_is_not_sold_and_an_ioless_one_is(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        sha = await _sha(conn, m)
        a = await bookings.book(conn, m.slot.id, sha, MON, MON, daypart_id=rush.id)
        await bookings.book(conn, m.slot.id, sha, MON, MON, daypart_id=rush.id)
        assert (await sales.counts(conn, rush.id, [MON]))[MON] == (2, 0)  # no IO behind them
        await bookings.cancel(conn, a)
        assert (await sales.counts(conn, rush.id, [MON]))[MON] == (1, 0)
        assert (await sales.summary(conn, m.slot.id, MON, 7)).sold == 1


async def test_line_shares_when_the_kind_no_longer_runs(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        io = await _sent(conn, m, [("week", MON, 1)], daypart=rush.id)  # ¥6,000, 5 running days
        (line,) = await sales.line_shares(conn, io.id, io.fee_pct)
        assert (await sales.line_shares(conn, io.id, io.fee_pct))[line] == 4800
        # a sent IO holds its dates' hours; drop them so only the template speaks
        await conn.execute("delete from timetable_days where slot_id = %s", (m.slot.id,))
        await paint(conn, m.slot.id, {(wd, h): "Other" for wd in range(7) for h in range(24)})
        got = await sales.line_shares(conn, io.id, io.fee_pct)  # now over the 7 calendar days
        assert got == {line: 4803} and await ios.share(conn, io) == 4803
