import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, bookings, creatives, dayparts, integrations, playlist, slots, sweep
from promoreel.integrations import IntegrationError
from promoreel.playlist import PlaylistError
from promoreel.ios import _close  # pyright: ignore[reportPrivateUsage]
from promoreel.accounts import Org
from promoreel.ads import AdError, create_ad, org_ads, remove_ad
from promoreel.bookings import Offer
from promoreel.ios import (
    DECLINED,
    NO_CARD,
    NO_PAYMENTS,
    NOT_READY,
    IoError,
    Kind,
    Line,
    Offerable,
    Var,
    accept,
    add_line,
    can_withdraw,
    default_name,
    decline,
    OWNER_STOPPED,
    close_stopped,
    expire_overdue,
    find_slots,
    get_io,
    io_lines,
    io_vars,
    last_day,
    covers,
    first_start,
    periods,
    starts,
    org_ios,
    extras,
    send,
    set_ad,
    set_ads,
    set_extras,
    snap,
    quote,
    remove_line,
    withdraw,
)
from promoreel.dayparts import Daypart
from promoreel.market import MoneyError, set_settings, settings
from promoreel.payments import PaymentsOff, Stripe
from promoreel.screens import remove
from helpers import paired
from promoreel.slots import Slot, SlotError, Terms
from conftest import UI
from fake_stripe import PAY, FakeStripe, paying
from helpers import as_screen, days_of, pair_screen, paint, plays_on
from stripe import APIConnectionError, InvalidRequestError
from test_dayparts import D, R, W  # pyright: ignore

AT = datetime(2026, 12, 1, 3, tzinfo=UTC)  # Tue 1 Dec, 12:00 in Tokyo
MON = date(2026, 12, 7)
TUE = date(2026, 12, 8)


@dataclass
class Market:
    advertiser: Org
    owner: Org
    kiosk: Org
    slot: Slot
    kiosk_slot: Slot
    version: UUID


async def _org(conn: AsyncConnection, email: str, name: str, side: str, op: accounts.User) -> Org:
    u = await accounts.sign_up(
        conn,
        email=email,
        display_name="X",
        org_name=name,
        side=side,  # pyright: ignore
    )
    m = await accounts.membership(conn, u.id)
    assert m
    return await accounts.approve_org(conn, m[0].id, by=op)


async def make_slot(
    conn: AsyncConnection, org: Org, name: str, tz: str = "Asia/Tokyo", approve: bool = True,
    sited: bool = True,
) -> Slot:  # fmt: skip
    """`sited`: it plays on its own verified site, so it is bookable once approved."""
    s = await slots.create_org_slot(conn, org, Terms(name, tz, 1, 1000, 6000, None))
    if sited:
        await site_on(conn, s, f"{uuid4().hex[:8]}.example")
    return await slots.approve_slot(conn, s.id) if approve else s


async def site_on(
    conn: AsyncConnection, slot: Slot, host: str = "example.com", verified: bool = True
) -> None:
    """The slot plays on a site of its org's, verified or not (plays_on, on this connection)."""
    cur = await conn.execute(
        "insert into sites (org_id, host, token, added_at, verified_at)"
        " values (%s, %s, 't', now(), case when %s then now() end) returning id",
        (slot.org_id, host, verified),
    )
    row = await cur.fetchone()
    assert row
    await conn.execute("insert into slot_sites values (%s, %s, now())", (slot.id, row[0]))


async def by_the_month(conn: AsyncConnection, *slot_ids: UUID, price: int = 5000) -> None:
    """Puts each slot's kinds on sale by the month."""
    await conn.execute(
        "update dayparts set price_month = %s where slot_id = any(%s)", (price, list(slot_ids))
    )


async def bakery(conn: AsyncConnection) -> Org:
    """b2@example.com: an advertiser with a card and no ads."""
    op = await accounts.get_user_by_email(conn, "op@example.com")
    assert op
    org = await _org(conn, "b2@example.com", "Bakery", "advertiser", op)
    await paying(conn, org)
    return org


async def market(pool: AsyncConnectionPool, sited: bool = True) -> Market:
    """`sited`: both page slots play on a verified example.com (so they are bookable)."""
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        advertiser = await _org(conn, "b@example.com", "Foods", "advertiser", op)
        owner = await _org(conn, "r@example.com", "Mart", "owner", op)
        kiosk = await _org(conn, "k@example.com", "Kiosk", "owner", op)
        await paying(conn, advertiser, owner, kiosk)
        await integrations.turn_on_integration(conn, owner, "https://mart.example/scan")
        slot = await make_slot(conn, owner, "Home", sited=False)
        kiosk_slot = await make_slot(conn, kiosk, "Door", sited=False)
        creative = {"layers": [{"content": {"kind": "text", "text": "Now {price}"}}]}
        c = await creatives.store(
            conn, "https://v.example/a.mp4", None, '{"vars":{"price":"¥250"}}', creative
        )
        ad = await create_ad(conn, advertiser.id)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative) values (%s, %s) returning id",
            (ad.id, c.sha256),
        )
        row = await cur.fetchone()
        assert row
        m = Market(advertiser, owner, kiosk, slot, kiosk_slot, row[0])
    if sited:
        await plays_on(pool, slot.id)
        await plays_on(pool, kiosk_slot.id)
    return m


def test_snap() -> None:
    assert snap("day", date(2026, 12, 3)) == date(2026, 12, 3)
    assert snap("week", date(2026, 12, 3)) == MON and snap("week", MON) == MON
    assert snap("month", date(2026, 12, 1)) == date(2026, 12, 1)
    assert snap("month", date(2026, 12, 15)) == date(2027, 1, 1)


def test_last_day() -> None:
    assert last_day("week", MON, 2) == date(2026, 12, 20)
    assert last_day("month", date(2027, 1, 1), 1) == date(2027, 1, 31)
    with pytest.raises(IoError, match="A week starts on a Monday."):
        last_day("week", MON + timedelta(1), 1)
    with pytest.raises(IoError, match="A month starts on the 1st."):
        last_day("month", MON, 1)
    with pytest.raises(IoError):
        last_day("week", MON, 53)


def test_quote() -> None:
    dp = Daypart(R, UUID(int=1), "Rush", "#6fa8dc", 1, 1000, 6000, None, False)
    thu, mon = date(2026, 12, 3), date(2026, 11, 30)
    q = quote(dp, days_of(W, thu, thu + timedelta(3)), "day", thu, 4)
    assert (q.amount, q.days) == (2000, [date(2026, 12, 3), date(2026, 12, 4)])
    q = quote(dp, days_of(W, mon, mon + timedelta(6)), "week", mon, 1)
    assert (q.amount, len(q.days)) == (6000, 5)
    with pytest.raises(IoError, match="Rush doesn't run on those days."):
        quote(dp, days_of(W, date(2026, 12, 5), date(2026, 12, 5)), "day", date(2026, 12, 5), 1)
    with pytest.raises(IoError, match="isn't offered by the month"):
        quote(dp, days_of(W, date(2026, 12, 1), date(2026, 12, 31)), "month", date(2026, 12, 1), 1)


async def kinds(
    conn: AsyncConnection, m: Market, positions: int = 2
) -> tuple[Daypart, Daypart, Daypart]:
    """On m.slot, in place of its All day: Rush (Mon–Fri 6–9, 17–19), Noon (Mon–Fri 9–17, one
    position) and a closed Night (20–24 daily); each ¥1,000 a day, ¥6,000 a week."""

    async def make(name: str, n: int) -> Daypart:
        terms = dayparts.Terms(name, "#e06666", n, 1000, 6000, None)
        return await dayparts.create(conn, m.owner.id, m.slot.id, terms)

    rush, noon, night = (
        await make("Rush", positions),
        await make("Noon", 1),
        await make("Night", 1),
    )
    night = await dayparts.set_closed(conn, m.owner.id, night.id, True)
    w = {c: {R: rush.id, D: noon.id}[dp] for c, dp in W.items()}
    w |= {(wd, h): night.id for wd in range(7) for h in range(20, 24)}
    await dayparts.save_week(conn, m.owner.id, m.slot.id, w)
    return rush, noon, night


