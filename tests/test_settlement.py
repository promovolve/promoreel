import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from stripe import APIConnectionError

from promoreel import accounts, dayparts, delivery
from promoreel.ios import accept, io_lines, withdraw
from promoreel.market import set_settings
from promoreel.payments import Stripe
from promoreel.plays import record_upload
from promoreel.screens import Screen, remove
from helpers import paired
from promoreel.settlement import (
    CancelSums,
    Day,
    SettlementError,
    cancel_from,
    cancel_preview,
    cancel_sums,
    cancelled,
    close_day,
    decide_review,
    make_days,
    pay_passed_days,
    refund_owed,
    shares,
    split,
)
from promoreel.slots import SlotError
from fake_stripe import PAY, FakeStripe
from conftest import FIXED, UI
from helpers import as_screen, paint
from test_delivery import aired, local, looped
from test_ios import AT, MON, Market, _sent, make_slot, market  # pyright: ignore
from test_plays import IP, ev


def test_split_puts_the_remainder_on_the_last_day() -> None:
    assert split(1000, 20, 3) == [(333, 66), (333, 66), (334, 66)]


def test_split_never_takes_more_fee_than_a_day() -> None:
    assert all(f <= a for a, f in split(2, 100, 3))


def test_shares_add_up() -> None:
    for pct in (0, 40, 100):
        assert sum(shares(334, 66, pct)) == 334
    assert shares(334, 66, 100) == (334, 0, 0)


TOKYO = datetime(2026, 12, 7, tzinfo=UTC) - timedelta(hours=9)  # MON 00:00 in Tokyo


async def _line(
    conn: AsyncConnection, m: Market, tz: str | None = None, stripe: Stripe = PAY
) -> UUID:
    """An accepted 3000 yen line, MON to MON + 2, at 20 %."""
    await set_settings(conn, 20, 72)
    slot = await make_slot(conn, m.owner, "Far", tz) if tz else None
    io = await _sent(conn, m, [("day", MON, 3)], slot=slot, stripe=stripe)
    await accept(
        conn,
        m.owner.id,
        io.id,
        {"price": "¥1"},
        datetime(2026, 12, 1, 3, tzinfo=UTC),
        stripe=stripe,
    )
    cur = await conn.execute("select id from io_lines where io_id = %s", (io.id,))
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_make_days_splits_over_the_given_days(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 3)])
        cur = await conn.execute("select id from io_lines where io_id = %s", (io.id,))
        line = (await cur.fetchone())[0]  # type: ignore[index]
        await make_days(conn, line, [MON, MON + timedelta(2)], 1001, 10)
        cur = await conn.execute("select day, amount from io_days where line_id = %s", (line,))
        rows = await cur.fetchall()
        assert [d for d, _ in rows] == [MON, MON + timedelta(2)]
        assert sum(a for _, a in rows) == 1001


async def _operator(conn: AsyncConnection) -> accounts.User:
    return await accounts.make_operator(conn, "op@example.com")


async def _decided(conn: AsyncConnection) -> CancelSums:
    """What the decided days split into."""
    cur = await conn.execute(
        "select line_id, day, amount, fee, status, release_pct from io_days"
        " where status <> 'waiting'"
    )
    return cancel_sums(Day(*r) for r in await cur.fetchall())


async def _payable(conn: AsyncConnection, m: Market) -> tuple[int, int]:
    """(owner, fee) of the decided days"""
    s = await _decided(conn)
    return s.owner, s.fee


async def test_days_are_paid_after_they_pass_in_the_slot_timezone(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _line(conn, m)
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=23), stripe=PAY) == 0
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY) == 1
        assert await _payable(conn, m) == (800, 200)


async def test_a_day_in_honolulu_is_not_paid_at_tokyos_midnight(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _line(conn, m, "Pacific/Honolulu")
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY) == 0


