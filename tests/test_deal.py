from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import dayparts, ios, reports, settlement
from promoreel.deal import (
    Delivery,
    State,
    Step,
    advertiser_money,
    chain,
    cut_days,
    deal,
    delivery_figure,
    io_state,
    line_state,
    money_days,
    owner_money,
)
from promoreel.ios import accept, get_io, withdraw
from test_ios import AT, MON, Market, _sent, market  # pyright: ignore
from fake_stripe import PAY

D = date(2026, 11, 24)


def _line(first: date = D, last: date = D + timedelta(days=2)) -> ios.Line:
    return ios.Line(
        id=uuid4(), io_id=uuid4(), slot_id=uuid4(), slot_name="s", timezone="Asia/Tokyo",
        version_id=uuid4(), creative="", kind="day", count=1, first_day=first, last_day=last,
        amount=0, offer_title=None, offer_code=None, coupon_days=0, survey=False,
        booking_id=None, ad_name="a", version_at=datetime.now(UTC), daypart_id=uuid4(),
        daypart_name="d", screens=None,
    )  # fmt: skip


def _io(status: str) -> ios.Io:
    return ios.Io(
        id=uuid4(), advertiser_id=uuid4(), owner_org_id=uuid4(), status=status, number=None,
        name="", reference="", note="", decline_reason="", sent_at=None, starts_at=None,
        expires_at=None, decided_at=None, created_at=datetime.now(UTC), fee_pct=0, held=0,
        payment_intent=None, stripe_account=None, offer_fields=[],
    )  # fmt: skip


def _days(ln: ios.Line, status: settlement.Status) -> list[settlement.Day]:
    return [
        settlement.Day(ln.id, ln.first_day + timedelta(days=i), 100, 0, status, 0)
        for i in range(3)
    ]


def test_line_states_follow_the_days() -> None:
    ln = _line()
    waiting, paid = _days(ln, "waiting"), _days(ln, "paid")
    assert line_state(ln, waiting, set(), D - timedelta(days=1), None) == "scheduled"
    assert line_state(ln, waiting, set(), D + timedelta(days=2), None) == "on_air"
    after = D + timedelta(days=3)
    assert line_state(ln, waiting, set(), after, None) == "settling"
    assert line_state(ln, waiting, {D}, after, None) == "review"
    assert line_state(ln, paid, set(), after, None) == "settled"


def test_io_state_takes_the_earliest_unfinished_line() -> None:
    assert io_state(_io("accepted"), ["settled", "on_air"]) == "on_air"
    assert io_state(_io("accepted"), ["settling", "review"]) == "review"
    assert io_state(_io("accepted"), ["settled", "settled"]) == "settled"
    assert io_state(_io("withdrawn"), []) == "withdrawn"
    assert io_state(_io("pending"), []) == "pending"


def test_a_cancelled_line_ends_the_day_before() -> None:
    ln = _line()
    waiting = _days(ln, "waiting")
    cut = D + timedelta(days=1)
    assert line_state(ln, waiting, set(), D, cut) == "on_air"
    assert line_state(ln, waiting, set(), cut, cut) == "settling"
    # cancelled whole: never scheduled or on air
    assert line_state(ln, waiting, set(), D - timedelta(days=5), D) == "settling"


def test_an_own_line_is_settled_once_aired() -> None:
    ln = _line()
    assert line_state(ln, [], set(), D + timedelta(days=2), None) == "on_air"
    assert line_state(ln, [], set(), D + timedelta(days=3), None) == "settled"


def test_chain_marks() -> None:
    assert chain("review", False) == [
        Step("accepted", "done"),
        Step("on_air", "done"),
        Step("settled", "current"),
    ]
    assert chain("on_air", True) == [Step("accepted", "done"), Step("on_air", "current")]
    assert chain("scheduled", False)[1:] == [Step("on_air", "next"), Step("settled", "next")]
    assert chain("settled", True) == [Step("accepted", "done"), Step("on_air", "done")]
    assert chain("expired", False) == []
    states: list[State] = ["pending", "withdrawn", "declined"]
    assert all(chain(s, False) == [] for s in states)


def test_a_line_cancelled_whole_with_every_day_released_is_settled() -> None:
    ln = _line()
    released = _days(ln, "released")
    assert line_state(ln, released, set(), D + timedelta(days=5), D) == "settled"


