"""What a campaign did, per IO for the advertiser and per slot for the owner, from the scan and
answer counts and the IO's days; and the CSV the reports download as. Read-only."""

import csv
from io import StringIO
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from promoreel.answers import AnswerCount, answer_counts
from promoreel import dayparts
from promoreel.dayparts import running_days
from promoreel.delivery import bought_hours
from promoreel.ios import Io, Line, io_lines
from promoreel.scans import ScanCount, scan_counts
from promoreel.settlement import shares
from promoreel.slots import Slot

if TYPE_CHECKING:
    from promoreel.deal import OwnerMoney


@dataclass(frozen=True)
class DayDelivery:
    day: date
    bought_s: int
    on_air_s: int
    plays: int
    loops: int
    delivered_pct: int
    screens_delivered: int
    screens: int
    under_review: bool
    late_plays: int  # received after a settled day was decided; shown, never counted


@dataclass(frozen=True)
class WebHour:
    day: date
    hour: int
    views: int
    impressions: int


@dataclass(frozen=True)
class WebTraffic:
    hours: list[WebHour]  # every bought hour, zeros included
    hours_with_traffic: int
    bought_hours: int
    outside_hours: int  # views outside every bought hour


@dataclass(frozen=True)
class ScreenDay:  # the owner's report only
    day: date
    screen: str
    on_air_s: int
    plays: int
    loops: int
    rejected: dict[str, int]
    last_ip: str | None


# A venue-screen line's measured days, and its days under review even if unmeasured. An own line
# has measured days and no io_days.
_DELIVERY = (
    "select coalesce(m.day, d.day) x, coalesce(m.bought_s, 0), coalesce(m.on_air_s, 0),"
    " coalesce(m.plays, 0), coalesce(m.loops, 0), coalesce(m.delivered_pct, 0),"
    " coalesce(m.screens_delivered, 0), coalesce(l.screens, 0),"
    " coalesce(d.status = 'waiting' and d.review_at is not null, false),"
    " case when d.decided_at is null then 0 else (select count(*)::int from plays p"
    "   where p.booking_id = l.booking_id and p.day = d.day and p.received_at > d.decided_at) end"
    " from (select * from delivery_days where line_id = %(line)s) m"
    " full join (select * from io_days where line_id = %(line)s) d on d.day = m.day"
    " join io_lines l on l.id = %(line)s"
    " where m.line_id is not null or (d.status = 'waiting' and d.review_at is not null)"
    " order by x"
)


async def web_traffic(conn: AsyncConnection, booking: UUID, now: datetime) -> WebTraffic | None:
    """A page booking's 2-second views and impressions per bought hour of the days that have
    passed, in the slot's timezone; None for a venue-screen booking. Shown only, never paid on."""
    # a line's type is fixed at send (`screens`); a booking with no line follows its slot
    cur = await conn.execute(
        "select s.id, s.timezone, b.daypart_id, b.first_day, b.last_day, b.status = 'active',"
        " coalesce(i.decided_at, b.created_at) from bookings b join slots s on s.id = b.slot_id"
        " left join io_lines l on l.booking_id = b.id left join ios i on i.id = l.io_id"
        " where b.id = %s"
        " and case when l.id is null then s.placement = 'page' else l.screens is null end",
        (booking,),
    )
    row = await cur.fetchone()
    if not row:
        return None
    slot, tz, daypart, first, last, active, accepted_at = row
    today = now.astimezone(ZoneInfo(tz)).date()
    end = min(last, today - timedelta(1))
    w = await dayparts.days(conn, slot, first, end) if active and first <= end else {}
    days = running_days(w, daypart)
    bought: list[tuple[date, int]] = []
    for d in days:
        painted = sorted(h for h, dp in w[d].items() if dp == daypart)
        bought += [(d, h) for h in bought_hours(d, tz, painted, accepted_at)]
    cur = await conn.execute(
        "select (at at time zone %(tz)s)::date, extract(hour from at at time zone %(tz)s)::int,"
        " count(*)::int from views where booking_id = %(b)s group by 1, 2",
        {"tz": tz, "b": booking},
    )
    views = {(d, h): n for d, h, n in await cur.fetchall()}
    cur = await conn.execute(
        "select day, hour, count(*)::int from plays where booking_id = %s and screen_id is null"
        " and milestone >= 1 group by 1, 2",
        (booking,),
    )
    shown = {(d, h): n for d, h, n in await cur.fetchall()}
    hours = [WebHour(d, h, views.get((d, h), 0), shown.get((d, h), 0)) for d, h in bought]
    in_hours = set(bought)
    outside = sum(n for (d, h), n in views.items() if d < today and (d, h) not in in_hours)
    return WebTraffic(hours, sum(1 for x in hours if x.views), len(hours), outside)


