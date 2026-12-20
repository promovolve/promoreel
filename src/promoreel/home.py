"""Home: what needs each side today, as counts that link into the page showing them. Every
figure comes from the function that page uses, so home agrees with it. Reads only."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from promoreel import (
    accounts, deal, earnings, ios, payments, reports, schedule, slots, wallet,
)  # fmt: skip
from promoreel.routes_money import op_counts

# (what, how many, where): `what` names the row in home.html
Row = tuple[str, int, str]


def _to(ids: list[UUID], one: str, many: str) -> str:
    """A row's link: the deal itself when the row is about one IO, else the list."""
    return f"{one}{ids[0]}" if len(set(ids)) == 1 else many


@dataclass(frozen=True)
class Running:
    """One IO not finished yet (waiting for an answer to settling), as its page sums it up."""

    io_id: UUID
    number: str
    name: str  # the IO's for its advertiser; the ad that plays for the owner
    other: str  # the org on the deal's other side
    href: str  # its deal; "" where this person can't open it
    video: str | None  # its first line's video (a /media/ path), for the poster
    state: deal.State
    first: date
    last: date
    n_days: dict[str, int]  # keys: waiting, review, settled
    screens: bool  # a venue-screen line: delivery is measured
    delivery: deal.Delivery
    money: tuple[int, int]  # advertiser: (held, spent); owner: (still to come, settled)


_DONE = ("settled", "withdrawn", "declined", "expired")


async def running(
    conn: AsyncConnection, org_id: UUID, side: Literal["advertiser", "owner"], now: datetime,
    admin: bool = True,
) -> list[Running]:
    """The side's IOs with another organisation, from sent to settled, newest sent first."""
    out: list[Running] = []
    # ponytail: an IO's whole report per row; batch when an org runs pages of IOs at once
    for io in await ios.org_ios(conn, org_id):
        mine = io.advertiser_id == org_id if side == "advertiser" else io.owner_org_id == org_id
        if not mine or io.advertiser_id == io.owner_org_id or io.status == "draft":
            continue
        state = await deal.state_of(conn, io, now)
        if state in _DONE:
            continue
        rep = await reports.io_report(conn, io, now)
        lines = [r.line for r in rep.lines]
        days = await deal.money_days(conn, io.id)
        n = {"waiting": 0, "review": 0, "settled": 0}
        for d in days:
            n["review" if d.review else "waiting" if d.status == "waiting" else "settled"] += 1
        if side == "advertiser":
            b = deal.advertiser_money(io, days)
            money, other, name, href = (b.held, b.spent), io.owner_org_id, io.name, "/ios/"
        else:
            r = deal.owner_money(days)
            money = (r.due + r.due_review, r.received)
            other, name = io.advertiser_id, lines[0].ad_name
            href = "/inbox/" if admin else ""
        other_name = await accounts.org_name(conn, other)
        cur2 = await conn.execute(
            "select video_url from creatives where sha256 = %s", (lines[0].creative,)
        )
        out.append(
            Running(
                io.id, io.number or "", name or io.number or "", other_name,
                f"{href}{io.id}" if href else "", (await cur2.fetchone() or [None])[0], state,
                min(ln.first_day for ln in lines), max(ln.last_day for ln in lines), n,
                any(ln.screens is not None for ln in lines), deal.delivery_figure(rep.lines),
                money,
            )
        )  # fmt: skip
    return out


async def earned_today(conn: AsyncConnection, org_id: UUID, now: datetime) -> tuple[int, int]:
    """(amount, fee) of the days airing today on the owner's slots, each in its slot's
    time zone: a day still to settle brings it the amount less the fee."""
    cur = await conn.execute(
        "select coalesce(sum(d.amount), 0)::int, coalesce(sum(d.fee), 0)::int"
        " from io_days d join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id"
        " join slots s on s.id = l.slot_id where i.owner_org_id = %s"
        " and i.advertiser_id <> i.owner_org_id and d.status = 'waiting'"
        " and d.day = (%s at time zone s.timezone)::date",
        (org_id, now),
    )
    amount, fee = await cur.fetchone() or (0, 0)
    return amount, fee


@dataclass(frozen=True)
class Owner:
    needs: list[Row]
    due: datetime | None  # the soonest answer deadline, in its first line's zone
    ios: list[Running]
    today: tuple[int, int]  # (amount, fee) of today's airing days
    money: earnings.Stages