async def test_paying_every_day_moves_it_to_the_owner(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _line(conn, m)
        assert await pay_passed_days(conn, TOKYO + timedelta(days=3), stripe=PAY) == 3
        assert sum(await _payable(conn, m)) == 3000


async def test_a_day_is_paid_or_released_once(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await _line(conn, m)
        at = TOKYO + timedelta(hours=25)
        assert await pay_passed_days(conn, at, stripe=PAY) == 1
        assert await pay_passed_days(conn, at, stripe=PAY) == 0
        stale = Day(line, MON, 1000, 200, "waiting", 0)
        done = await close_day(conn, stale, status="released", release_pct=100, at=at, stripe=PAY)
        assert done.status == "paid"
        assert await _payable(conn, m) == (800, 200)


async def test_cancel_from_releases_the_rest(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        noon = TOKYO + timedelta(hours=12)
        await cancel_from(
            conn,
            line,
            first=MON + timedelta(1),
            pct=100,
            reason="Oops",
            by=op,
            at=noon,
            stripe=PAY,
        )
        assert (await _decided(conn)).back == 2000
        cur = await conn.execute(
            "select b.last_day from io_lines l join bookings b on b.id = l.booking_id"
        )
        assert await cur.fetchone() == (MON,)
        cur = await conn.execute("select status from io_days order by day")
        assert await cur.fetchall() == [("waiting",), ("released",), ("released",)]
        cur = await conn.execute("select cancelled_from, cancel_reason from io_lines")
        assert await cur.fetchone() == (MON + timedelta(1), "Oops")
        cur = await conn.execute("select status from ios")
        assert await cur.fetchone() == ("accepted",)


async def test_cancel_from_part_splits_the_rest(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        noon = TOKYO + timedelta(hours=12)
        await cancel_from(
            conn, line, first=MON + timedelta(1), pct=40, reason="Half", by=op, at=noon, stripe=PAY
        )
        assert (await _decided(conn)).back == 2 * 400
        cur = await conn.execute("select status, release_pct from io_days order by day")
        assert (await cur.fetchall())[1:] == [("part", 40)] * 2
        assert await _payable(conn, m) == (2 * (1000 - 400 - 120), 2 * 120)


async def test_cancel_from_the_first_day_cancels_the_booking(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        await cancel_from(
            conn, line, first=MON, pct=100, reason="Oops", by=op, at=TOKYO, stripe=PAY
        )
        cur = await conn.execute("select status from bookings")
        assert await cur.fetchone() == ("cancelled",)


async def test_cancel_from_refusals(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        nope = accounts.User(op.id, op.email, "", False)
        later = TOKYO + timedelta(hours=25)
        for by, first, pct, reason, at, why in [
            (nope, MON, 100, "x", TOKYO, "operator"),
            (op, MON, 100, " ", TOKYO, "reason"),
            (op, MON, 101, "x", TOKYO, "0 to 100"),
            (op, MON, 100, "x", later, "today or a later"),  # a passed day
            (op, MON + timedelta(3), 100, "x", TOKYO, "today or a later"),
        ]:
            with pytest.raises(SettlementError, match=why):
                await cancel_from(
                    conn, line, first=first, pct=pct, reason=reason, by=by, at=at, stripe=PAY
                )
        await cancel_from(conn, line, first=MON, pct=100, reason="x", by=op, at=TOKYO, stripe=PAY)
        with pytest.raises(SettlementError, match="No running"):
            await cancel_from(
                conn, line, first=MON, pct=100, reason="x", by=op, at=TOKYO, stripe=PAY
            )


async def test_cancel_before_the_first_day_is_a_full_cancel(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        early = TOKYO - timedelta(days=2)
        await cancel_from(
            conn, line, first=MON - timedelta(2), pct=100, reason="x", by=op, at=early, stripe=PAY
        )
        cur = await conn.execute("select status from bookings")
        assert await cur.fetchone() == ("cancelled",)
        cur = await conn.execute("select status from io_days")
        assert await cur.fetchall() == [("released",)] * 3
        cur = await conn.execute("select cancelled_from from io_lines")
        assert await cur.fetchone() == (MON,)


async def test_a_second_cancel_from_an_earlier_or_later_day_is_refused(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        d1, d2 = MON + timedelta(1), MON + timedelta(2)
        await cancel_from(conn, line, first=d1, pct=100, reason="a", by=op, at=TOKYO, stripe=PAY)
        cur = await conn.execute("select * from io_days order by day")
        days = await cur.fetchall()
        for first in (d2, d1):
            with pytest.raises(SettlementError, match="already cancelled"):
                await cancel_from(
                    conn, line, first=first, pct=100, reason="b", by=op, at=TOKYO, stripe=PAY
                )
        cur = await conn.execute(
            "select b.last_day from io_lines l join bookings b on b.id = l.booking_id"
        )
        assert await cur.fetchone() == (MON,)
        cur = await conn.execute("select cancelled_from, cancel_reason from io_lines")
        assert await cur.fetchone() == (d1, "a")
        cur = await conn.execute("select * from io_days order by day")
        assert await cur.fetchall() == days


async def test_days_paid_by_the_sweep_are_dated_at_its_time(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    t = TOKYO + timedelta(hours=25)
    async with pool.connection() as conn:
        await _line(conn, m)
        await pay_passed_days(conn, t, stripe=PAY)
        cur = await conn.execute("select decided_at from io_days where status = 'paid'")
        assert await cur.fetchall() == [(t,)]


async def _race(pool: AsyncConnectionPool, first: str) -> None:
    """A cancels from MON+1 while B sweeps every passed day; whoever opens first holds the locks,
    the other starts then and decides only what is still waiting: a cancel waits for the sweep,
    a sweep skips the days the cancel holds."""
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
    sweep_at = TOKYO + timedelta(days=3)
    noon = TOKYO + timedelta(hours=12)

    async def cancel(conn: AsyncConnection) -> None:
        await cancel_from(
            conn, line, first=MON + timedelta(1), pct=50, reason="x", by=op, at=noon, stripe=PAY
        )

    async def sweep(conn: AsyncConnection) -> None:
        await pay_passed_days(conn, sweep_at, stripe=PAY)

    one, two = (cancel, sweep) if first == "cancel" else (sweep, cancel)
    async with pool.connection() as a, pool.connection() as b:
        tx_a, tx_b = a.transaction(), b.transaction()
        await tx_a.__aenter__()
        await one(a)  # holds its locks, not committed
        await tx_b.__aenter__()
        task = asyncio.create_task(two(b))
        await asyncio.sleep(0.3)
        assert task.done() == (first == "cancel")
        await tx_a.__aexit__(None, None, None)
        await asyncio.wait_for(task, 5)
        await tx_b.__aexit__(None, None, None)
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*), count(distinct day) from io_days")
        assert await cur.fetchone() == (3, 3)
        cur = await conn.execute("select count(*) from io_days where status = 'waiting'")
        assert await cur.fetchone() == (0,)


async def test_a_sweep_and_a_cancel_at_once_decide_each_day_once(
    pool: AsyncConnectionPool,
) -> None:
    await asyncio.wait_for(_race(pool, "cancel"), 5)


async def test_a_cancel_and_a_sweep_at_once_decide_each_day_once(
    pool: AsyncConnectionPool,
) -> None:
    await asyncio.wait_for(_race(pool, "sweep"), 5)


# --- pay on delivery: a venue-screen day pays when delivered, else waits for the operator ------

UP = TOKYO + timedelta(hours=24)  # Tue 00:00 in Tokyo: MON has passed, the screen uploads
SIX = TOKYO + timedelta(hours=30)  # Tue 06:00 in Tokyo


async def _screen(
    pool: AsyncConnectionPool, days: int = 1, lines: int = 1
) -> tuple[Market, list[UUID], list[UUID], Screen]:
    """`lines` accepted lines of Evening (17-18) on a Tokyo screen slot from MON for `days` days,
    one screen bought; ¥100 a day at 20 %. Returns the market, lines, bookings and screen."""
    m = await market(pool)
    async with pool.connection() as conn:
        await set_settings(conn, 20, 72)
        await as_screen(conn, m.slot.id)
        screen, _ = await paired(conn, m.slot.id, "Till")
        cells = {(wd, h): "Evening" for wd in range(days) for h in (17, 18)}
        kinds = await paint(conn, m.slot.id, cells)
        io = await _sent(conn, m, [("day", MON, days)] * lines, daypart=kinds["Evening"])
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=PAY)
        got = await io_lines(conn, io.id)
        assert all(ln.booking_id and ln.screens == 1 for ln in got)
        return m, [ln.id for ln in got], [ln.booking_id for ln in got if ln.booking_id], screen


def _delivered(booking: UUID, pct: int, day: date = MON) -> list[dict[str, Any]]:
    """Events for `day`'s Evening that deliver `pct`% (on air in full, `pct` of 50 loops played),
    uploaded at the next 00:00."""
    up = local(day + timedelta(1), 0)
    return aired(local(day, 17), 7200, up) + looped(booking, local(day, 17), 50, pct // 2, up=up)


async def _day(conn: AsyncConnection, line: UUID, day: date = MON) -> tuple[Any, ...]:
    cur = await conn.execute(
        "select status, release_pct, review_at from io_days where line_id = %s and day = %s",
        (line, day),
    )
    row = await cur.fetchone()
    assert row
    return row


async def _settled(conn: AsyncConnection) -> int:
    return (await _decided(conn)).days


async def _in_review(pool: AsyncConnectionPool, pct: int = 72) -> tuple[Market, UUID]:
    """A one-day line delivered `pct`%, gone to review at Tue 06:00."""
    m, [line], [booking], screen = await _screen(pool)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(booking, pct))
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, SIX)
    return m, line


async def test_a_page_day_pays_when_it_passes(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await _line(conn, m)
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY) == 1
        assert await _day(conn, line) == ("paid", 0, None)
        assert await _payable(conn, m) == (800, 200)
        cur = await conn.execute("select count(*) from delivery_days")
        assert await cur.fetchone() == (0,)


async def test_a_delivered_screen_day_pays_without_waiting(pool: AsyncConnectionPool) -> None:
    m, [line], [booking], screen = await _screen(pool)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(booking, 100))
        assert await pay_passed_days(conn, UP + timedelta(minutes=5), stripe=PAY) == 1
        assert await _day(conn, line) == ("paid", 0, None)
        assert await _payable(conn, m) == (80, 20)
        cur = await conn.execute("select delivered_pct, refund_pct from delivery_days")
        assert await cur.fetchall() == [(100, 0)]


async def test_a_short_day_waits_until_six(pool: AsyncConnectionPool) -> None:
    m, [line], [booking], screen = await _screen(pool)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(booking, 72))
        assert await pay_passed_days(conn, SIX - timedelta(minutes=1), stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, None)
        assert await _settled(conn) == 0
        assert await _payable(conn, m) == (0, 0)


async def test_a_short_day_goes_to_review_at_six(pool: AsyncConnectionPool) -> None:
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        assert await _settled(conn) == 0
        assert await _payable(conn, m) == (0, 0)
        cur = await conn.execute("select delivered_pct, refund_pct from delivery_days")
        assert await cur.fetchall() == [(72, 28)]
        # a later sweep keeps the day waiting and the time it went to review
        assert await pay_passed_days(conn, SIX + timedelta(days=3), stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, SIX)
        assert await _settled(conn) == 0


async def test_late_events_lift_a_review_day_to_paid(pool: AsyncConnectionPool) -> None:
    m, [line], [booking], screen = await _screen(pool)
    async with pool.connection() as conn:
        early = aired(local(MON, 17), 3600) + looped(booking, local(MON, 17), 25, 25)
        await record_upload(conn, screen, IP, UP, early)
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, SIX)
        up = SIX + timedelta(hours=1)
        late = aired(local(MON, 18), 3600, up) + looped(booking, local(MON, 18), 25, 25, up=up)
        await record_upload(conn, screen, IP, up, late)
        assert await pay_passed_days(conn, up, stripe=PAY) == 1
        assert (await _day(conn, line))[:2] == ("paid", 0)
        assert await _payable(conn, m) == (80, 20)


async def test_a_file_credit_alone_stays_in_review(pool: AsyncConnectionPool) -> None:
    m, [line], [booking], screen = await _screen(pool)
    async with pool.connection() as conn:
        events = aired(local(MON, 17), 7200) + looped(booking, local(MON, 17), 40, 40)
        for i in range(10):  # 10 more loops, each missing the ad on a file error
            t, loop, p = (UP - local(MON, 18, 40 + i)).total_seconds(), str(uuid4()), uuid4()
            events += [
                {"event": "loop_start", "loop": loop, "age": t},
                ev(p, "impression", t - 1, booking, loop=loop),
                ev(p, "error", t - 2, booking, reason="file"),
                {"event": "loop_end", "loop": loop, "age": t - 59},
            ]
        await record_upload(conn, screen, IP, UP, events)
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, SIX)
        cur = await conn.execute(
            "select file_missed, delivered_pct, refund_pct from delivery_days"
        )
        assert await cur.fetchall() == [(10, 80, 0)]  # credited in full, yet not paid
        assert await _settled(conn) == 0
        assert await _payable(conn, m) == (0, 0)


async def test_one_failing_day_does_not_block_the_others(
    pool: AsyncConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, lines, bookings, screen = await _screen(pool, lines=2)
    bad = min(lines)  # swept first: the other must still be paid after it fails
    good = bookings[lines.index(max(lines))]
    real = delivery.rollup

    async def broken(conn: AsyncConnection, line_id: UUID, day: date) -> delivery.Measure:
        got = await real(conn, line_id, day)
        if line_id == bad:
            await conn.execute("select 1 / 0")  # fails after writing its rows
        return got

    monkeypatch.setattr(delivery, "rollup", broken)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(good, 100))
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 1
        assert await _day(conn, bad) == (
            "waiting",
            0,
            SIX,
        )  # a failing day still reaches the operator
        assert (await _day(conn, max(lines)))[:2] == ("paid", 0)
        cur = await conn.execute("select line_id from delivery_days")
        assert await cur.fetchall() == [(max(lines),)]  # the failed day's rows rolled back
        assert await _payable(conn, m) == (80, 20)


async def test_operator_decides_a_refund(pool: AsyncConnectionPool) -> None:
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        at = SIX + timedelta(hours=3)
        d = await decide_review(conn, line, MON, refund_pct=28, by=op, at=at, stripe=PAY)
        assert (d.status, d.release_pct) == ("part", 28)
        assert shares(100, 20, 28) == (28, 58, 14)
        assert (await _decided(conn)).back == 28
        assert await _payable(conn, m) == (58, 14)
        cur = await conn.execute("select decided_at from io_days")
        assert await cur.fetchone() == (at,)


async def test_a_refund_of_0_pays_and_of_100_releases(pool: AsyncConnectionPool) -> None:
    m, [line], _, _ = await _screen(pool, days=2)  # nothing ever plays
    tue = MON + timedelta(1)
    async with pool.connection() as conn:
        op = await _operator(conn)
        assert await pay_passed_days(conn, SIX + timedelta(days=1), stripe=PAY) == 0  # Wed 06:00
        assert [(await _day(conn, line, d))[0] for d in (MON, tue)] == ["waiting"] * 2
        paid = await decide_review(conn, line, MON, refund_pct=0, by=op, stripe=PAY)
        released = await decide_review(conn, line, tue, refund_pct=100, by=op, stripe=PAY)
        assert (paid.status, paid.release_pct) == ("paid", 0)
        assert (released.status, released.release_pct) == ("released", 100)
        assert (await _decided(conn)).back == 100
        assert await _payable(conn, m) == (80, 20)


async def test_only_the_operator_decides(pool: AsyncConnectionPool) -> None:
    _, [line], [booking], screen = await _screen(pool, days=2)
    tue = MON + timedelta(1)
    async with pool.connection() as conn:
        op = await _operator(conn)
        await record_upload(conn, screen, IP, UP, _delivered(booking, 72))
        assert (
            await pay_passed_days(conn, SIX, stripe=PAY) == 0
        )  # MON in review; Tue not yet passed
        nope = accounts.User(op.id, op.email, "", False)
        for by, day, pct, why in [
            (nope, MON, 28, "operator"),
            (op, MON, 101, "0 to 100"),
            (op, MON, -1, "0 to 100"),
            (op, tue, 0, "under review"),
            (op, MON + timedelta(7), 0, "under review"),  # no such day
        ]:
            with pytest.raises(SettlementError, match=why):
                await decide_review(conn, line, day, refund_pct=pct, by=by, stripe=PAY)
        assert await _settled(conn) == 0
        assert await _day(conn, line) == ("waiting", 0, SIX)


async def test_a_decided_day_is_not_decided_twice(pool: AsyncConnectionPool) -> None:
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        await decide_review(conn, line, MON, refund_pct=28, by=op, stripe=PAY)
        with pytest.raises(SettlementError, match="already decided"):
            await decide_review(conn, line, MON, refund_pct=100, by=op, stripe=PAY)
        assert await _settled(conn) == 1
        assert (await _day(conn, line))[:2] == ("part", 28)
        assert await pay_passed_days(conn, SIX + timedelta(days=1), stripe=PAY) == 0
        assert await _payable(conn, m) == (58, 14)


async def test_cancelling_a_line_leaves_its_review_days_to_the_operator(
    pool: AsyncConnectionPool,
) -> None:
    """A review day is always before today, and a cancel only reaches today on: it closes the
    later waiting days as it always did and leaves the short day for the operator."""
    m, [line], [booking], screen = await _screen(pool, days=3)
    async with pool.connection() as conn:
        op = await _operator(conn)
        await record_upload(conn, screen, IP, UP, _delivered(booking, 72))
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        tue = MON + timedelta(1)
        await cancel_from(conn, line, first=tue, pct=100, reason="x", by=op, at=SIX, stripe=PAY)
        assert (await _decided(conn)).back == 200
        assert await _day(conn, line) == ("waiting", 0, SIX)
        for d in (tue, tue + timedelta(1)):
            assert (await _day(conn, line, d))[:2] == ("released", 100)
        d = await decide_review(conn, line, MON, refund_pct=28, by=op, stripe=PAY)
        assert d.status == "part"
        assert await _payable(conn, m) == (58, 14)


async def test_a_page_day_that_fails_to_close_never_reaches_review(
    pool: AsyncConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = await market(pool)

    async def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("close broke")

    async with pool.connection() as conn:
        line = await _line(conn, m)
        monkeypatch.setattr("promoreel.settlement.close_day", boom)
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=30), stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, None)
        assert await delivery.review_days(conn) == []


async def _unscreen(conn: AsyncConnection, m: Market) -> None:
    """Removes the slot's screens, as the owner may once its line ends."""
    cur = await conn.execute("select id from screens where slot_id = %s", (m.slot.id,))
    for (s,) in await cur.fetchall():
        await remove(conn, m.slot.id, s)


async def test_a_short_day_stays_in_review_when_the_slot_turns_page(
    pool: AsyncConnectionPool,
) -> None:
    """The final review's probe: the line's bought screens, not the slot's type now, decide
    that a day is measured."""
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        await _unscreen(conn, m)
        await conn.execute("update slots set placement = 'page' where id = %s", (m.slot.id,))
        assert [d.line_id for d in await delivery.review_days(conn)] == [line]
        assert await pay_passed_days(conn, SIX + timedelta(days=1), stripe=PAY) == 0
        assert await _day(conn, line) == ("waiting", 0, SIX)
        assert await _settled(conn) == 0
        assert await _payable(conn, m) == (0, 0)


async def test_the_type_is_locked_while_a_day_waits(pool: AsyncConnectionPool) -> None:
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        await _unscreen(conn, m)
        # its sales are long past, so only the waiting day holds the lock
        await conn.execute("update bookings set first_day = '2020-01-06', last_day = '2020-01-06'")
        with pytest.raises(SlotError, match="waits"):
            await dayparts.set_placement(conn, m.owner.id, m.slot.id, "page")
        await decide_review(conn, line, MON, refund_pct=28, by=await _operator(conn), stripe=PAY)
        assert (await dayparts.set_placement(conn, m.owner.id, m.slot.id, "page")).placement == (
            "page"
        )


async def test_the_preview_is_what_the_cancel_records(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        first = MON + timedelta(1)
        p = await cancel_preview(conn, line, first, 50)
        assert p == CancelSums(days=2, back=1_000, owner=800, fee=200)
        await cancel_from(
            conn, line, first=first, pct=50, reason="Closed", by=op, at=FIXED, stripe=PAY
        )
        c = await cancelled(conn, line)
        assert c
        assert (c.first, c.pct, c.reason, c.by, c.sums) == (
            first,
            50,
            "Closed",
            "op@example.com",
            p,
        )


async def test_odd_fees_round_the_same_way(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m, stripe=pay)
        await conn.execute("update io_days set fee = 7 where line_id = %s", (line,))
        p = await cancel_preview(conn, line, MON, 33)
        assert p == CancelSums(days=3, back=990, owner=3 * 666, fee=12)
        await cancel_from(conn, line, first=MON, pct=33, reason="Odd", by=op, at=FIXED, stripe=pay)
        c = await cancelled(conn, line)
        assert c and c.sums == p
        await conn.commit()
        assert await refund_owed(conn, pay, line) == 3
    assert sum(q["amount"] for n, q in fake.calls if n == "refunds.create") == p.back
    fees = sum(q["amount"] for n, q in fake.calls if n == "application_fees.refunds.create")
    assert fees == 3 * 7 - p.fee


async def test_a_line_not_cancelled_has_no_record(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await _line(conn, m)
        assert await cancelled(conn, line) is None


# --- days that go back to the advertiser are refunded on the charge ---------------------------


async def test_a_part_day_refunds_its_share_and_fee(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    wed = MON + timedelta(2)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m, stripe=pay)
        await cancel_from(conn, line, first=wed, pct=30, reason="x", by=op, at=TOKYO, stripe=pay)
        assert "refunds.create" not in fake.names()  # decided first, refunded after
        await conn.commit()
        assert await refund_owed(conn, pay, line) == 1
        cur = await conn.execute("select payment_intent, application_fee from ios")
        intent, fee_id = await cur.fetchone()  # type: ignore[misc]
        cur = await conn.execute("select refund from io_days where day = %s", (wed,))
        (refund,) = await cur.fetchone()  # type: ignore[misc]
    assert shares(1000, 200, 30) == (300, 560, 140)
    (n1, re), (n2, fr) = fake.calls[-2:]
    assert (n1, re["payment_intent"], re["amount"], re["stripe_account"]) == (
        "refunds.create", intent, 300, "acct_mart",
    )  # fmt: skip
    assert re["idempotency_key"] == f"promoreel-day-{line}-{wed}-refund"
    assert re["metadata"] == {"promoreel_line": str(line), "promoreel_day": wed.isoformat()}
    assert (n2, fr["id"], fr["amount"], fr["idempotency_key"]) == (
        "application_fees.refunds.create", fee_id, 60, f"promoreel-day-{line}-{wed}-fee",
    )  # fmt: skip
    assert "stripe_account" not in fr  # the fee is the platform's
    assert str(refund).startswith("re_")


async def test_a_paid_day_moves_nothing_on_stripe(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        line = await _line(conn, m, stripe=pay)
        before = list(fake.calls)
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=25), stripe=pay) == 1
        assert await _day(conn, line) == ("paid", 0, None)
        cur = await conn.execute("select refund from io_days where day = %s", (MON,))
        assert await cur.fetchone() == (None,)
    assert fake.calls == before


async def test_withdrawing_an_accepted_io_refunds_each_waiting_day(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        await set_settings(conn, 20, 72)
        io = await _sent(conn, m, [("day", MON + timedelta(3), 3)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=pay)
        await withdraw(conn, m.advertiser.id, io.id, AT, stripe=pay)
        await conn.commit()
        assert await refund_owed(conn, pay, io.id) == 3
        cur = await conn.execute("select status, refund from io_days order by day")
        days = await cur.fetchall()
    refunds = [p for n, p in fake.calls if n == "refunds.create"]
    fees = [p for n, p in fake.calls if n == "application_fees.refunds.create"]
    assert [(p["payment_intent"], p["amount"]) for p in refunds] == [(io.payment_intent, 1000)] * 3
    assert [p["amount"] for p in fees] == [200] * 3
    assert [s for s, _ in days] == ["released"] * 3 and all(r for _, r in days)


def _refuse(fake: FakeStripe, day: date) -> Any:
    """Stripe refuses `day`'s refund until the returned create is put back."""
    create = fake.v1.refunds.create

    def refuse(params: dict[str, Any], options: dict[str, Any]) -> Any:
        if params["metadata"]["promoreel_day"] == day.isoformat():
            raise APIConnectionError("down")
        return create(params, options)

    fake.v1.refunds.create = refuse
    return create


async def test_a_refund_stripe_refuses_is_owed_until_it_goes_through_once(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    _, [line], _, _ = await _screen(pool, days=2)  # nothing ever plays: both days to review
    tue = MON + timedelta(1)
    async with pool.connection() as conn:
        op = await _operator(conn)
        assert await pay_passed_days(conn, SIX + timedelta(days=1), stripe=pay) == 0
        for day in (MON, tue):
            await decide_review(conn, line, day, refund_pct=28, by=op, stripe=pay)
        await conn.commit()
        create = _refuse(fake, MON)
        assert await refund_owed(conn, pay, line) == 1
        cur = await conn.execute(
            "select day, status, refund is not null from io_days order by day"
        )
        assert await cur.fetchall() == [(MON, "part", False), (tue, "part", True)]
        await conn.commit()
        fake.v1.refunds.create = create
        assert await refund_owed(conn, pay) == 1  # the sweep's call
        assert await refund_owed(conn, pay) == 0
    assert [p["idempotency_key"] for n, p in fake.calls if n == "refunds.create"] == [
        f"promoreel-day-{line}-{tue}-refund", f"promoreel-day-{line}-{MON}-refund",
    ]  # fmt: skip


async def test_a_withdraw_stripe_fails_on_day_two_still_decides_every_day(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    d1, d2, d3 = (MON + timedelta(n) for n in (3, 4, 5))
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", d1, 3)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=pay)
        await withdraw(conn, m.advertiser.id, io.id, AT, stripe=pay)
        await conn.commit()
        create = _refuse(fake, d2)
        assert await refund_owed(conn, pay, io.id) == 2
        cur = await conn.execute(
            "select day, status, refund is not null from io_days order by day"
        )
        assert await cur.fetchall() == [
            (d1, "released", True), (d2, "released", False), (d3, "released", True),
        ]  # fmt: skip
        await conn.commit()
        fake.v1.refunds.create = create
        assert await refund_owed(conn, pay, io.id) == 1
        assert await refund_owed(conn, pay, io.id) == 0
    days = [p["metadata"]["promoreel_day"] for n, p in fake.calls if n == "refunds.create"]
    assert sorted(days) == [d.isoformat() for d in (d1, d2, d3)]


async def test_a_fee_refund_that_keeps_failing_never_refunds_the_charge_again(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    wed = MON + timedelta(2)
    charges: list[dict[str, Any]] = []
    fees: list[dict[str, Any]] = []
    create, fee_create = fake.v1.refunds.create, fake.v1.application_fees.refunds.create

    def charge(params: dict[str, Any], options: dict[str, Any]) -> Any:
        charges.append(params)
        return create(params, options)

    def refuse(fee_id: str, params: dict[str, Any], options: dict[str, Any]) -> Any:
        fees.append(params)  # e.g. the operator refunded the fee on the Dashboard
        raise APIConnectionError("down")

    fake.v1.refunds.create, fake.v1.application_fees.refunds.create = charge, refuse
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m, stripe=pay)
        await cancel_from(conn, line, first=wed, pct=30, reason="x", by=op, at=TOKYO, stripe=pay)
        await conn.commit()
        for _ in range(3):
            assert await refund_owed(conn, pay, line) == 0
        cur = await conn.execute(
            "select refund like 're_%%', fee_refund from io_days where day = %s", (wed,)
        )
        assert await cur.fetchone() == (True, None)
        await conn.commit()
        fake.v1.application_fees.refunds.create = fee_create
        assert await refund_owed(conn, pay, line) == 1
        assert await refund_owed(conn, pay, line) == 0
        cur = await conn.execute(
            "select fee_refund like 'fr_%%' from io_days where day = %s", (wed,)
        )
        assert await cur.fetchone() == (True,)
    assert (len(charges), len(fees)) == (1, 3)  # the charge once; only the fee was retried
    assert fake.names().count("application_fees.refunds.create") == 1


async def test_the_cancel_records_who(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await _operator(conn)
        line = await _line(conn, m)
        await cancel_from(conn, line, first=MON, pct=0, reason="x", by=op, at=TOKYO, stripe=PAY)
        cur = await conn.execute("select cancelled_by from io_lines where id = %s", (line,))
        assert await cur.fetchone() == (op.id,)
        c = await cancelled(conn, line)
        assert c and c.by == "op@example.com"