@dataclass(frozen=True)
class LineReport:
    line: Line
    slot_name: str  # with the daypart's name: "Home · All day"
    days: int  # its settlement days, or the days its kind runs in its range if it has none
    cancelled_from: (
        date | None
    )  # io_lines.cancelled_from, or the booking's first day if cancelled whole
    cancel_reason: str  # the operator's, as both sides see it; "" if none was stored
    scans: ScanCount | None  # None: the line never had a booking
    answers: AnswerCount | None
    delivery: list[DayDelivery]  # venue-screen lines; never a screen's rows or address
    web: WebTraffic | None  # page lines with a booking

    @property
    def plays_an_hour(self) -> int | None:
        """Plays per screen-hour on air over its measured days; None before any."""
        on_air = sum(d.on_air_s for d in self.delivery)
        return round(sum(d.plays for d in self.delivery) * 3600 / on_air) if on_air else None


@dataclass(frozen=True)
class IoReport:
    io: Io
    lines: list[LineReport]
    scans: int
    used: int  # totals over lines; members are per booking, never totalled
    till: int | None  # the lines' till amounts together; None if none was reported


async def io_report(conn: AsyncConnection, io: Io, now: datetime | None = None) -> IoReport:
    now = now or datetime.now(UTC)
    lines = await io_lines(conn, io.id)
    ids = [ln.booking_id for ln in lines if ln.booking_id]
    scans = {c.booking: c for c in await scan_counts(conn, bookings=ids)}
    answers = {a.booking: a for a in await answer_counts(conn, bookings=ids)}
    cur = await conn.execute(
        "select l.id, l.cancelled_from, case when b.status = 'cancelled' then b.first_day end,"
        " (select count(*) from io_days d where d.line_id = l.id), l.cancel_reason "
        "from io_lines l left join bookings b on b.id = l.booking_id where l.io_id = %s",
        (io.id,),
    )
    rows = await cur.fetchall()
    cancelled = {id: c or whole for id, c, whole, _, _ in rows}
    paid = {id: n for id, _, _, n, _ in rows}  # 0 until accepted, or for an IO that moved no money
    reason = {id: r for id, *_, r in rows}
    for ln in lines:
        if not paid[ln.id]:  # the days it runs, as accept would split them
            w = await dayparts.days(conn, ln.slot_id, ln.first_day, ln.last_day)
            n = len(running_days(w, ln.daypart_id))
            paid[ln.id] = n or (ln.last_day - ln.first_day).days + 1  # its kind no longer runs
    reports: list[LineReport] = []
    for ln in lines:
        cur = await conn.execute(_DELIVERY, {"line": ln.id})
        reports.append(
            LineReport(
                ln,
                f"{ln.slot_name} · {ln.daypart_name}",
                paid[ln.id],
                cancelled.get(ln.id),
                reason[ln.id],
                scans.get(ln.booking_id) if ln.booking_id else None,
                answers.get(ln.booking_id) if ln.booking_id else None,
                [DayDelivery(*r) for r in await cur.fetchall()],
                await web_traffic(conn, ln.booking_id, now) if ln.booking_id else None,
            )
        )
    amounts = [r.scans.amount for r in reports if r.scans and r.scans.amount is not None]
    till = sum(amounts) if amounts else None
    return IoReport(
        io,
        reports,
        sum(r.scans.scans for r in reports if r.scans),
        sum(r.scans.used for r in reports if r.scans),
        till,
    )


@dataclass(frozen=True)
class DayEarning:
    day: date
    io_number: str
    advertiser: str
    amount: int
    fee: int
    share: int | None  # the owner's part (settlement.shares); a waiting day shows amount - fee,
    # a review day its part after the prefilled refund (None: unmeasured or nothing left)
    status: str  # io_days.status
    under_review: bool
    delivered_pct: int | None  # a measured venue-screen day
    release_pct: int  # a part or released day's share back to the advertiser


@dataclass(frozen=True)
class SlotBooking:
    count: ScanCount
    io_number: str | None  # None, with advertiser, io_id and state, for an operator (CLI) booking
    advertiser: str | None
    io_id: UUID | None
    state: str | None  # deal.State of the booking's line (its IO's status once not accepted)
    web: WebTraffic | None