@dataclass(frozen=True)
class Advertiser:
    needs: list[Row]
    ios: list[Running]  # newest sent first
    no_card: bool  # on a Promoreel that takes cards: sending needs one
    money: wallet.Stages
    started: int | None  # 0 until the first step makes its first IO, then None


async def owner_needs(
    conn: AsyncConnection, org_id: UUID, admin: bool, stripe: bool = False
) -> list[Row]:
    n = await ios.count_pending(conn, org_id)
    if not admin:
        return [("answer", n, "")]
    acct = await payments.owner_account(conn, org_id)
    setup: list[Row] = [("stripe", 1, "/payable")] if stripe and not (acct and acct[1]) else []
    pending = [
        i.id for i in await ios.org_ios(conn, org_id)
        if i.owner_org_id == org_id and i.status == "pending"
    ]  # fmt: skip
    link = _to(pending, "/inbox/", "/inbox") if n == len(pending) else "/inbox"
    return [("answer", n, link), *setup]


async def _sent_by(conn: AsyncConnection, org_id: UUID) -> list[ios.Io]:
    return [i for i in await ios.org_ios(conn, org_id) if i.advertiser_id == org_id]


async def advertiser_needs(conn: AsyncConnection, org_id: UUID, now: datetime) -> list[Row]:
    mine = await _sent_by(conn, org_id)
    week = now - timedelta(days=7)
    closed = [
        i for i in mine
        if i.status in ("declined", "expired") and i.decided_at and i.decided_at >= week
    ]  # fmt: skip
    drafts = [i.id for i in mine if i.status == "draft"]
    off = await schedule.stopped(conn, org_id, now)
    stopped = [io for io, (_, at) in off.items() if at and at >= week]
    return [
        ("drafts", len(drafts), _to(drafts, "/ios/", "/ios")),
        ("closed", len(closed), _to([i.id for i in closed], "/ios/", "/ios")),
        ("stopped", len(stopped), _to(stopped, "/ios/", "/ios")),
    ]


async def operator(conn: AsyncConnection) -> list[Row]:
    orgs, sides = await accounts.count_pending(conn)
    return [
        ("orgs", orgs, "/op/orgs"),
        ("sides", sides, "/op/orgs#sides"),
        ("slots", await slots.count_pending_slots(conn), "/op/slots"),
        ("review", await op_counts(conn), "/op/money/review"),
    ]


async def owner(
    conn: AsyncConnection, org_id: UUID, admin: bool, now: datetime, stripe: bool = False
) -> Owner:
    pending = [
        i for i in await ios.org_ios(conn, org_id)
        if i.owner_org_id == org_id and i.status == "pending" and i.expires_at
    ]  # fmt: skip
    due = None
    if pending:
        soon = min(pending, key=lambda i: i.expires_at or now)
        lines = await ios.io_lines(conn, soon.id)
        assert soon.expires_at
        due = soon.expires_at.astimezone(ZoneInfo(lines[0].timezone)) if lines else None
    return Owner(
        await owner_needs(conn, org_id, admin, stripe), due,
        await running(conn, org_id, "owner", now, admin), await earned_today(conn, org_id, now),
        await earnings.stages(conn, org_id),
    )  # fmt: skip


async def advertiser(
    conn: AsyncConnection, org_id: UUID, now: datetime, stripe: bool = False
) -> Advertiser:
    return Advertiser(
        await advertiser_needs(conn, org_id, now),
        await running(conn, org_id, "advertiser", now),
        stripe and await payments.card(conn, org_id) is None,
        wallet.stages(await wallet.by_io(conn, org_id, now)),
        None if await _sent_by(conn, org_id) else 0,
    )  # fmt: skip


async def needs(
    conn: AsyncConnection,
    side: str,
    org_id: UUID | None,
    admin: bool,
    now: datetime,
    stripe: bool = False,
) -> list[Row]:
    """Another side's "needs you" rows that have something in them."""
    if side == "operator":
        rows = await operator(conn)
    elif org_id is None:
        rows = []
    elif side == "owner":
        rows = await owner_needs(conn, org_id, admin, stripe)
    else:
        rows = await advertiser_needs(conn, org_id, now)
    return [r for r in rows if r[1]]
