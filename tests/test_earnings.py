from datetime import date, timedelta
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, earnings
from promoreel.settlement import cancel_from, decide_review, pay_passed_days, shares
from fake_stripe import PAY
from test_ios import MON, Market, market
from test_settlement import TOKYO, _line  # pyright: ignore[reportPrivateUsage]

TUE, WED = MON + timedelta(1), MON + timedelta(2)


async def to_review(conn: AsyncConnection, line: UUID, day: date) -> None:
    """What the sweep does to a venue-screen day short of 95% at 06:00 the next day."""
    await conn.execute(
        "update io_days set review_at = now() where line_id = %s and day = %s", (line, day)
    )


async def _money(conn: AsyncConnection, m: Market) -> tuple[int, ...]:
    s = await earnings.stages(conn, m.owner.id)
    return (s.upcoming, s.review, s.settled, s.paid_out)


async def paid_out(conn: AsyncConnection, m: Market, po: str, amount: int, arrival: date) -> None:
    """A payout the sweep made (`settlement.pay_out`)."""
    await conn.execute(
        "insert into stripe_payouts (id, owner_org_id, amount, arrival)"
        " values (%s, %s, %s, %s)",
        (po, m.owner.id, amount, arrival),
    )


async def _share(conn: AsyncConnection, m: Market) -> int:
    """The owner's share of its accepted days: waiting days' amount less fee, review days'
    share after the prefilled refund (none while unmeasured), decided days' owner part."""
    cur = await conn.execute(
        "select d.amount, d.fee, d.status, d.release_pct, d.review_at is not null, v.refund_pct"
        " from io_days d join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id"
        " left join delivery_days v on v.line_id = d.line_id and v.day = d.day"
        " where i.owner_org_id = %s",
        (m.owner.id,),
    )
    total = 0
    for a, f, st, pct, review, refund in await cur.fetchall():
        if st != "waiting":
            total += shares(a, f, pct)[1]
        elif review:
            total += shares(a, f, refund)[1] if refund is not None else 0
        else:
            total += a - f
    return total


async def _adds_up(conn: AsyncConnection, m: Market) -> None:
    s = await earnings.stages(conn, m.owner.id)
    assert s.upcoming + s.review + s.settled == await _share(conn, m)
    rows = await earnings.by_io(conn, m.owner.id)
    assert sum(r.upcoming + r.review + r.settled for r in rows) == await _share(conn, m)
    assert sum(r.upcoming for r in rows) == s.upcoming and sum(r.review for r in rows) == s.review


async def test_stages_follow_the_money(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await _line(conn, m)  # 3 days at ¥1,000, 20 %
        assert await _money(conn, m) == (2400, 0, 0, 0)
        assert await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY) == 1
        assert await _money(conn, m) == (1600, 0, 800, 0)
        await to_review(conn, line, TUE)  # unmeasured: 確認中, no amount
        assert await _money(conn, m) == (800, 0, 800, 0)
        assert (await earnings.stages(conn, m.owner.id)).last_paid is None
        await paid_out(conn, m, "po_1", 700, date(2026, 12, 9))  # less Stripe's card fees
        await paid_out(conn, m, "po_2", 50, date(2026, 12, 10))
        assert await _money(conn, m) == (800, 0, 800, 750)
        assert (await earnings.stages(conn, m.owner.id)).last_paid == date(2026, 12, 10)
        (io,) = await earnings.by_io(conn, m.owner.id)
        assert (io.upcoming, io.review, io.settled, io.review_unknown) == (800, 0, 800, True)
        assert (io.n_upcoming, io.n_review, io.n_settled, io.n_part) == (1, 1, 1, 0)
        assert (io.number, io.advertiser, io.slots, io.first, io.last) == (
            "2026-0001", "Foods", ["Home"], MON, WED,
        )  # fmt: skip
        assert [(d.day, d.stage, d.receives) for d in io.days] == [
            (MON, "settled", 800), (TUE, "review", None), (WED, "upcoming", 800),
        ]  # fmt: skip
        await _adds_up(conn, m)


async def test_stages_add_up_with_refunds(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        line = await _line(conn, m)
        await _adds_up(conn, m)
        await pay_passed_days(
            conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY
        )  # Mon: ¥800
        await to_review(conn, line, TUE)
        await decide_review(conn, line, TUE, refund_pct=30, by=op, stripe=PAY)  # ¥560 of ¥1,000
        assert await _money(conn, m) == (800, 0, 1360, 0)
        await _adds_up(conn, m)
        await cancel_from(
            conn,
            line,
            first=WED,
            pct=100,
            reason="x",
            by=op,
            at=TOKYO + timedelta(hours=30),
            stripe=PAY,
        )
        assert await _money(conn, m) == (0, 0, 1360, 0)
        await _adds_up(conn, m)
        (io,) = await earnings.by_io(conn, m.owner.id)
        assert (io.settled, io.n_settled, io.n_part) == (1360, 3, 1)
        assert [(d.stage, d.receives, d.release_pct) for d in io.days] == [
            ("settled", 800, None), ("settled", 560, 30), ("settled", 0, 100),
        ]  # fmt: skip


async def test_a_review_day_counts_its_share_after_the_prefilled_refund(
    pool: AsyncConnectionPool,
) -> None:
    """¥100 at 20 % delivered 72 %: 28 % is prefilled back to the advertiser, so ¥58, as the IO
    page says."""
    from test_settlement import _in_review  # noqa: PLC0415  # pyright: ignore

    m, _ = await _in_review(pool, pct=72)
    async with pool.connection() as conn:
        s = await earnings.stages(conn, m.owner.id)
        (io,) = await earnings.by_io(conn, m.owner.id)
    assert (s.review, s.review_unknown) == (58, False)
    assert (io.review, io.review_unknown) == (58, False)
    assert [(d.stage, d.receives) for d in io.days] == [("review", 58)]


async def test_a_review_day_with_nothing_left_has_no_amount(pool: AsyncConnectionPool) -> None:
    """Delivered 0 %: all of it is prefilled back, so 確認中 with no amount, outside the total."""
    from test_settlement import _in_review  # noqa: PLC0415  # pyright: ignore

    m, _ = await _in_review(pool, pct=0)
    async with pool.connection() as conn:
        s = await earnings.stages(conn, m.owner.id)
        (io,) = await earnings.by_io(conn, m.owner.id)
    assert (s.review, s.review_unknown) == (0, True)
    assert (io.review, io.review_unknown) == (0, True)
    assert [(d.stage, d.receives) for d in io.days] == [("review", None)]