def test_a_decided_day_in_review_does_not_hold_the_line_in_review() -> None:
    ln = _line()
    days = _days(ln, "waiting")
    days[0] = settlement.Day(ln.id, D, 100, 0, "paid", 0)
    assert line_state(ln, days, {D}, D + timedelta(days=3), None) == "settling"


async def _mixed(conn: AsyncConnection, m: Market) -> tuple[ios.Io, UUID]:
    """An accepted 5-day line: paid, part (40), released, under review (refund 98), waiting."""
    io = await _sent(conn, m, [("day", MON, 5)])
    await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=PAY)
    cur = await conn.execute("select id from io_lines where io_id = %s", (io.id,))
    row = await cur.fetchone()
    assert row
    line = row[0]
    await conn.execute("update io_days set fee = amount / 5 where line_id = %s", (line,))
    for i, (status, pct) in enumerate(
        [("paid", 0), ("part", 40), ("released", 100), ("waiting", 0), ("waiting", 0)]
    ):
        await conn.execute(
            "update io_days set status = %s, release_pct = %s where line_id = %s and day = %s",
            (status, pct, line, MON + timedelta(days=i)),
        )
    await conn.execute(
        "update io_days set review_at = %s where line_id = %s and day = %s",
        (AT, line, MON + timedelta(days=3)),
    )
    got = await get_io(conn, m.advertiser.id, io.id)
    assert got
    return got, line


async def test_money_adds_up(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io, line = await _mixed(conn, m)
        await conn.execute(
            "insert into delivery_days (line_id, day, bought_s, on_air_s, loops, plays,"
            " file_missed, delivered_pct, refund_pct, screens_delivered)"
            " values (%s, %s, 0, 0, 0, 0, 0, 2, 98, 1)",
            (line, MON + timedelta(days=3)),
        )
        days = await money_days(conn, io.id)
    assert [d.review for d in days] == [False, False, False, True, False]
    b, r = advertiser_money(io, days), owner_money(days)
    assert b.held == io.held == sum(d.amount for d in days) > 0
    assert not b.refund_unknown and not r.review_unknown
    # every day splits as (released, owner, fee); a waiting day not under review is all
    # owner + fee, a review day splits at its refund_pct
    pcts = [d.release_pct if d.status != "waiting" else 0 for d in days]
    pcts[3] = 98
    split = [settlement.shares(d.amount, d.fee, p) for d, p in zip(days, pcts, strict=True)]
    assert b.refunded == sum(s[0] for s in split[:3])
    assert b.refund_due == split[3][0] > 0
    assert b.waiting == days[4].amount
    assert r.received == sum(s[1] for s in split[:3])
    assert r.due == days[4].amount - days[4].fee
    assert r.due_review == split[3][1] > 0
    assert b.held == b.refunded + b.refund_due + sum(s[1] + s[2] for s in split)
    assert r.received + r.due + r.due_review == sum(s[1] for s in split)
    # five days of 1000 with fee 200: paid (0, 800, 200), part 40 (400, 480, 120), released
    # (1000, 0, 0), review at 98 (980, 16, 4), waiting (all 800 to the owner, 200 fee)
    assert days[0].amount == 1000
    got = (b.refunded, b.refund_due, b.waiting, r.received, r.due, r.due_review)
    assert got == (1400, 980, 1000, 1280, 800, 16)


async def test_advertiser_money_splits_held_into_spent_refunds_and_waiting(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io, line = await _mixed(conn, m)
        await conn.execute(
            "insert into delivery_days (line_id, day, bought_s, on_air_s, loops, plays,"
            " file_missed, delivered_pct, refund_pct, screens_delivered)"
            " values (%s, %s, 0, 0, 0, 0, 0, 2, 98, 1)",
            (line, MON + timedelta(days=3)),
        )
        b = advertiser_money(io, await money_days(conn, io.id))
    # settled days: (spent 1000, back 0), (600, 400), (0, 1000); review 1000 refunding 980
    got = (b.held, b.spent, b.refunded, b.refund_due, b.waiting, b.review, b.spent_days)
    assert got == (5000, 1600, 1400, 980, 1000, 1000, 2)
    assert b.held == b.waiting + b.review + b.spent + b.refunded


async def test_a_pending_io_is_all_waiting(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])
        b = advertiser_money(io, await money_days(conn, io.id))
    assert b.waiting == b.held == io.held > 0
    assert (b.spent, b.refunded, b.review) == (0, 0, 0)


async def test_a_review_day_without_a_measure_has_no_amount(pool: AsyncConnectionPool) -> None:
    # identity: an unmeasured review day is left out of money_days' refund/owner figures
    # (0 each) and flagged; its amount shows only in `review`, so the identity is not asserted here
    m = await market(pool)
    async with pool.connection() as conn:
        io, _ = await _mixed(conn, m)
        days = await money_days(conn, io.id)
    assert days[3].refund_pct is None
    b, r = advertiser_money(io, days), owner_money(days)
    assert b.refund_unknown and r.review_unknown
    assert b.refund_due == 0 and r.due_review == 0


async def test_withdrawn_money_is_all_returned(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])
        assert io.held > 0
        await withdraw(conn, m.advertiser.id, io.id, stripe=PAY)
        got = await get_io(conn, m.advertiser.id, io.id)
        assert got and got.status == "withdrawn"
        b = advertiser_money(got, await money_days(conn, io.id))
    assert b.held == b.refunded == got.held
    assert (b.refund_due, b.waiting, b.refund_unknown) == (0, 0, False)


