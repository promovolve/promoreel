"""One IO for both sides: state and status chain line by line, money, results."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import accounts, dayparts, delivery, ios, reports, sales, schedule, settlement
from promoreel.bookings import today_in
from promoreel.ios import Io
from promoreel.schedule import Schedule


Side = Literal["advertiser", "owner", "operator"]
State = Literal[
    "pending", "scheduled", "on_air", "settling", "review", "settled", "withdrawn", "declined",
    "expired",
]  # fmt: skip

_RANK: dict[State, int] = {"scheduled": 0, "on_air": 1, "review": 2, "settling": 3, "settled": 4}
# review ranks before settling: it wins when lines disagree


@dataclass(frozen=True)
class Step:
    key: Literal["accepted", "on_air", "settled"]
    mark: Literal["done", "current", "next"]


def end_day(ln: ios.Line, cancelled_from: date | None) -> date:
    """A line's last day: a line cancelled from a day ends the day before (before its first
    day when cancelled whole)."""
    if cancelled_from is None:
        return ln.last_day
    return min(ln.last_day, cancelled_from - timedelta(days=1))


def line_state(
    ln: ios.Line,
    days: list[settlement.Day],
    review: set[date],
    today: date,
    cancelled_from: date | None,
) -> State:
    """`today` is the date in the line's time zone."""
    end = end_day(ln, cancelled_from)
    if end >= ln.first_day:  # not cancelled whole
        if today < ln.first_day:
            return "scheduled"
        if today <= end:
            return "on_air"
    waiting = {d.day for d in days if d.status == "waiting"}
    if waiting & review:
        return "review"
    return "settling" if waiting else "settled"


def io_state(io: ios.Io, lines: list[State]) -> State:
    if io.status in ("pending", "withdrawn", "declined", "expired"):
        return io.status
    assert io.status == "accepted" and lines
    return min(lines, key=_RANK.__getitem__)


async def line_state_of(conn: AsyncConnection, ln: ios.Line, now: datetime) -> State:
    """One line's state, loading its days, review dates and cancellation itself."""
    cur = await conn.execute(
        "select coalesce(l.cancelled_from, case when b.status = 'cancelled' then b.first_day end)"
        " from io_lines l left join bookings b on b.id = l.booking_id where l.id = %s",
        (ln.id,),
    )
    row = await cur.fetchone()
    assert row
    cur = await conn.execute(
        "select day, amount, fee, status, release_pct,"
        " review_at is not null and status = 'waiting' from io_days where line_id = %s",
        (ln.id,),
    )
    rows = await cur.fetchall()
    days = [settlement.Day(ln.id, d, a, f, st, pct) for d, a, f, st, pct, _ in rows]
    return line_state(ln, days, {r[0] for r in rows if r[5]}, today_in(ln.timezone, now), row[0])


async def state_of(conn: AsyncConnection, io: ios.Io, now: datetime) -> State:
    """The IO's state for the lists and the slot report; not for a draft (it has none)."""
    lines: list[State] = []
    if io.status == "accepted":
        # ponytail: N+1 (a few queries per line) per listed IO; batch when lists outgrow a page
        lines = [await line_state_of(conn, ln, now) for ln in await ios.io_lines(conn, io.id)]
    return io_state(io, lines)


def chain(state: State, own: bool) -> list[Step]:
    if state not in _RANK:
        return []
    at = _RANK[state]  # scheduled 0, on_air 1, then the settling states 2-3, settled 4
    steps: list[Step] = [Step("accepted", "done")]
    steps.append(Step("on_air", "next" if at == 0 else "current" if at == 1 else "done"))
    if not own:
        steps.append(Step("settled", "done" if at == 4 else "current" if at >= 2 else "next"))
    return steps


@dataclass(frozen=True)
class MoneyDay:
    line_id: UUID
    day: date
    amount: int
    fee: int
    status: str
    release_pct: int
    review: bool
    refund_pct: int | None  # None: no delivery_days row


