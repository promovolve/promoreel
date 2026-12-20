from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, bookings, creatives, dayparts, ios
from promoreel.answers import answer_counts
from promoreel.bookings import Offer, ads_today
from promoreel.coupons import record_uses
from promoreel.ios import Io, accept, add_line, get_io, io_lines, send
from promoreel.plays import record_upload, record_views, record_web
from promoreel.reports import (
    DayDelivery,
    WebHour,
    WebTraffic,
    csv_bytes,
    io_report,
    slot_report,
    web_traffic,
)
from promoreel.integrations import Integration
from promoreel.scans import answer_scan, claim, scan, scan_counts, with_short_links
from promoreel.screens import Screen
from helpers import paired
from promoreel.slots import Slot
from helpers import as_screen, paint
from promoreel.settlement import cancel_from, pay_passed_days
from test_delivery import local
from test_ios import AT, MON, Market, kinds, make_slot, market
from test_ios import _sent  # pyright: ignore[reportPrivateUsage]
from test_plays import IP, ev
from test_scans import QR, code_of, qr_of, scan_id
from test_settlement import TOKYO, UP, _delivered, _line, _screen  # pyright: ignore
from fake_stripe import PAY

ORIGIN = "http://promoreel.test"
D0 = (datetime.now(UTC) - timedelta(days=40)).date()  # the campaign's first day, long past
CARD = {
    "id": "q",
    "orientation": "landscape",
    "content": {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"], "skip": "Skip"},
}


def noon(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 3, tzinfo=UTC)  # noon in Tokyo


async def survey_version(conn: AsyncConnection, m: Market) -> UUID:
    c: dict[str, Any] = {"layers": [QR, CARD]}
    cr = await creatives.store(
        conn, "https://v.example/a.mp4", "https://advertiser.example/", "{}", c
    )
    cur = await conn.execute("select ad_id from ad_versions where id = %s", (m.version,))
    row = await cur.fetchone()
    assert row
    cur = await conn.execute(
        "insert into ad_versions (ad_id, creative) values (%s, %s) "
        "on conflict (ad_id, creative) do update set creative = excluded.creative returning id",
        (row[0], cr.sha256),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def past_io(conn: AsyncConnection, m: Market, accepted: bool = True, first: date = D0) -> Io:
    """A member survey with an offer, `first` for 3 days, sent and accepted long ago."""
    v = await survey_version(conn, m)
    line = await add_line(
        conn, m.advertiser.id, m.slot.id, v, "day", first, 3, Offer("10% off", "POCKY10"), True,
        noon(D0 - timedelta(5)),
    )  # fmt: skip
    io = await send(
        conn,
        m.advertiser.id,
        line.io_id,
        "Winter",
        "PO-1",
        "",
        {},
        noon(D0 - timedelta(4)),
        stripe=PAY,
    )
    if accepted:
        io = await accept(conn, m.owner.id, io.id, {}, noon(D0 - timedelta(3)), stripe=PAY)
    return io


async def members(conn: AsyncConnection, m: Market, io: Io, yes: int, no: int, used: int) -> None:
    """Members answer (yes, then no); the first `used` of them use their coupon for 500."""
    assert m.slot.integration_id
    r = Integration(m.slot.integration_id, "Mart", "https://mart.example/scan")
    await as_screen(conn, m.slot.id)
    screen, _ = await paired(conn, m.slot.id, "Till")
    [ad] = await ads_today(conn, m.slot.id, D0)
    served = await with_short_links(conn, ad, ORIGIN, screen.id)
    code = code_of(qr_of(served)["click"]["url"])
    for n, choice in enumerate(["1"] * yes + ["2"] * no):
        at = noon(D0)
        location = await scan(conn, code, at)
        assert location
        sid = scan_id(location)
        await claim(conn, r.id, sid, f"m-{n}", at)
        got = await answer_scan(conn, r.id, sid, f"m-{n}", {"q": choice}, at)
        assert got.coupon
        if n < used:
            use = {"code": got.coupon.code, "at": at.isoformat(), "amount": 500}
            assert await record_uses(conn, r, [use], noon(D0 + timedelta(1))) == [
                (got.coupon.code, "counted")
            ]


async def test_counts_take_a_slot_or_bookings_not_both(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await members(conn, m, io, 1, 1, 1)
        by_slot = await scan_counts(conn, m.slot.id)
        ids = [c.booking for c in by_slot]
        assert len(ids) == 1 and by_slot[0].scans == 2
        assert await scan_counts(conn, bookings=ids) == by_slot
        assert await answer_counts(conn, bookings=ids) == await answer_counts(conn, m.slot.id)
        for bad in (
            lambda: scan_counts(conn),
            lambda: scan_counts(conn, m.slot.id, bookings=ids),
            lambda: answer_counts(conn),
            lambda: answer_counts(conn, m.slot.id, bookings=ids),
        ):
            with pytest.raises(ValueError):
                await bad()


async def test_io_report_per_line(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await members(conn, m, io, 6, 6, 12)
        report = await io_report(conn, io)
        [lr] = report.lines
        assert (lr.slot_name, lr.days, lr.cancelled_from) == ("Home · All day", 3, None)
        assert lr.scans
        assert (lr.scans.scans, lr.scans.members, lr.scans.used, lr.scans.amount) == (
            12, 12, 12, 6000,
        )  # fmt: skip
        assert lr.answers
        assert lr.answers.questions[0].used == [6, 6]
        assert (report.scans, report.used, report.till) == (12, 12, 6000)


async def test_a_line_reports_the_days_its_kind_runs(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)  # Mon–Fri
        io = await _sent(conn, m, [("day", MON + timedelta(3), 4)], daypart=rush.id)  # Thu–Sun
        [lr] = (await io_report(conn, io)).lines  # pending: no io_days yet
        assert (lr.slot_name, lr.days) == ("Home · Rush", 2)
        await conn.execute("update ios set held = 0 where id = %s", (io.id,))  # moves no money
        io = await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        [lr] = (await io_report(conn, io)).lines
        assert lr.days == 2
        io = await _sent(conn, m, [("day", MON + timedelta(10), 4)], daypart=rush.id)
        io = await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
        assert [lr.days for lr in (await io_report(conn, io)).lines] == [2]  # from its io_days


async def test_a_report_counts_the_sold_days_after_a_template_edit(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m)  # Mon–Fri
        io = await _sent(conn, m, [("day", MON + timedelta(3), 4)], daypart=rush.id)  # Thu–Sun
        await paint(conn, m.slot.id, {(0, 9): "Rush"})  # Rush now runs Mondays only
        [lr] = (await io_report(conn, io)).lines
        assert lr.days == 2  # Thu and Fri, as sold


async def _drop_all_day(conn: AsyncConnection, m: Market) -> None:
    """The shop adds Rush and removes All day, whose sales are over."""
    [all_day] = await dayparts.live(conn, m.slot.id)
    await dayparts.create(
        conn, m.owner.id, m.slot.id, dayparts.Terms("Rush", "#e06666", 1, 1000, None, None)
    )
    await dayparts.archive(conn, m.owner.id, all_day.id)


async def test_share_and_days_survive_an_archived_kind(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        paid = await past_io(conn, m)  # its money is in io_days
        pending = await past_io(conn, m, False, D0 + timedelta(10))  # no io_days
        before = (await ios.share(conn, paid), await ios.share(conn, pending))
        await _drop_all_day(conn, m)
        assert (await ios.share(conn, paid), await ios.share(conn, pending)) == before
        [lr] = (await io_report(conn, pending)).lines
        assert lr.days == 3  # its calendar days, as its kind no longer runs


async def test_use_by_choice_waits_for_k(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await members(conn, m, io, 4, 6, 10)  # four users of "Yes": under k = 5
        [lr] = (await io_report(conn, io)).lines
        assert lr.answers
        assert lr.answers.questions[0].used is None and lr.answers.final_day is None


async def test_use_by_choice_waits_until_final(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await members(conn, m, io, 6, 6, 12)
        await conn.execute("update bookings set first_day = current_date, last_day = current_date")
        [lr] = (await io_report(conn, io)).lines
        assert lr.answers and lr.answers.questions[0].used is None
        assert lr.answers.final_day == date.today() + timedelta(14 + 9)


async def test_a_withdrawn_or_cancelled_line_reports_what_it_had(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op2@example.com")
        io = await past_io(conn, m)
        await members(conn, m, io, 1, 1, 0)
        [line] = await io_lines(conn, io.id)
        await cancel_from(
            conn,
            line.id,
            first=D0 + timedelta(1),
            pct=100,
            reason="Oops",
            by=op,
            at=noon(D0),
            stripe=PAY,
        )
        [lr] = (await io_report(conn, io)).lines
        assert lr.cancelled_from == D0 + timedelta(1)
        assert lr.scans and lr.scans.scans == 2


async def test_a_booking_cancelled_whole_and_a_pending_io(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        [line] = await io_lines(conn, io.id)
        assert line.booking_id
        await bookings.cancel(conn, line.booking_id, from_io=True)
        [lr] = (await io_report(conn, io)).lines
        assert lr.cancelled_from == D0 and lr.scans and lr.scans.scans == 0
        pending = await past_io(conn, m, False, D0 + timedelta(10))
        [lr] = (await io_report(conn, pending)).lines
        assert (lr.scans, lr.answers, lr.cancelled_from) == (None, None, None)
        assert (await get_io(conn, m.advertiser.id, pending.id)) == pending


async def test_slot_report_earnings_by_day(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _line(conn, m)
        sha = await _sha(conn, m)
        await bookings.book(conn, m.slot.id, sha, date(2027, 1, 4), date(2027, 1, 4))
        slot = m.slot
        before = await slot_report(conn, slot)
        assert (before.money.received, before.money.due) == (0, 2400)
        assert {d.status for d in before.days} == {"waiting"}
        assert await pay_passed_days(conn, TOKYO + timedelta(days=3), stripe=PAY) == 3
        r = await slot_report(conn, slot, now=TOKYO + timedelta(days=3))
        assert [(d.day, d.amount, d.fee, d.share, d.status) for d in r.days] == [
            (date(2026, 12, 7) + timedelta(i), 1000, 200, 800, "paid") for i in range(3)
        ]
        assert (r.days[0].io_number, r.days[0].advertiser) == ("2026-0001", "Foods")
        assert (r.money.received, r.money.due) == (2400, 0)
        assert [(b.io_number, b.advertiser, b.state) for b in r.bookings] == [
            ("2026-0001", "Foods", "settled"),
            (None, None, None),
        ]


async def _sha(conn: AsyncConnection, m: Market) -> str:
    cur = await conn.execute("select creative from ad_versions where id = %s", (m.version,))
    row = await cur.fetchone()
    assert row
    return row[0]


def test_csv_has_a_bom_and_neutralises_formulas() -> None:
    b = csv_bytes(["名前", "n"], [["=SUM(A1)", 1], ["-5", 2], ["Foods", 3]])
    assert b.startswith(b"\xef\xbb\xbf")
    assert b.decode("utf-8-sig").splitlines() == ["名前,n", "'=SUM(A1),1", "'-5,2", "Foods,3"]


# --- delivery: venue-screen days from delivery_days, web views by bought hour ------------------

AFTER = local(MON + timedelta(2), 9)  # MON has passed in Tokyo
WEB_DAY = date(2026, 11, 23)  # a Monday, before conftest's FIXED clock
WEB_AFTER = local(WEB_DAY + timedelta(2), 9)  # WEB_DAY and the day after have passed in Tokyo
HONOLULU = ZoneInfo("Pacific/Honolulu")


async def io_of(conn: AsyncConnection, line: UUID) -> Io:
    cur = await conn.execute(
        "select i.advertiser_id, i.id from io_lines l join ios i on i.id = l.io_id"
        " where l.id = %s",
        (line,),
    )
    row = await cur.fetchone()
    assert row
    io = await get_io(conn, row[0], row[1])
    assert io
    return io


async def delivered_day(pool: AsyncConnectionPool) -> tuple[Market, UUID, UUID, Screen]:
    """A one-screen Evening line (17-18) on MON, delivered in full and paid by the sweep, with one
    event refused as outside its hours. Returns the market, line, booking and screen."""
    m, [line], [booking], screen = await _screen(pool)
    async with pool.connection() as conn:
        noon = ev(uuid4(), "impression", (UP - local(MON, 12)).total_seconds(), booking)
        got = await record_upload(conn, screen, IP, UP, [*_delivered(booking, 100), noon])
        assert got.rejected == {"outside_hours": 1}
        assert await pay_passed_days(conn, UP + timedelta(minutes=5), stripe=PAY) == 1
    return m, line, booking, screen


async def web_line(
    conn: AsyncConnection, m: Market, slot: Slot | None = None, day: date = WEB_DAY
) -> tuple[Io, UUID]:
    """A page line for `day`'s Evening (17-18) on `slot` (Home by default), accepted days before.
    Returns the IO and its booking."""
    slot = slot or m.slot
    kind = (await paint(conn, slot.id, {(day.weekday(), h): "Evening" for h in (17, 18)}))[
        "Evening"
    ]
    at = noon(day - timedelta(6))
    line = await add_line(
        conn, m.advertiser.id, slot.id, m.version, "day", day, 1, None, False, at, daypart_id=kind
    )
    io = await send(
        conn, m.advertiser.id, line.io_id, "Web", "PO-2", "", {"price": "¥198"}, at, stripe=PAY
    )
    io = await accept(
        conn, m.owner.id, io.id, {"price": "¥1"}, at + timedelta(hours=1), stripe=PAY
    )
    [ln] = await io_lines(conn, io.id)
    assert ln.booking_id
    return io, ln.booking_id


async def test_advertiser_report_shows_hours_plays_and_delivery(pool: AsyncConnectionPool) -> None:
    _, line, _, _ = await delivered_day(pool)
    async with pool.connection() as conn:
        [lr] = (await io_report(conn, await io_of(conn, line), now=AFTER)).lines
        # 2 hours on 1 screen bought, all on air, 50 loops each playing the ad
        assert lr.delivery == [DayDelivery(MON, 7200, 7200, 50, 50, 100, 1, 1, False, 0)]
        assert lr.web is None
        assert lr.plays_an_hour == 25  # 50 plays in 2 hours on air
        assert replace(lr, delivery=[]).plays_an_hour is None  # nothing measured yet


async def test_web_views_by_bought_hour_flag_a_zero(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io, booking = await web_line(conn, m)
        await record_views(conn, [(booking, local(WEB_DAY, 17, 5), None)] * 3)
        await record_web(conn, [(booking, uuid4(), "impression", local(WEB_DAY, 17, 5))])
        [lr] = (await io_report(conn, io, now=WEB_AFTER)).lines
        hours = [WebHour(WEB_DAY, 17, 3, 1), WebHour(WEB_DAY, 18, 0, 0)]  # 18:00 is the zero
        assert lr.web == WebTraffic(hours, 1, 2, 0)
        assert lr.delivery == []
        [b] = (await slot_report(conn, m.slot, now=WEB_AFTER)).bookings
        assert b.web == lr.web  # the owner sees the same hours
        # until the day has passed, none of it is counted
        [lr] = (await io_report(conn, io, now=local(WEB_DAY, 18, 30))).lines
        assert lr.web == WebTraffic([], 0, 0, 0)


async def test_views_outside_bought_hours_are_shown(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io, booking = await web_line(conn, m)
        at = [local(WEB_DAY, 16, 59), local(WEB_DAY, 17, 30), local(WEB_DAY, 19)]
        await record_views(
            conn, [(booking, t, None) for t in [*at, local(WEB_DAY + timedelta(1), 12)]]
        )
        [lr] = (await io_report(conn, io, now=WEB_AFTER)).lines
        hours = [WebHour(WEB_DAY, 17, 1, 0), WebHour(WEB_DAY, 18, 0, 0)]
        assert lr.web == WebTraffic(hours, 1, 2, 3)


async def test_web_hours_use_the_slots_timezone(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        far = await make_slot(conn, m.owner, "Far", "Pacific/Honolulu")
        io, booking = await web_line(conn, m, far)
        here = datetime(2026, 11, 23, 17, 30, tzinfo=HONOLULU)  # 24 Nov in Tokyo
        tokyo = local(WEB_DAY, 17, 30)  # 22 Nov, 22:30 in Honolulu
        await record_views(conn, [(booking, here, None), (booking, tokyo, None)])
        late = datetime(2026, 11, 23, 18, 10, tzinfo=HONOLULU)
        await record_web(conn, [(booking, uuid4(), "impression", late)])
        now = datetime(2026, 11, 25, 12, tzinfo=UTC)  # 25 Nov, 02:00 in Honolulu
        [lr] = (await io_report(conn, io, now=now)).lines
        hours = [WebHour(WEB_DAY, 17, 1, 0), WebHour(WEB_DAY, 18, 0, 1)]
        assert lr.web == WebTraffic(hours, 1, 2, 1)


async def test_late_plays_show_but_do_not_change_a_settled_day(pool: AsyncConnectionPool) -> None:
    _, line, booking, screen = await delivered_day(pool)
    async with pool.connection() as conn:
        io = await io_of(conn, line)
        [before] = (await io_report(conn, io, now=AFTER)).lines[0].delivery
        assert before.late_plays == 0
        late = UP + timedelta(hours=3)
        age = (late - local(MON, 17, 30)).total_seconds()
        batch = [ev(uuid4(), "impression", age, booking) for _ in range(3)]
        assert (await record_upload(conn, screen, IP, late, batch)).accepted == 3
        assert await pay_passed_days(conn, late + timedelta(hours=1), stripe=PAY) == 0
        [after] = (await io_report(conn, io, now=AFTER)).lines[0].delivery
        assert after == replace(before, late_plays=3)


async def test_web_traffic_follows_the_line_not_the_slots_type(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io, booking = await web_line(conn, m)
        await conn.execute("update slots set placement = 'screen' where id = %s", (m.slot.id,))
        await record_views(conn, [(booking, local(WEB_DAY, 17, 5), None)])
        await record_web(conn, [(booking, uuid4(), "impression", local(WEB_DAY, 17, 5))])
        [lr] = (await io_report(conn, io, now=WEB_AFTER)).lines
        hours = [WebHour(WEB_DAY, 17, 1, 1), WebHour(WEB_DAY, 18, 0, 0)]
        assert lr.web == WebTraffic(hours, 1, 2, 0)


async def test_a_screen_line_takes_no_web_plays_on_a_page_slot(pool: AsyncConnectionPool) -> None:
    m, _, [booking], _ = await _screen(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "update screens set removed_at = now() where slot_id = %s", (m.slot.id,)
        )
        await conn.execute("update slots set placement = 'page' where id = %s", (m.slot.id,))
        await record_web(conn, [(booking, uuid4(), "impression", local(MON, 17, 5))])
        cur = await conn.execute("select count(*) from plays")
        assert await cur.fetchone() == (0,)
        assert await web_traffic(conn, booking, UP) is None