def _dd(pct: int, bought: int = 3600, review: bool = False) -> reports.DayDelivery:
    return reports.DayDelivery(D, bought, 0, 0, 0, pct, 0, 1, review, 0)


def _rep(delivery: list[reports.DayDelivery]) -> reports.LineReport:
    return reports.LineReport(_line(), "s", 1, None, "", None, None, delivery, None)


def test_delivery_figure_single_day_shows_pct() -> None:
    assert delivery_figure([_rep([_dd(97)])]) == Delivery(1, 1, 0, 97)
    assert delivery_figure([_rep([_dd(60, review=True)])]) == Delivery(0, 1, 1, 60)


def test_delivery_figure_counts_days_at_match() -> None:
    rep = _rep([_dd(p) for p in (100, 99, 98, 97, 96, 95, 94)])
    assert delivery_figure([rep]) == Delivery(6, 7, 0, None)


def test_delivery_figure_skips_days_with_nothing_bought() -> None:
    assert delivery_figure([_rep([_dd(0, bought=0), _dd(96)])]) == Delivery(1, 1, 0, 96)


def test_web_lines_are_not_in_the_delivery_figure() -> None:
    assert delivery_figure([_rep([])]) == Delivery(0, 0, 0, None)


def _days_of(ln: ios.Line, hours: range) -> dayparts.Days:
    return {
        ln.first_day + timedelta(days=i): {h: ln.daypart_id for h in hours}
        for i in range((ln.last_day - ln.first_day).days + 1)
    }


def test_cut_days_use_the_slots_local_day() -> None:
    ln = _line(date(2026, 11, 25), date(2026, 11, 26))
    at = datetime(2026, 11, 24, 23, tzinfo=UTC)  # 11/25 08:00 in Tokyo
    assert cut_days(ln, _days_of(ln, range(24)), at) == {date(2026, 11, 25): 16}


def test_cut_days_before_acceptance_measure_nothing() -> None:
    ln = _line(D, D + timedelta(days=4))
    at = datetime(2026, 11, 26, 21, tzinfo=ZoneInfo("Asia/Tokyo"))  # day 3, 21:00
    got = cut_days(ln, _days_of(ln, range(24)), at)
    assert got == {D: 0, D + timedelta(days=1): 0, D + timedelta(days=2): 3}


async def test_deal_hides_the_other_sides_money(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io, _ = await _mixed(conn, m)
        now = AT + timedelta(days=30)
        b = await deal(conn, io, "advertiser", now)
        r = await deal(conn, io, "owner", now)
        own = await deal(conn, replace(io, owner_org_id=io.advertiser_id), "advertiser", now)
    assert (
        b.owner_money is None
        and b.advertiser_money
        and b.advertiser.strip()
        and b.state == "review"
    )
    assert r.advertiser_money is None and r.owner_money and r.owner == b.owner
    assert own.own and own.advertiser_money is None and own.owner_money is None
    assert len(b.views) == len(b.states) == len(b.lines) == 1


async def test_pending_and_declined_ios_have_no_cuts(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])
        got = await deal(conn, io, "advertiser", AT)
        assert (got.state, got.cuts) == ("pending", {})
        await conn.execute(
            "update ios set status = 'declined', decided_at = %s where id = %s",
            (AT + timedelta(days=30), io.id),
        )
        closed = await get_io(conn, m.advertiser.id, io.id)
        assert closed and closed.decided_at
        late = await deal(conn, closed, "advertiser", AT + timedelta(days=31))
    assert (late.state, late.cuts) == ("declined", {})