@dataclass(frozen=True)
class AdvertiserMoney:
    held: int
    spent: int
    refunded: int
    refund_due: int
    refund_unknown: bool
    waiting: int
    review: int
    spent_days: int = 0  # settled days, for the page's 「{n}日」


@dataclass(frozen=True)
class OwnerMoney:
    received: int
    due: int
    due_review: int
    review_unknown: bool
    due_days: int = 0  # days not yet aired, for the page's 「{n}日」


async def money_days(conn: AsyncConnection, io_id: UUID) -> list[MoneyDay]:
    cur = await conn.execute(
        "select d.line_id, d.day, d.amount, d.fee, d.status, d.release_pct,"
        " d.review_at is not null and d.status = 'waiting', v.refund_pct"
        " from io_days d join io_lines l on l.id = d.line_id"
        " left join delivery_days v on v.line_id = d.line_id and v.day = d.day"
        " where l.io_id = %s order by d.day, d.line_id",
        (io_id,),
    )
    return [MoneyDay(*row) for row in await cur.fetchall()]


def advertiser_money(io: ios.Io, days: list[MoneyDay]) -> AdvertiserMoney:
    """`held` splits into waiting + review + spent + refunded; a review day's refund is its
    prefilled `refund_pct` (no measure: 0 and `refund_unknown`, its amount only in `review`)."""
    if io.status in ("withdrawn", "declined", "expired") and not days:  # never accepted
        return AdvertiserMoney(io.held, 0, io.held, 0, False, 0, 0)  # the hold came back whole
    if io.status == "pending":
        return AdvertiserMoney(io.held, 0, 0, 0, False, io.held, 0)
    spent = refunded = due = waiting = review = spent_days = 0
    unknown = False
    for d in days:
        if d.review:
            review += d.amount
            if d.refund_pct is None:
                unknown = True
            else:
                due += settlement.shares(d.amount, d.fee, d.refund_pct)[0]
        elif d.status == "waiting":
            waiting += d.amount
        else:
            back = settlement.shares(d.amount, d.fee, d.release_pct)[0]
            refunded += back
            spent += d.amount - back
            spent_days += d.amount > back
    return AdvertiserMoney(io.held, spent, refunded, due, unknown, waiting, review, spent_days)


def review_share(amount: int, fee: int, refund_pct: int | None) -> int | None:
    """The owner's part of a day under review after its prefilled refund; None (確認中, no
    amount) when the day is unmeasured or nothing would be left, never ¥0."""
    if refund_pct is None:
        return None
    return settlement.shares(amount, fee, refund_pct)[1] or None


def owner_money(days: list[MoneyDay]) -> OwnerMoney:
    received = due = due_review = due_days = 0
    unknown = False
    for d in days:
        if d.review:
            share = review_share(d.amount, d.fee, d.refund_pct)
            if share is None:
                unknown = True
            else:
                due_review += share
        elif d.status == "waiting":
            due += d.amount - d.fee
            due_days += 1
        else:
            received += settlement.shares(d.amount, d.fee, d.release_pct)[1]
    return OwnerMoney(received, due, due_review, unknown, due_days)


@dataclass(frozen=True)
class Delivery:
    ok: int
    measured: int
    review: int
    pct: int | None  # the one day's figure, when only one line-day was measured


def delivery_figure(reps: list[reports.LineReport]) -> Delivery:
    """Venue-screen line-days with something bought; the rest have nothing to measure."""
    rows = [d for r in reps for d in r.delivery if d.bought_s > 0]
    ok = sum(d.delivered_pct >= delivery.MATCH * 100 for d in rows)
    return Delivery(
        ok, len(rows), sum(d.under_review for d in rows),
        rows[0].delivered_pct if len(rows) == 1 else None,
    )  # fmt: skip


def cut_days(ln: ios.Line, d: dayparts.Days, decided_at: datetime) -> dict[date, int]:
    """Running days whose painted hours acceptance cut: the hours still bought (0: none)."""
    out: dict[date, int] = {}
    for day in dayparts.running_days(d, ln.daypart_id):
        painted = sorted(h for h, dp in d[day].items() if dp == ln.daypart_id)
        bought = delivery.bought_hours(day, ln.timezone, painted, decided_at)
        if len(bought) < len(painted):
            out[day] = len(bought)
    return out