async def test_find_slots_lists_each_kind(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    at, thu = datetime(2026, 11, 27, tzinfo=UTC), date(2026, 12, 3)

    async def rows() -> dict[str, Offerable]:
        found = await find_slots(conn, m.advertiser.id, date(2026, 11, 30), "week", 1, at)
        return {o.daypart.name: o for o in found if o.slot.id == m.slot.id}

    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        sha = await _sha(conn, m)
        await bookings.book(conn, m.slot.id, sha, thu, thu, daypart_id=rush.id)
        found = await rows()
        assert sorted(found) == ["Night", "Noon", "Rush"]  # All day paints nothing now
        assert (found["Rush"].left, found["Rush"].full) == (1, [])
        assert found["Rush"].quote.first == date(2026, 11, 30)
        assert found["Rush"].dates == [date(2026, 11, 30) + timedelta(i) for i in range(7)]
        assert found["Rush"].run_weekdays == [0, 1, 2, 3, 4]  # Mon–Fri
        assert found["Rush"].day_hours == [5] * 5
        assert found["Night"].daypart.closed
        await bookings.book(conn, m.slot.id, sha, thu, thu, daypart_id=rush.id)
        assert (await rows())["Rush"].full == [thu]


async def test_a_venue_screen_slot_needs_a_screen_to_be_found(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    at = datetime(2026, 11, 27, tzinfo=UTC)
    async with pool.connection() as conn:
        await as_screen(conn, m.kiosk_slot.id)

        async def door() -> bool:
            found = await find_slots(conn, m.advertiser.id, MON, "day", 1, at)
            return any(o.slot.id == m.kiosk_slot.id for o in found)

        assert not await door()
        await pair_screen(conn, m.kiosk_slot.id)
        assert await door()
        await conn.execute("update slots set status = 'rejected' where id = %s", (m.slot.id,))
        await conn.execute("delete from screens where slot_id = %s", (m.kiosk_slot.id,))
        assert not await door()  # the only slot left has no screen


async def test_room_is_counted_on_running_days(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m, positions=1)
        a = await _sent(conn, m, [("day", date(2026, 12, 4), 2)], daypart=rush.id)  # Fri–Sat
        b = await _sent(conn, m, [("day", date(2026, 12, 5), 3)], daypart=rush.id)  # Sat–Mon
        for io in (a, b):
            await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        cur = await conn.execute(
            "select l.io_id, d.day from io_days d join io_lines l on l.id = d.line_id"
            " order by d.day"
        )
        assert await cur.fetchall() == [(a.id, date(2026, 12, 4)), (b.id, date(2026, 12, 7))]


async def test_money_adds_up(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        io = await _sent(conn, m, [("week", MON, 1)], daypart=rush.id)
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        cur = await conn.execute("select day, amount from io_days order by day")
        days = await cur.fetchall()
        assert [d for d, _ in days] == [MON + timedelta(i) for i in range(5)]
        assert sum(a for _, a in days) == 6000


async def test_add_line_refuses_a_full_kind(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        _, noon, _ = await kinds(conn, m)  # one position
        fri = date(2026, 12, 4)
        await bookings.book(conn, m.slot.id, await _sha(conn, m), fri, fri, daypart_id=noon.id)
        with pytest.raises(IoError, match="Noon is full on 2026-12-04."):
            await add_line(
                conn, m.advertiser.id, m.slot.id, m.version, "day", date(2026, 12, 3), 4, None,
                False, AT, daypart_id=noon.id,
            )  # fmt: skip


async def test_send_refuses_a_closed_kind(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)
        line = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT,
            daypart_id=rush.id,
        )  # fmt: skip
        await dayparts.set_closed(conn, m.owner.id, rush.id, True)
        with pytest.raises(IoError, match="Rush isn't on sale."):
            await send(
                conn, m.advertiser.id, line.io_id, "x", "", "", {"price": "¥1"}, AT, stripe=PAY
            )


async def _sha(conn: AsyncConnection, m: Market) -> str:
    cur = await conn.execute("select creative from ad_versions where id = %s", (m.version,))
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_add_line_makes_one_draft_per_owner(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        a = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, AT
        )
        b = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "week", MON, 1, None, False, AT
        )
        c = await add_line(
            conn, m.advertiser.id, m.kiosk_slot.id, m.version, "day", MON, 1, None, False, AT
        )
        assert a.io_id == b.io_id != c.io_id
        assert (a.amount, a.last_day, a.slot_name) == (3000, date(2026, 12, 9), "Home")
        assert [x.id for x in await io_lines(conn, a.io_id)] == [a.id, b.id]
        io = await get_io(conn, m.advertiser.id, a.io_id)
        assert io and io.status == "draft"
        assert await get_io(conn, m.owner.id, a.io_id) is None
        assert len(await org_ios(conn, m.advertiser.id)) == 2
        assert await org_ios(conn, m.owner.id) == []
        assert not await remove_line(conn, m.owner.id, a.id)
        assert await remove_line(conn, m.advertiser.id, a.id)
        assert [x.id for x in await io_lines(conn, a.io_id)] == [b.id]


async def test_old_lines_show_their_kind(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        a = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, AT
        )
        assert a.daypart_name == "All day"


async def test_add_line_refusals(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        other = await _org(
            conn,
            "o@example.com",
            "Other",
            "advertiser",
            await accounts.make_operator(conn, "op2@example.com"),
        )
        with pytest.raises(IoError):
            await add_line(conn, other.id, m.slot.id, m.version, "day", MON, 1, None, False, AT)
        pending = await make_slot(conn, m.owner, "New", approve=False)
        with pytest.raises(IoError):
            await add_line(
                conn, m.advertiser.id, pending.id, m.version, "day", MON, 1, None, False, AT
            )
        with pytest.raises(bookings.BookingError, match="member integration"):
            await add_line(
                conn,
                m.advertiser.id,
                m.kiosk_slot.id,
                m.version,
                "day",
                MON,
                1,
                Offer("10% off"),
                False,
                AT,
            )
        with pytest.raises(IoError, match="after today"):
            await add_line(
                conn,
                m.advertiser.id,
                m.slot.id,
                m.version,
                "day",
                date(2026, 12, 1),
                1,
                None,
                False,
                AT,
            )


async def test_first_day_must_be_after_today_in_the_slot_timezone(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    now = datetime(2026, 12, 7, 9, tzinfo=UTC)
    async with pool.connection() as conn:
        hon = await make_slot(conn, m.owner, "Hawaii", "Pacific/Honolulu")
        await site_on(conn, hon, "h.example")
        line = await add_line(
            conn, m.advertiser.id, hon.id, m.version, "day", MON, 1, None, False, now
        )
        assert line.timezone == "Pacific/Honolulu"
        with pytest.raises(IoError, match="after today"):
            await add_line(
                conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, now
            )


async def test_draft_vars_are_the_names_used_with_defaults(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT
        )
        io = await get_io(conn, m.advertiser.id, line.io_id)
        assert io
        assert await io_vars(conn, io) == [Var("price", "¥250", None)]
        await remove_line(conn, m.advertiser.id, line.id)
        assert await io_vars(conn, io) == []


async def _sent(
    conn: AsyncConnection,
    m: Market,
    lines: list[tuple[str, date, int]],
    slot: Slot | None = None,
    version: UUID | None = None,
    values: dict[str, str] | None = None,
    daypart: UUID | None = None,
    stripe: Stripe | None = PAY,
):  # noqa: ANN202
    slot = slot or m.slot
    line = None
    for kind, first, count in lines:
        line = await add_line(
            conn,
            m.advertiser.id,
            slot.id,
            version or m.version,
            kind,  # pyright: ignore
            first,
            count,
            None,
            False,
            AT,
            daypart_id=daypart,
        )
    assert line
    return await send(
        conn,
        m.advertiser.id,
        line.io_id,
        "Winter",
        "PO-1",
        "",
        {"price": "¥198"} if values is None else values,
        AT,
        stripe=stripe,
    )


async def test_send_numbers_the_io_and_fixes_its_deadline(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        a = await _sent(conn, m, [("day", MON, 1)])
        b = await _sent(conn, m, [("day", MON, 1)], m.kiosk_slot)
        assert (a.number, a.status, a.expires_at) == (
            "2026-0001",
            "pending",
            AT + timedelta(hours=72),
        )
        assert b.number == "2026-0002"
        assert await io_vars(conn, a) == [Var("price", "¥198", None)]


async def test_send_twice_is_one_io(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        a = await _sent(conn, m, [("day", MON, 1)])
        again = await send(
            conn, m.advertiser.id, a.id, "Winter", "PO-1", "", {"price": "¥198"}, AT, stripe=PAY
        )
        assert (again.id, again.number) == (a.id, a.number)
        cur = await conn.execute("select last from io_numbers")
        assert await cur.fetchall() == [(1,)]


async def test_expires_at_is_the_earlier_of_72h_and_slot_midnight(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", date(2026, 12, 2), 1)])
        assert io.expires_at == datetime(2026, 12, 1, 15, tzinfo=UTC)


async def test_send_refusals(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT
        )
        io = line.io_id
        v = {"price": "¥1"}
        for name, values, msg in [
            ("", v, "Give the IO a name."),
            ("x", {}, "exactly: price"),
            ("x", {**v, "extra": "1"}, "exactly: price"),
            ("x", {"price": "x" * 201}, "200"),
        ]:
            with pytest.raises(IoError, match=msg):
                await send(conn, m.advertiser.id, io, name, "", "", values, AT, stripe=PAY)
        await remove_line(conn, m.advertiser.id, line.id)  # the draft goes with its last line
        with pytest.raises(IoError, match="No such IO."):
            await send(conn, m.advertiser.id, io, "x", "", "", {}, AT, stripe=PAY)


async def _booking_vars(conn: AsyncConnection, bid: UUID) -> dict[str, str]:
    cur = await conn.execute("select vars from bookings where id = %s", (bid,))
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_accept_writes_bookings_with_the_accepted_values(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1), ("day", MON + timedelta(1), 1)])
        done = await accept(conn, m.owner.id, io.id, {"price": "¥180"}, AT, stripe=PAY)
        assert done.status == "accepted" and done.decided_at == AT
        lines = await io_lines(conn, io.id)
        assert all(line.booking_id for line in lines)
        assert await _booking_vars(conn, lines[0].booking_id) == {"price": "¥180"}  # pyright: ignore
        ads = await bookings.ads_today(conn, m.slot.id, MON)
        assert json.loads(ads[0]["adParameters"])["vars"]["price"] == "¥180"
        vs = await io_vars(conn, done)
        assert vs == [Var("price", "¥198", "¥180")] and vs[0].changed


async def test_accept_needs_every_value(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        c = await creatives.store(
            conn, "https://v.example/b.mp4", None, "{}",
            {"layers": [{"content": {"kind": "text", "text": "Till {until}"}}]},
        )  # fmt: skip
        ad = await create_ad(conn, m.advertiser.id)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative) values (%s, %s) returning id",
            (ad.id, c.sha256),
        )
        row = await cur.fetchone()
        assert row
        io = await _sent(conn, m, [("day", MON, 1)], version=row[0], values={"until": ""})
        with pytest.raises(IoError, match="Fill in until to accept."):
            await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)


async def test_accept_refuses_a_full_day_naming_line_and_day(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        a = await _sent(conn, m, [("day", MON, 2)])
        b = await _sent(conn, m, [("day", MON + timedelta(1), 1)])
        await accept(conn, m.owner.id, a.id, {}, AT, stripe=PAY)
        with pytest.raises(IoError, match=r"line 1.*2026-12-08|2026-12-08.*line 1"):
            await accept(conn, m.owner.id, b.id, {}, AT, stripe=PAY)
        assert all(line.booking_id is None for line in await io_lines(conn, b.id))
        both = await _sent(
            conn, m, [("day", MON + timedelta(10), 2), ("day", MON + timedelta(11), 1)]
        )
        with pytest.raises(IoError, match="No room"):
            await accept(conn, m.owner.id, both.id, {}, AT, stripe=PAY)
        assert all(line.booking_id is None for line in await io_lines(conn, both.id))


async def test_accept_keeps_a_sent_lines_days_after_the_template_is_cleared(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])
        await conn.execute("delete from timetable where slot_id = %s", (m.slot.id,))
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        cur = await conn.execute(
            "select d.day from io_days d join io_lines l on l.id = d.line_id"
            " where l.io_id = %s order by d.day",
            (io.id,),
        )
        assert [r[0] for r in await cur.fetchall()] == [MON, MON + timedelta(1)]


async def test_search_and_accept_use_a_frozen_days_hours(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    at = datetime(2026, 11, 27, tzinfo=UTC)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])
        await paint(conn, m.slot.id, {(wd, h): "Morning" for wd in range(7) for h in range(7, 10)})

        async def found(first: date, count: int) -> dict[str, Offerable]:
            rows = await find_slots(conn, m.kiosk.id, first, "day", count, at)
            return {o.daypart.name: o for o in rows if o.slot.id == m.slot.id}

        two = (await found(MON, 2))["All day"]
        assert two.quote.days == [MON, MON + timedelta(1)]
        assert two.day_hours == [24, 24]
        assert (await found(MON, 3))["All day"].quote.days == [MON, MON + timedelta(1)]
        assert "All day" not in await found(MON + timedelta(2), 1)
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        cur = await conn.execute(
            "select d.day from io_days d join io_lines l on l.id = d.line_id where l.io_id = %s"
            " order by d.day",
            (io.id,),
        )
        assert [r[0] for r in await cur.fetchall()] == [MON, MON + timedelta(1)]


async def test_decline_and_expiry(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        a = await _sent(conn, m, [("day", MON, 1)])
        with pytest.raises(IoError, match="Give the advertiser a reason."):
            await decline(conn, m.owner.id, a.id, " ", AT, stripe=PAY)
        d = await decline(conn, m.owner.id, a.id, "Full", AT, stripe=PAY)
        assert (d.status, d.decline_reason, d.decided_at) == ("declined", "Full", AT)
        b = await _sent(conn, m, [("day", MON, 1)])
        assert await expire_overdue(conn, AT + timedelta(hours=73), stripe=PAY) == 1
        got = await get_io(conn, m.advertiser.id, b.id)
        assert got and got.status == "expired"
        with pytest.raises(IoError, match="no longer waiting"):
            await accept(conn, m.owner.id, b.id, {}, AT + timedelta(hours=73), stripe=PAY)


async def test_withdraw_rules(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        p = await _sent(conn, m, [("day", MON, 1)])
        assert (await withdraw(conn, m.advertiser.id, p.id, AT, stripe=PAY)).status == "withdrawn"
        same = await _sent(conn, m, [("day", MON, 1)])
        await accept(conn, m.owner.id, same.id, {}, AT, stripe=PAY)
        with pytest.raises(IoError, match="can't be withdrawn"):
            await withdraw(conn, m.advertiser.id, same.id, AT, stripe=PAY)
        chg = await _sent(conn, m, [("day", MON + timedelta(3), 1)])
        await accept(conn, m.owner.id, chg.id, {"price": "¥1"}, AT, stripe=PAY)
        lines = await io_lines(conn, chg.id)
        got = await get_io(conn, m.advertiser.id, chg.id)
        assert got and got.starts_at
        vars = await io_vars(conn, got)
        assert can_withdraw(got, vars, got.starts_at - timedelta(seconds=1), True)
        assert not can_withdraw(got, vars, got.starts_at, True)
        w = await withdraw(conn, m.advertiser.id, chg.id, AT, stripe=PAY)
        assert w.status == "withdrawn"
        cur = await conn.execute(
            "select status from bookings where id = %s", (lines[0].booking_id,)
        )
        assert await cur.fetchone() == ("cancelled",)


async def test_sent_values_are_stripped_so_accepting_as_is_is_unchanged(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)], values={"price": "¥198 "})
        done = await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        vs = await io_vars(conn, done)
        assert vs == [Var("price", "¥198", "¥198")] and not vs[0].changed


async def test_withdraw_skips_a_booking_already_cancelled(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        chg = await _sent(conn, m, [("day", MON + timedelta(3), 1)])
        await accept(conn, m.owner.id, chg.id, {"price": "¥1"}, AT, stripe=PAY)
        (line,) = await io_lines(conn, chg.id)
        assert line.booking_id
        await bookings.cancel(conn, line.booking_id, from_io=True)
        assert (
            await withdraw(conn, m.advertiser.id, chg.id, AT, stripe=PAY)
        ).status == "withdrawn"


async def _draft(conn: AsyncConnection) -> UUID:
    cur = await conn.execute("select id from ios where status = 'draft'")
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_send_holds_on_the_card_once(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 3)], stripe=pay)
        again = await send(conn, m.advertiser.id, io.id, "x", "", "", {}, AT, stripe=pay)
    assert again == io and fake.names() == ["payment_methods.create", "payment_intents.create"]
    (_, clone), (_, hold) = fake.calls
    assert (clone["customer"], clone["payment_method"], clone["stripe_account"]) == (
        "cus_foods", "pm_foods", "acct_mart",
    )  # fmt: skip
    assert (hold["amount"], hold["currency"], hold["capture_method"], hold["stripe_account"]) == (
        3000, "jpy", "manual", "acct_mart",
    )  # fmt: skip
    assert hold["idempotency_key"] == f"promoreel-io-{io.id}-pm_foods-3000-hold"
    assert io.payment_intent and io.payment_intent.startswith("pi_")
    assert io.stripe_account == "acct_mart"


async def test_send_refused_by_the_card_leaves_a_draft(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    fake.decline = "card_declined"
    async with pool.connection() as conn:
        with pytest.raises(IoError) as e:
            await _sent(conn, m, [("day", MON, 1)], stripe=Stripe(fake, UI))
        assert e.value.template == DECLINED
        cur = await conn.execute("select status, payment_intent from ios")
        assert await cur.fetchall() == [("draft", None)]


async def test_a_changed_card_is_a_fresh_attempt(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    fake.decline = "card_declined"
    async with pool.connection() as conn:
        with pytest.raises(IoError):
            await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        io_id = await _draft(conn)
        await conn.execute("update advertiser_cards set payment_method = 'pm_new'")
        fake.decline = None
        io = await send(conn, m.advertiser.id, io_id, "W", "", "", {"price": "¥1"}, AT, stripe=pay)
    assert io.status == "pending"
    assert [p["idempotency_key"] for _, p in fake.calls] == [
        f"promoreel-io-{io_id}-{pm}-{step}" for pm in ("pm_foods", "pm_new")
        for step in ("1000-clone", "1000-hold")
    ]  # fmt: skip


async def test_a_changed_total_is_a_fresh_hold(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    fake.decline = "card_declined"
    async with pool.connection() as conn:
        with pytest.raises(IoError):
            await _sent(conn, m, [("day", MON, 1), ("day", MON + timedelta(1), 1)], stripe=pay)
        io_id = await _draft(conn)
        await remove_line(conn, m.advertiser.id, (await io_lines(conn, io_id))[-1].id)
        fake.decline = None
        await send(conn, m.advertiser.id, io_id, "W", "", "", {"price": "¥1"}, AT, stripe=pay)
    assert [p["idempotency_key"] for n, p in fake.calls if n == "payment_intents.create"] == [
        f"promoreel-io-{io_id}-pm_foods-2000-hold", f"promoreel-io-{io_id}-pm_foods-1000-hold",
    ]  # fmt: skip


async def test_a_hold_cancelled_elsewhere_lets_the_io_close(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        gone = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        taken = await _sent(conn, m, [("day", MON, 1)], m.kiosk_slot, stripe=pay)
        assert gone.payment_intent and taken.payment_intent
        fake.elsewhere = {gone.payment_intent: "canceled", taken.payment_intent: "succeeded"}
        assert (
            await withdraw(conn, m.advertiser.id, gone.id, AT, stripe=pay)
        ).status == "withdrawn"
        with pytest.raises(InvalidRequestError):
            async with conn.transaction():
                await withdraw(conn, m.advertiser.id, taken.id, AT, stripe=pay)
        got = await get_io(conn, m.advertiser.id, taken.id)
        assert got and got.status == "pending"


async def test_send_without_a_card_or_stripe_refuses(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        with pytest.raises(IoError) as e:
            await _sent(conn, m, [("day", MON, 1)], stripe=None)
        assert e.value.template == NO_PAYMENTS
        await conn.execute("delete from advertiser_cards")
        with pytest.raises(IoError) as e:
            await send(
                conn, m.advertiser.id, await _draft(conn), "W", "", "", {"price": "¥1"}, AT,
                stripe=Stripe(fake, UI),
            )  # fmt: skip
        assert e.value.template == NO_CARD
    assert fake.calls == []


async def test_send_to_an_owner_not_ready_calls_no_stripe(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await conn.execute("update owner_accounts set charges = false")
        with pytest.raises(IoError) as e:
            await _sent(conn, m, [("day", MON, 1)], stripe=Stripe(fake, UI))
        assert e.value.template == NOT_READY and "Mart" in str(e.value)
    assert fake.calls == []


async def test_decline_expire_withdraw_cancel_the_hold(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        a = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await decline(conn, m.owner.id, a.id, "Full", AT, stripe=pay)
        b = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        assert await expire_overdue(conn, AT + timedelta(hours=73), stripe=pay) == 1
        c = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await withdraw(conn, m.advertiser.id, c.id, AT, stripe=pay)
        got = await get_io(conn, m.advertiser.id, b.id)
        assert got
        with pytest.raises(IoError, match="no longer open"):
            await _close(conn, got, "expired", AT, pay)
    cancels = [p for n, p in fake.calls if n == "payment_intents.cancel"]
    assert [(p["id"], p["stripe_account"], p["idempotency_key"]) for p in cancels] == [
        (io.payment_intent, "acct_mart", f"promoreel-io-{io.id}-cancel") for io in (a, b, c)
    ]


async def test_closing_a_held_io_without_stripe_changes_nothing(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        with pytest.raises(PaymentsOff):
            await withdraw(conn, m.advertiser.id, io.id, AT, stripe=None)
        got = await get_io(conn, m.advertiser.id, io.id)
        assert got and got.status == "pending"


async def test_an_expiry_stripe_refuses_leaves_the_others(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        a = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        b = await _sent(conn, m, [("day", MON, 1)], m.kiosk_slot, stripe=pay)
        cancel = fake.v1.payment_intents.cancel

        def refuse_a(intent: str, *rest: object) -> object:
            if intent == a.payment_intent:
                raise APIConnectionError("down")
            return cancel(intent, *rest)

        fake.v1.payment_intents.cancel = refuse_a
        assert await expire_overdue(conn, AT + timedelta(hours=73), stripe=pay) == 1
        cur = await conn.execute("select id, status from ios order by number")
        assert await cur.fetchall() == [(a.id, "pending"), (b.id, "expired")]


async def test_the_deadline_is_at_most_144_hours(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        with pytest.raises(MoneyError):
            await set_settings(conn, 20, 145)
        await set_settings(conn, 20, 144)
        assert (await settings(conn)).deadline_h == 144


async def test_send_holds_the_total_at_the_current_fee(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await set_settings(conn, 30, 48)
        io = await _sent(conn, m, [("day", MON, 3)])
        assert (io.held, io.fee_pct, io.expires_at) == (3000, 30, AT + timedelta(hours=48))


async def test_accept_makes_the_days_and_withdraw_releases_them(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON + timedelta(3), 3)])
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=PAY)
        cur = await conn.execute("select amount, status from io_days order by day")
        assert await cur.fetchall() == [(1000, "waiting")] * 3
        await withdraw(conn, m.advertiser.id, io.id, AT, stripe=PAY)
        cur = await conn.execute("select status from io_days")
        assert {r[0] for r in await cur.fetchall()} == {"released"}


async def test_close_day_with_a_stale_day_changes_nothing(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    from promoreel import settlement

    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON + timedelta(3), 1)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=pay)
        cur = await conn.execute(
            "select line_id, day, amount, fee, status, release_pct from io_days"
        )
        stale = settlement.Day(*(await cur.fetchall())[0])
        first = await settlement.close_day(
            conn, stale, status="released", release_pct=100, at=AT, stripe=pay
        )
        assert first.status == "released"
        days = "select line_id, day, status, release_pct, decided_at, refund from io_days"
        cur = await conn.execute(days)
        before = (await cur.fetchall(), list(fake.calls))
        again = await settlement.close_day(
            conn, stale, status="paid", release_pct=0, at=AT + timedelta(1), stripe=pay
        )
        assert again == first
        cur = await conn.execute(days)
        assert (await cur.fetchall(), fake.calls) == before


async def test_an_org_booking_its_own_slot_may_start_today(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    today = date(2026, 12, 1)
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        assert house
        screen = await make_slot(conn, house, "House screen")
        await site_on(conn, screen)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, house.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await add_line(conn, house.id, screen.id, row[0], "day", today, 1, None, False, AT)
        io = await send(
            conn, house.id, line.io_id, "Test", "", "", {"price": "¥1"}, AT, stripe=None
        )
        assert io.expires_at == AT + timedelta(hours=72)
        io = await accept(conn, house.id, io.id, {}, AT, stripe=PAY)
        assert io.status == "accepted"
        assert len(await bookings.ads_today(conn, screen.id, today)) == 1
        with pytest.raises(IoError, match="after today"):  # another org's slot: still tomorrow
            await add_line(conn, house.id, m.slot.id, row[0], "day", today, 1, None, False, AT)


async def test_an_own_io_sends_without_stripe(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        assert house
        screen = await make_slot(conn, house, "House screen")
        await site_on(conn, screen)
        offers = await find_slots(conn, house.id, date(2026, 12, 1), "day", 3, AT)
        mine = [o for o in offers if o.slot.id == screen.id]
        assert mine and all(o.own and o.quote.amount == 0 and len(o.quote.days) == 3 for o in mine)
        theirs = await find_slots(conn, m.advertiser.id, date(2026, 12, 2), "day", 3, AT)
        assert not any(o.own for o in theirs) and all(o.quote.amount > 0 for o in theirs)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, house.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await add_line(
            conn, house.id, screen.id, row[0], "day", date(2026, 12, 1), 3, None, False, AT
        )
        assert line.amount == 0
        io = await send(
            conn, house.id, line.io_id, "Test", "", "", {"price": "¥1"}, AT, stripe=None
        )
        assert io.status == "pending" and io.held == 0
        io = await accept(conn, house.id, io.id, {}, AT, stripe=PAY)
        assert io.status == "accepted"
        cur = await conn.execute(
            "select count(*) from io_days d join io_lines l on l.id = d.line_id"
            " where l.io_id = %s",
            (io.id,),
        )
        assert (await cur.fetchone()) == (0,)


async def _pair(conn: AsyncConnection, slot_id: UUID) -> UUID:
    screen, _ = await paired(conn, slot_id, "Till")
    return screen.id


async def _screen_line_count(conn: AsyncConnection, io_id: UUID) -> int | None:
    return (await io_lines(conn, io_id))[0].screens


async def test_send_records_the_screens_paired(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        await _pair(conn, m.slot.id)
        await _pair(conn, m.slot.id)
        io = await _sent(conn, m, [("day", MON, 1)])
        assert await _screen_line_count(conn, io.id) == 2


async def test_send_refuses_a_screen_slot_with_none_paired(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        with pytest.raises(IoError, match="no screens paired"):
            await _sent(conn, m, [("day", MON, 1)])


async def test_send_leaves_a_page_line_without_screens(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        assert await _screen_line_count(conn, io.id) is None


async def test_accept_needs_the_screens_recorded_at_send(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        first = await _pair(conn, m.slot.id)
        await _pair(conn, m.slot.id)
        io = await _sent(conn, m, [("day", MON, 1)])
        await remove(conn, m.slot.id, first)
        with pytest.raises(IoError, match="1 of 2 screens"):
            await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        await _pair(conn, m.slot.id)
        assert (await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)).status == "accepted"


async def test_a_screen_paired_after_send_does_not_raise_the_target(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        await _pair(conn, m.slot.id)
        await _pair(conn, m.slot.id)
        io = await _sent(conn, m, [("day", MON, 1)])
        await _pair(conn, m.slot.id)
        assert await _screen_line_count(conn, io.id) == 2
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        assert await _screen_line_count(conn, io.id) == 2


async def test_accept_captures_with_the_days_fees(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        await conn.execute("update market_settings set fee_pct = 10")
        io = await _sent(conn, m, [("day", MON, 3)], stripe=pay)
        done = await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
        cur = await conn.execute(
            "select sum(d.fee) from io_days d join io_lines l on l.id = d.line_id"
            " where l.io_id = %s",
            (io.id,),
        )
        row = await cur.fetchone()
        assert row
        fee = int(row[0])
        cur = await conn.execute("select application_fee from ios where id = %s", (io.id,))
        stored = await cur.fetchone()
    assert fee > 0 and done.status == "accepted" and stored and stored[0].startswith("fee_")
    (_, cap) = fake.calls[-1]
    assert (cap["id"], cap["application_fee_amount"], cap["stripe_account"]) == (
        io.payment_intent, fee, "acct_mart",
    )  # fmt: skip
    assert cap["idempotency_key"] == f"promoreel-io-{io.id}-capture"
    assert cap["expand"] == ["latest_charge"]


async def test_accept_retries_capture_once(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        fake.down = True
        with pytest.raises(APIConnectionError):
            async with conn.transaction():
                await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
        cur = await conn.execute("select status from ios where id = %s", (io.id,))
        assert (await cur.fetchone()) == ("pending",)
        cur = await conn.execute("select count(*) from io_days")
        assert (await cur.fetchone()) == (0,)
        fake.down = False
        done = await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
    assert done.status == "accepted"
    assert fake.names().count("payment_intents.capture") == 1


async def test_accepting_a_held_io_without_stripe_changes_nothing(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        with pytest.raises(PaymentsOff):
            await accept(conn, m.owner.id, io.id, {}, AT, stripe=None)
        cur = await conn.execute("select status from ios where id = %s", (io.id,))
        assert (await cur.fetchone()) == ("pending",)


async def test_accept_with_no_fee_sends_none(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        await conn.execute("update market_settings set fee_pct = 0")
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
        cur = await conn.execute("select application_fee from ios where id = %s", (io.id,))
        assert (await cur.fetchone()) == (None,)
    assert "application_fee_amount" not in fake.calls[-1][1]


async def test_accept_after_a_capture_that_got_through(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        await conn.execute("update market_settings set fee_pct = 10")
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        assert io.payment_intent
        fake.elsewhere = {io.payment_intent: "succeeded"}  # captured, the reply was lost
        done = await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
        cur = await conn.execute("select application_fee from ios where id = %s", (io.id,))
        row = await cur.fetchone()
    assert done.status == "accepted" and row and row[0].startswith("fee_")


async def test_a_changed_total_clones_the_card_afresh(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    fake.decline = "card_declined"
    async with pool.connection() as conn:
        with pytest.raises(IoError):
            await _sent(conn, m, [("day", MON, 1), ("day", MON + timedelta(1), 1)], stripe=pay)
        io_id = await _draft(conn)
        await remove_line(conn, m.advertiser.id, (await io_lines(conn, io_id))[-1].id)
        fake.decline = None
        await send(conn, m.advertiser.id, io_id, "W", "", "", {"price": "¥1"}, AT, stripe=pay)
    keys = [p["idempotency_key"] for n, p in fake.calls if n == "payment_methods.create"]
    assert keys == [f"promoreel-io-{io_id}-pm_foods-{a}-clone" for a in (2000, 1000)]


async def test_an_unreleased_hold_warning_names_the_io(
    pool: AsyncConnectionPool, fake: FakeStripe, caplog: pytest.LogCaptureFixture
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        fake.v1.payment_intents.cancel = lambda *a, **k: (_ for _ in ()).throw(  # type: ignore
            APIConnectionError("down")
        )
        assert await expire_overdue(conn, AT + timedelta(hours=73), stripe=pay) == 0
    assert any(str(io.id) in r.getMessage() for r in caplog.records)


async def test_stopping_the_owner_declines_its_waiting_ios_and_releases_holds(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        waiting = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        kept = await _sent(conn, m, [("day", MON + timedelta(days=1), 1)], stripe=pay)
        await accept(conn, m.owner.id, kept.id, {}, AT, stripe=pay)
        await conn.execute("update orgs set status = 'suspended' where id = %s", (m.owner.id,))
        assert await close_stopped(conn, AT, stripe=pay) == 1
        io = await get_io(conn, m.advertiser.id, waiting.id)
        assert io and (io.status, io.decline_reason) == ("declined", OWNER_STOPPED)
        assert fake.names()[-1] == "payment_intents.cancel"
        accepted = await get_io(conn, m.advertiser.id, kept.id)
        assert accepted and accepted.status == "accepted"  # what is booked runs on
        assert await close_stopped(conn, AT, stripe=pay) == 0


async def test_stopping_the_advertiser_withdraws_its_waiting_ios(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        waiting = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await conn.execute("update orgs set status = 'closing' where id = %s", (m.advertiser.id,))
        assert await close_stopped(conn, AT, stripe=pay) == 1
        io = await get_io(conn, m.advertiser.id, waiting.id)
        assert io and io.status == "withdrawn"


async def test_a_hold_stripe_wont_release_stays_pending(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        waiting = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await conn.execute("update orgs set status = 'suspended' where id = %s", (m.owner.id,))
        fake.down = True
        assert await close_stopped(conn, AT, stripe=pay) == 0
        io = await get_io(conn, m.advertiser.id, waiting.id)
        assert io and io.status == "pending"
        fake.down = False
        assert await close_stopped(conn, AT, stripe=pay) == 1


async def test_the_sweep_closes_a_stopped_orgs_waiting_ios(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    m = await market(pool)
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        waiting = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await conn.execute("update orgs set status = 'suspended' where id = %s", (m.owner.id,))
    await sweep.steps(pool, pay, lambda: AT)
    async with pool.connection() as conn:
        io = await get_io(conn, m.advertiser.id, waiting.id)
        assert io and (io.status, io.decline_reason) == ("declined", OWNER_STOPPED)


JAN, FEB, MAR = date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1)


def test_starts() -> None:
    assert starts("month", date(2026, 12, 20)) == [JAN, FEB, MAR]  # over the year end
    weeks = starts("week", date(2026, 12, 16))  # a Wednesday: the next Monday
    assert weeks[0] == date(2026, 12, 21) and len(weeks) == 4
    assert weeks[1] - weeks[0] == timedelta(weeks=1)
    assert starts("day", MON) == [MON + timedelta(days=i) for i in range(7)]


async def test_first_start_is_after_today_on_anothers_slot(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        b = m.advertiser.id
        assert await first_start(conn, b, "month", datetime(2027, 1, 1, 3, tzinfo=UTC)) == FEB
        assert await first_start(conn, b, "day", AT) == date(2026, 12, 2)


async def test_periods_lays_out_columns(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    at = datetime(2026, 12, 14, 3, tzinfo=UTC)
    async with pool.connection() as conn:

        async def rows(
            kind: Kind = "month", start: date | None = None
        ) -> list[list[Offerable | None]]:
            first = start or await first_start(conn, m.advertiser.id, kind, at)
            return await periods(conn, m.advertiser.id, kind, first, at, slot_id=m.slot.id)

        assert await rows() == []  # no month price
        await by_the_month(conn, m.slot.id, m.kiosk_slot.id)
        dp = await dayparts.only(conn, m.slot.id)
        await bookings.book(conn, m.slot.id, await _sha(conn, m), JAN, date(2027, 1, 31))
        ((jan, feb, mar),) = await rows()
        assert jan and feb and mar and [c.quote.first for c in (jan, feb, mar)] == [JAN, FEB, MAR]
        assert jan.daypart.id == dp.id and jan.full and not feb.full
        # a day the kind doesn't run is an empty cell; the row stays
        await conn.execute(
            "delete from timetable where slot_id = %s and weekday >= 5", (m.slot.id,)
        )  # weekends off
        (row,) = await rows("day", date(2026, 12, 19))  # Sat 19 to Fri 25
        assert row[0] is None and row[1] is None  # Sat, Sun
        assert row[2] and row[2].quote.first == date(2026, 12, 21)
        await conn.execute("update dayparts set closed = true where id = %s", (dp.id,))
        assert await rows() == []


async def test_covers_finds_a_drafted_period_at_any_grain(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
        feb = await add_line(
            conn, m.advertiser.id, m.slot.id, None, "month", FEB, 1, None, False, at=AT
        )
        lines = await io_lines(conn, feb.io_id)

        def week(first: date, slot: Slot = m.slot) -> bool:
            last = first + timedelta(days=6)
            return covers(lines, slot.id, feb.daypart_id, first, last)

        assert week(date(2027, 2, 8)) and week(date(2027, 1, 26))  # inside; Jan 26–Feb 1
        assert not week(date(2027, 3, 8)) and not week(date(2027, 2, 8), m.kiosk_slot)


async def test_the_same_month_twice_is_one_line(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)

        async def add(version: UUID | None, first: date = FEB) -> UUID:
            return (await add_line(
                conn, m.advertiser.id, m.slot.id, version, "month", first, 1, None, False, at=AT
            )).id  # fmt: skip

        line = await add(None)
        assert await add(None) == line
        march = await add(None, MAR)
        assert march != line
        await set_ad(conn, m.advertiser.id, march, m.version)
        assert await add(None, MAR) == march  # its ad chosen since: still that month, once
        await conn.execute("update io_lines set version_id = null where id = %s", (march,))
        assert await add(m.version) != line  # with an ad it is another purchase
        (io,) = await org_ios(conn, m.advertiser.id)
        lines = await io_lines(conn, io.id)
        ads = [(ln.version_id, ln.creative, ln.ad_name, ln.version_at) for ln in lines]
        assert len(ads) == 3 and ads.count((None, None, None, None)) == 2
        assert await io_vars(conn, io)  # the line with an ad still asks for its values


async def give_ad(conn: AsyncConnection, org: Org, name: str = "Bread") -> UUID:
    """An ad of the org's with one version and no values to fill; the version."""
    c = await creatives.store(conn, f"https://v.example/{name}.mp4", None, "{}", {"layers": []})
    ad = await create_ad(conn, org.id)
    await conn.execute("update ads set name = %s where id = %s", (name, ad.id))
    cur = await conn.execute(
        "insert into ad_versions (ad_id, creative) values (%s, %s) returning id",
        (ad.id, c.sha256),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def month_line(conn: AsyncConnection, m: Market, first: date = FEB) -> Line:
    """A month of Home in Foods' draft, its ad not chosen."""
    await by_the_month(conn, m.slot.id)
    return await add_line(
        conn, m.advertiser.id, m.slot.id, None, "month", first, 1, None, False, at=AT
    )


async def test_send_needs_an_ad_on_every_line(pool: AsyncConnectionPool) -> None:
    m, fake = await market(pool), FakeStripe()
    pay = Stripe(fake, UI)
    async with pool.connection() as conn:
        await add_line(conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT)
        line = await month_line(conn, m)
        price = {"price": "¥250"}
        with pytest.raises(IoError, match="Choose an ad before sending."):
            await send(conn, m.advertiser.id, line.io_id, "W", "", "", price, AT, stripe=pay)
        io = await get_io(conn, m.advertiser.id, line.io_id)
        assert io and io.status == "draft" and not fake.calls
        await set_ad(conn, m.advertiser.id, line.id, await give_ad(conn, m.advertiser))
        sent = await send(conn, m.advertiser.id, line.io_id, "W", "", "", price, AT, stripe=pay)
        assert sent.status == "pending"


async def test_set_ad_refusals(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line, other = await month_line(conn, m), await bakery(conn)
        theirs = await give_ad(conn, other)
        with pytest.raises(IoError, match="Choose one of your ads."):
            await set_ad(conn, m.advertiser.id, line.id, theirs)
        with pytest.raises(IoError, match="No such IO."):
            await set_ad(conn, other.id, line.id, theirs)
        await set_ad(conn, m.advertiser.id, line.id, m.version)
        await send(conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"}, AT, stripe=PAY)
        with pytest.raises(IoError, match="No such IO."):
            await set_ad(conn, m.advertiser.id, line.id, await give_ad(conn, m.advertiser))
        (sent,) = await io_lines(conn, line.io_id)
        assert sent.version_id == m.version


async def test_default_name(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        month = await month_line(conn, m)
        day = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT
        )
    assert default_name([month, day]) == "Home 2/1–2/28"
    assert default_name([day]) == "Home 12/7" and default_name([]) == ""


async def _side(conn: AsyncConnection, m: Market) -> Slot:
    """A second slot of Mart's without the member integration Home has: a mixed draft."""
    side = await make_slot(conn, m.owner, "Side")
    await conn.execute("update slots set integration_id = null where id = %s", (side.id,))
    await site_on(conn, side, "side.example")
    return side


async def test_extras_apply_where_they_can(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        side = await _side(conn, m)

        async def add(slot: Slot, first: date, version: UUID | None = m.version) -> Line:
            return await add_line(
                conn, m.advertiser.id, slot.id, version, "day", first, 1, None, False, AT
            )

        home, other = await add(m.slot, MON), await add(side, MON)
        await set_extras(conn, m.advertiser.id, home.io_id, Offer("Off", "SAVE", 14), False)
        assert await extras(conn, home.io_id) == (Offer("Off", "SAVE", 14), False)

        async def offer(line: Line) -> str | None:
            (got,) = [x for x in await io_lines(conn, home.io_id) if x.id == line.id]
            return got.offer_title

        assert (await offer(home), await offer(other)) == ("Off", None)
        later = await add(side, MON + timedelta(days=1), None)
        await set_ad(conn, m.advertiser.id, later.id, m.version)
        assert await offer(later) is None  # no integration there
        waiting = await add(m.slot, MON + timedelta(days=1), None)
        assert await offer(waiting) is None  # no ad yet
        await set_ad(conn, m.advertiser.id, waiting.id, m.version)
        assert await offer(waiting) == "Off"
        added = await add(m.slot, MON + timedelta(days=2))
        assert await offer(added) == "Off"


async def test_extras_nowhere_is_refused(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await add_line(
            conn, m.advertiser.id, m.kiosk_slot.id, m.version, "day", MON, 1, None, False, AT
        )
        with pytest.raises(bookings.BookingError) as e:
            await set_extras(conn, m.advertiser.id, line.io_id, Offer("Off", None, 14), False)
        assert e.value.template == "A coupon needs the owner's member integration."
        with pytest.raises(bookings.BookingError):  # a bad code, whatever the lines
            bad = Offer("Off", "bad code!", 14)
            await set_extras(conn, m.advertiser.id, line.io_id, bad, False)


async def test_one_ad_fills_every_line(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
        a, _ = [
            await add_line(conn, m.advertiser.id, m.slot.id, None, "month", d, 1, None, False, AT)
            for d in (FEB, MAR)
        ]
        assert await set_ads(conn, m.advertiser.id, a.io_id, m.version) == 2
        assert {x.version_id for x in await io_lines(conn, a.io_id)} == {m.version}
        assert await set_ads(conn, m.advertiser.id, a.io_id, m.version) == 0


async def test_once_keeps_one_line_for_a_time_under_the_draft_lock(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:

        async def tap(kind: Kind, first: date, version: UUID | None = m.version) -> Line:
            return await add_line(
                conn, m.advertiser.id, m.slot.id, version, kind, first, 1, None, False, AT,
                once=True,
            )  # fmt: skip

        line = await tap("day", MON)
        assert (await tap("day", MON)).id == line.id  # a double tap, ad carried
        with pytest.raises(IoError) as e:
            await tap("week", MON)
        assert e.value.template == "That time is already in your application."
        assert len(await io_lines(conn, line.io_id)) == 1


async def test_an_ad_is_deleted_hidden_or_refused(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        ad_of = "select ad_id from ad_versions where id = %s"
        ad = (await (await conn.execute(ad_of, (m.version,))).fetchone())[0]  # type: ignore
        line = await add_line(conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT)  # fmt: skip  # noqa: E501
        with pytest.raises(AdError, match="It's in an application. Remove it there first."):
            await remove_ad(conn, m.advertiser.id, ad, AT)
        await send(conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"}, AT, stripe=PAY)
        with pytest.raises(AdError, match="It's booked"):  # waiting for an answer
            await remove_ad(conn, m.advertiser.id, ad, AT)
        await accept(conn, m.owner.id, line.io_id, {}, AT, stripe=PAY)
        with pytest.raises(AdError, match="It's booked"):  # its last day, 23:59 in Tokyo
            await remove_ad(conn, m.advertiser.id, ad, datetime(2026, 12, 7, 14, 59, tzinfo=UTC))
        over = datetime(2026, 12, 7, 15, tzinfo=UTC)
        assert await remove_ad(conn, m.advertiser.id, ad, over) == "hidden"
        assert ad not in [a.id for a, _ in await org_ads(conn, m.advertiser.id)]
        with pytest.raises(IoError, match="Choose one of your ads."):  # its version, not choosable
            await add_line(conn, m.advertiser.id, m.slot.id, m.version, "day", TUE, 1, None, False, AT)  # fmt: skip  # noqa: E501
        unused = await create_ad(conn, m.advertiser.id)
        await conn.execute(
            "insert into ad_versions (ad_id, creative) select %s, creative"
            " from ad_versions where id = %s",
            (unused.id, m.version),
        )
        video = await create_ad(conn, m.owner.id)
        await conn.execute(
            "insert into playlist (slot_id, ad_id, position) values (%s, %s, 0)",
            (m.slot.id, video.id),
        )
        with pytest.raises(AdError, match="It's in a playlist. Take it out there first."):
            await remove_ad(conn, m.owner.id, video.id, AT)
        assert await remove_ad(conn, m.advertiser.id, unused.id, AT) == "deleted"
        assert await (await conn.execute("select from ads where id = %s", (unused.id,))).fetchone() is None  # noqa: E501


async def test_a_slot_ends_only_when_nothing_is_sold_or_waiting(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        with pytest.raises(SlotError, match="Something is sold or waiting for an answer here."):
            await slots.end_slot(conn, m.owner.id, m.slot.id, AT)
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        with pytest.raises(SlotError, match="Something is sold or waiting for an answer here."):
            await slots.end_slot(conn, m.owner.id, m.slot.id, AT)
        line = await add_line(conn, m.advertiser.id, m.kiosk_slot.id, m.version, "day", MON, 1, None, False, AT)  # fmt: skip  # noqa: E501
        await slots.end_slot(conn, m.kiosk.id, m.kiosk_slot.id, AT)
        assert m.kiosk_slot.id not in [s.id for s in await slots.org_slots(conn, m.kiosk.id)]
        assert await io_lines(conn, line.io_id) == []  # the draft line on it went
        assert not await periods(conn, m.advertiser.id, "day", MON, AT, venue_id=None, slot_id=m.kiosk_slot.id)  # noqa: E501


async def test_an_ad_that_ran_is_hidden_even_without_a_line_or_schedule(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        extra = await create_ad(conn, m.advertiser.id)
        await conn.execute(
            "insert into ad_versions (ad_id, creative) select %s, creative"
            " from ad_versions where id = %s",
            (extra.id, m.version),
        )
        # it aired as a scheduled extra, then the owner stopped it: its schedule rows are gone
        await conn.execute("update bookings set stopped_ads = stopped_ads || %s", (extra.id,))
        assert await remove_ad(conn, m.advertiser.id, extra.id, AT) == "hidden"


async def test_integration_off_waits_for_a_pending_coupon_or_survey(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _sent(conn, m, [("day", MON, 1)])
        await conn.execute("update io_lines set survey = true")
        with pytest.raises(IntegrationError, match="waiting for an answer"):
            await integrations.turn_off_integration(conn, m.owner, AT)


async def test_a_hidden_ad_cant_go_into_a_playlist(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        video = await create_ad(conn, m.owner.id)
        await conn.execute(
            "insert into ad_versions (ad_id, creative) select %s, creative"
            " from ad_versions where id = %s returning id",
            (video.id, m.version),
        )
        await conn.execute(
            "update ads set current_version = (select id from ad_versions where ad_id = %s),"
            " hidden_at = now() where id = %s",
            (video.id, video.id),
        )
        with pytest.raises(PlaylistError):
            await playlist.add(conn, m.owner.id, m.slot.id, video.id)


async def test_a_send_in_flight_holds_off_ending_its_slot_and_removing_the_card(
    pool: AsyncConnectionPool,
) -> None:
    from promoreel import closing, payments
    from promoreel.ios import _check_sellable  # pyright: ignore[reportPrivateUsage]

    m = await market(pool)
    async with pool.connection() as a:
        line = await add_line(a, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT)  # fmt: skip  # noqa: E501
    async with pool.connection() as a, pool.connection() as b:
        async with a.transaction():  # send, between its checks and its commit
            await _check_sellable(a, await io_lines(a, line.io_id))
            assert await payments.card_for(a, m.advertiser.id)
            await b.execute("set lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                await slots.end_slot(b, m.owner.id, m.slot.id, AT)
            await b.rollback()
            await b.execute("set lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                await closing.remove_card(b, m.advertiser.id, PAY)
            await b.rollback()


async def test_a_page_slot_is_bookable_only_with_a_verified_public_site(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    at = datetime(2026, 11, 27, tzinfo=UTC)
    async with pool.connection() as conn:
        s = await make_slot(conn, m.owner, "Blog", sited=False)

        async def found() -> bool:
            offers = await find_slots(conn, m.advertiser.id, MON, "day", 1, at)
            return any(o.slot.id == s.id for o in offers)

        assert not await found()  # no site
        await site_on(conn, s, "localhost:8799")
        assert not await found()  # a test site only
        await site_on(conn, s, "a.example", verified=False)
        assert not await found()  # unverified
        await conn.execute("update sites set verified_at = now() where host = 'a.example'")
        assert await found()
        await conn.execute("update sites set removed_at = now() where host = 'a.example'")
        assert not await found()


@pytest.mark.parametrize("host", ["localhost", "localhost:8799", "app.localhost", "127.0.0.1:80",
                                  "127.9.9.9", "[::1]:3000", "[::1]", "example.com", "a.example",
                                  "localhost.example.com", "notlocalhost", "128.0.0.1",
                                  "[0:0:0:0:0:0:0:1]:3000", "[::0001]"])
async def test_the_sql_test_host_rule_agrees_with_is_test(
    pool: AsyncConnectionPool, host: str
) -> None:
    from promoreel.ios import TEST_HOST
    from promoreel.sites import SiteError, is_test, parse_host

    try:  # as stored
        host = parse_host(host)
    except SiteError:
        pass
    async with pool.connection() as conn:
        cur = await conn.execute("select %s ~ %s", (host, TEST_HOST))
        row = await cur.fetchone()
        assert row and row[0] == is_test(host)


async def test_a_page_slot_without_a_verified_site_is_not_sold(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await make_slot(conn, m.owner, "Blog", sited=False)
        await site_on(conn, s, "b.example", verified=False)
        with pytest.raises(IoError, match="isn't for sale"):
            await _sent(conn, m, [("day", MON, 1)], slot=s)
        await conn.execute("update sites set verified_at = now() where host = 'b.example'")
        line = await add_line(
            conn, m.advertiser.id, s.id, m.version, "day", MON, 1, None, False, AT
        )
        await conn.execute("update sites set removed_at = now() where host = 'b.example'")
        with pytest.raises(IoError, match="has no verified website"):
            await send(
                conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"}, AT, stripe=None
            )


async def test_accept_refuses_a_page_slot_that_lost_its_site(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        await conn.execute("update sites set removed_at = now() where org_id = %s", (m.owner.id,))
        with pytest.raises(IoError, match="has no verified website"):
            await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        cur = await conn.execute("select count(*) from io_days")
        row = await cur.fetchone()
        assert row and row[0] == 0