@dataclass(frozen=True)
class SlotReport:
    slot: Slot
    bookings: list[SlotBooking]
    days: list[DayEarning]  # oldest first
    money: "OwnerMoney"  # the slot's days in the stages of Earnings
    screens: list[ScreenDay]  # oldest first


# Per screen and day: air and loops are the screen's, the same for every line, so each hour takes
# them once; plays add up over the slot's lines. A screen-day with only refused events shows too.
_SCREENS = """
with h as (
    select h.screen_id, h.day, h.hour, max(h.on_air_s) a, max(h.loops) l, sum(h.plays) p
    from delivery_hours h join io_lines l on l.id = h.line_id where l.slot_id = %(slot)s
    group by 1, 2, 3
),
d as (select screen_id, day, sum(a)::int a, sum(l)::int l, sum(p)::int p from h group by 1, 2),
r as (
    select r.screen_id, r.day, jsonb_object_agg(r.reason, r.n) j
    from play_rejects r join screens s on s.id = r.screen_id where s.slot_id = %(slot)s
    group by 1, 2
)
select day, coalesce(nullif(s.name, ''), left(s.id::text, 8)), coalesce(d.a, 0), coalesce(d.p, 0),
    coalesce(d.l, 0), coalesce(r.j, '{}'), host(s.last_ip)
from d full join r using (screen_id, day) join screens s on s.id = screen_id
order by day, 2"""


async def slot_report(
    conn: AsyncConnection, slot: Slot, now: datetime | None = None
) -> SlotReport:
    from promoreel import deal  # deal imports this module

    now = now or datetime.now(UTC)
    cur = await conn.execute(
        "select b.id, i.number, o.name, i.id, i.status, l.id from bookings b "
        "left join io_lines l on l.booking_id = b.id left join ios i on i.id = l.io_id "
        "left join orgs o on o.id = i.advertiser_id where b.slot_id = %s",
        (slot.id,),
    )
    of = {row[0]: row[1:] for row in await cur.fetchall()}
    counts = await scan_counts(conn, slot.id)
    bookings: list[SlotBooking] = []
    for c in counts:
        number, advertiser, io_id, io_status, line_id = of[c.booking]
        state: str | None = None
        if io_id:
            # ponytail: N+1, one line_state_of per booking; batch when slots hold many bookings
            ln = next(x for x in await io_lines(conn, io_id) if x.id == line_id)
            state = (
                await deal.line_state_of(conn, ln, now) if io_status == "accepted" else io_status
            )
        bookings.append(
            SlotBooking(
                c, number, advertiser, io_id, state, await web_traffic(conn, c.booking, now)
            )
        )
    cur = await conn.execute(
        "select d.line_id, d.day, i.number, o.name, d.amount, d.fee, d.release_pct, d.status, "
        "d.status = 'waiting' and d.review_at is not null, m.delivered_pct, m.refund_pct "
        "from io_days d join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id "
        "join orgs o on o.id = i.advertiser_id "
        "left join delivery_days m on m.line_id = d.line_id and m.day = d.day "
        "where l.slot_id = %s order by d.day, i.number, d.line_id",
        (slot.id,),
    )
    days: list[DayEarning] = []
    money: list[deal.MoneyDay] = []
    for (
        line,
        day,
        number,
        advertiser,
        amount,
        fee,
        pct,
        status,
        review,
        delivered,
        refund,
    ) in await cur.fetchall():
        if review:  # a review day shows what the owner gets after the prefilled refund
            share = deal.review_share(amount, fee, refund)
        else:
            share = shares(amount, fee, pct)[1]
        days.append(
            DayEarning(day, number, advertiser, amount, fee, share, status, review, delivered, pct)
        )
        money.append(deal.MoneyDay(line, day, amount, fee, status, pct, review, refund))
    cur = await conn.execute(_SCREENS, {"slot": slot.id})
    return SlotReport(
        slot,
        bookings,
        days,
        deal.owner_money(money),
        [ScreenDay(*r) for r in await cur.fetchall()],
    )


def csv_bytes(header: Sequence[str], rows: Iterable[Sequence[object]]) -> bytes:
    """UTF-8 with a BOM (Excel) and CRLF; a text cell a spreadsheet would run as a formula gets a
    leading '. Numbers are left alone."""

    def cell(v: object) -> object:
        return (
            "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v
        )

    out = StringIO(newline="")
    w = csv.writer(out)
    w.writerow(header)
    w.writerows([cell(v) for v in row] for row in rows)
    return b"\xef\xbb\xbf" + out.getvalue().encode()