@dataclass(frozen=True)
class Deal:
    io: Io
    side: Side
    own: bool
    advertiser: str
    owner: str
    lines: list[ios.Line]
    views: list[SimpleNamespace]
    states: list[State]
    state: State
    chain: list[Step]
    report: reports.IoReport
    delivery: Delivery
    cuts: dict[UUID, dict[date, int]]
    advertiser_money: AdvertiserMoney | None
    owner_money: OwnerMoney | None
    vars: list[ios.Var]
    schedules: dict[UUID, Schedule]  # by line, while an accepted line has days left
    by_ad: dict[UUID, list[tuple[str, int]]]  # by line: each ad's scans, when it showed several

    def span(self, state: State) -> tuple[date, date] | None:
        """The first and last day the lines in `state` air; None when none airs a day."""
        runs = [
            (ln.first_day, end)
            for ln, s, r in zip(self.lines, self.states, self.report.lines, strict=True)
            if s == state and (end := end_day(ln, r.cancelled_from)) >= ln.first_day
        ]
        return (min(a for a, _ in runs), max(b for _, b in runs)) if runs else None


async def deal(conn: AsyncConnection, io: Io, side: Side, now: datetime) -> Deal:
    own = io.advertiser_id == io.owner_org_id
    report = await reports.io_report(conn, io, now)
    lines = [r.line for r in report.lines]
    days = await money_days(conn, io.id)
    states: list[State] = [
        line_state(
            ln,
            [
                settlement.Day(
                    d.line_id, d.day, d.amount, d.fee, cast(Any, d.status), d.release_pct
                )
                for d in days if d.line_id == ln.id
            ],
            {d.day for d in days if d.line_id == ln.id and d.review},
            today_in(ln.timezone, now),
            rep.cancelled_from,
        )
        for ln, rep in zip(lines, report.lines, strict=True)
    ]  # fmt: skip
    state = io_state(io, states)
    names: list[str] = []
    for org in (io.advertiser_id, io.owner_org_id):
        names.append(await accounts.org_name(conn, org))
    cuts: dict[UUID, dict[date, int]] = {}
    if io.status == "accepted" and io.decided_at:  # a close also writes decided_at
        for ln in lines:
            d = await dayparts.days(conn, ln.slot_id, ln.first_day, ln.last_day)
            if cut := cut_days(ln, d, io.decided_at):
                cuts[ln.id] = cut
    schedules: dict[UUID, Schedule] = {}
    by_ad: dict[UUID, list[tuple[str, int]]] = {}
    for ln in lines if io.status == "accepted" else []:
        if s := await schedule.load(conn, ln, now):
            schedules[ln.id] = s
        if ln.booking_id and len(ads := await schedule.scans_by_ad(conn, ln.booking_id)) > 1:
            by_ad[ln.id] = ads
    return Deal(
        io, side, own, names[0], names[1], lines,
        [await line_view(conn, io, ln) for ln in lines], states, state, chain(state, own),
        report, delivery_figure(report.lines), cuts,
        advertiser_money(io, days) if side != "owner" and not own else None,
        owner_money(days) if side != "advertiser" and not own else None,
        await ios.io_vars(conn, io), schedules, by_ad,
    )  # fmt: skip


async def line_view(conn: Any, io: Io, ln: ios.Line) -> SimpleNamespace:
    """What one line occupies: its running days and hours, and the strip's Offerable-shaped
    `o` (None when its kind is archived), with how the others' sales and pending IOs meet it."""
    days = await dayparts.days(conn, ln.slot_id, ln.first_day, ln.last_day)
    qdays = dayparts.running_days(days, ln.daypart_id)
    v = SimpleNamespace(
        n=len(qdays), hours=sum(dayparts.day_hours(days, ln.daypart_id, qdays)), o=None,
        mine=set(qdays), positions=0, left=0, filled=[], clashes=[], least=None,
    )  # fmt: skip
    dp = next((d for d in await dayparts.live(conn, ln.slot_id) if d.id == ln.daypart_id), None)
    if dp is None or dp.positions is None or not qdays:  # archived or held
        return v
    counts = await sales.counts(conn, dp.id, qdays)
    me = 1 if io.status == "accepted" else 0  # an accepted IO is in `sold` itself
    others = {d: counts[d][0] - me for d in qdays}
    v.positions, v.least = dp.positions, dp.least_plays
    v.left = min(dp.positions - 1 - others[d] for d in qdays)
    v.filled = [d for d in qdays if others[d] + 1 >= dp.positions]
    v.o = SimpleNamespace(
        dates=[ln.first_day + timedelta(i) for i in range((ln.last_day - ln.first_day).days + 1)],
        days=days, daypart=replace(dp, closed=False), quote=SimpleNamespace(days=qdays),
        full=[d for d in qdays if others[d] >= dp.positions],
    )  # fmt: skip
    if io.status == "pending":
        for r in await sales.runs(conn, ln.slot_id, ln.first_day, ln.last_day):
            hit = [d for d in r.dates if d in v.filled]
            if r.status == "pending" and r.io_id != io.id and r.daypart.id == dp.id and hit:
                v.clashes.append((r.number, hit))
    return v


@dataclass(frozen=True)
class DealRow:
    io: Io
    advertiser: str
    owner: str
    slots: list[str]
    first: date
    last: date
    state: State
    settled: int  # days no longer waiting
    days: int
    own: bool


@dataclass(frozen=True)
class CancelRow:
    io: Io
    slot: str
    record: settlement.Cancelled


async def deal_rows(
    conn: AsyncConnection, now: datetime
) -> tuple[list[DealRow], list[DealRow], list[CancelRow]]:
    """The operator's list: (running or upcoming, ended, cancelled lines), newest first by first
    day. Ended holds the other accepted IOs and those withdrawn after acceptance."""
    cur = await conn.execute(
        "select i.id, b.name, r.name from ios i join orgs b on b.id = i.advertiser_id "
        "join orgs r on r.id = i.owner_org_id where i.status in ('accepted', 'withdrawn')"
    )
    running: list[DealRow] = []
    ended: list[DealRow] = []
    cancelled: list[CancelRow] = []
    # ponytail: N+1 per IO (as state_of); batch when the list outgrows a page
    for io_id, advertiser, owner in await cur.fetchall():
        io = await ios.sent_io(conn, io_id)
        assert io
        lines = await ios.io_lines(conn, io_id)
        for ln in lines:
            if rec := await settlement.cancelled(conn, ln.id):
                cancelled.append(CancelRow(io, ln.slot_name, rec))
        cur = await conn.execute(
            "select count(*) filter (where d.status <> 'waiting'), count(*) "
            "from io_days d join io_lines l on l.id = d.line_id where l.io_id = %s",
            (io_id,),
        )
        row = await cur.fetchone()
        assert row
        settled, days = row
        if io.status == "accepted":
            states: list[State] = [await line_state_of(conn, ln, now) for ln in lines]
            state = io_state(io, states)
            running_now = any(x in ("scheduled", "on_air") for x in states)
        elif io.status == "withdrawn" and days:
            state, running_now = "withdrawn", False
        else:
            continue
        slots = list(dict.fromkeys(ln.slot_name for ln in lines))
        d = DealRow(
            io, advertiser, owner, slots, min(ln.first_day for ln in lines),
            max(ln.last_day for ln in lines), state, settled, days,
            io.advertiser_id == io.owner_org_id,
        )  # fmt: skip
        (running if running_now else ended).append(d)
    for rows in (running, ended):
        rows.sort(key=lambda d: d.first, reverse=True)
    cancelled.sort(key=lambda c: c.record.first, reverse=True)
    return running, ended, cancelled
