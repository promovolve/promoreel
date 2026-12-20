"""An owner's money in four stages, from io_days and Stripe's payouts as stored: これから
(waiting), 確認中 (waiting, under review), 精算済み (decided days) and 入金済み (what the sweep
paid out from its Stripe balance, after Stripe's card fees). A day under review counts its share
after the prefilled refund, as the IO page does (`deal.review_share`), and none while unmeasured
or nothing is left (確認中); with no day under review the first three add up to the owner's
share of its accepted days. A payout is an amount from the whole balance, never tied to days.
Functions take `conn` and never commit."""

from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import deal
from promoreel.settlement import shares

Stage = Literal["upcoming", "review", "settled"]


@dataclass(frozen=True)
class Stages:
    upcoming: int  # waiting, review_at null: amount - fee
    review: int  # waiting, review_at set: the share after the prefilled refund
    review_unknown: bool  # a review day with no share yet (確認中, no amount)
    settled: int  # decided days: the owner's share
    paid_out: int  # Stripe's payouts to the owner's bank
    last_paid: date | None  # the latest payout's arrival


@dataclass(frozen=True)
class DayMoney:
    day: date
    slot: str
    kind: str
    amount: int
    fee: int
    receives: int | None  # None: under review with no share yet (確認中)
    stage: Stage
    release_pct: int | None  # a part or released day's share back to the advertiser


@dataclass(frozen=True)
class IoMoney:
    io_id: UUID
    number: str
    advertiser: str
    slots: list[str]
    first: date
    last: date
    upcoming: int
    review: int
    settled: int
    review_unknown: bool
    n_upcoming: int
    n_review: int
    n_settled: int
    n_part: int
    days: list[DayMoney]


async def stages(conn: AsyncConnection, owner_org_id: UUID) -> Stages:
    rows = await by_io(conn, owner_org_id)
    cur = await conn.execute(
        "select coalesce(sum(amount), 0), max(arrival) from stripe_payouts"
        " where owner_org_id = %s",
        (owner_org_id,),
    )
    paid, last = await cur.fetchone() or (0, None)
    return Stages(
        sum(r.upcoming for r in rows), sum(r.review for r in rows),
        any(r.review_unknown for r in rows), sum(r.settled for r in rows), int(paid), last,
    )  # fmt: skip


async def payouts(conn: AsyncConnection, owner_org_id: UUID) -> list[tuple[int, date]]:
    """(amount, arrival) of each payout, newest first."""
    cur = await conn.execute(
        "select amount, coalesce(arrival, created_at::date) from stripe_payouts"
        " where owner_org_id = %s order by 2 desc, created_at desc",
        (owner_org_id,),
    )
    return [(int(a), d) for a, d in await cur.fetchall()]


def _day(
    day: date, slot: str, kind: str, amount: int, fee: int, status: str, pct: int, review: bool,
    refund: int | None,
) -> DayMoney:  # fmt: skip
    if status == "waiting" and review:
        share = deal.review_share(amount, fee, refund)
        return DayMoney(day, slot, kind, amount, fee, share, "review", None)
    if status == "waiting":
        return DayMoney(day, slot, kind, amount, fee, amount - fee, "upcoming", None)
    return DayMoney(
        day, slot, kind, amount, fee, shares(amount, fee, pct)[1], "settled", pct or None
    )


async def by_io(conn: AsyncConnection, owner_org_id: UUID) -> list[IoMoney]:
    """Every IO with days on this owner's slots (only an accepted IO has days), newest
    first."""
    cur = await conn.execute(
        "select i.id, i.number, o.name, d.day, s.name, k.name, d.amount, d.fee, d.status,"
        " d.release_pct, d.review_at is not null, m.refund_pct"
        " from io_days d join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id"
        " left join delivery_days m on m.line_id = d.line_id and m.day = d.day"
        " join orgs o on o.id = i.advertiser_id join slots s on s.id = l.slot_id"
        " join dayparts k on k.id = l.daypart_id"
        " where i.owner_org_id = %s"
        " order by i.decided_at desc nulls last, i.number desc, d.day, s.name",
        (owner_org_id,),
    )
    grouped: dict[UUID, tuple[str, str, list[DayMoney]]] = {}
    for io_id, number, advertiser, *rest in await cur.fetchall():
        grouped.setdefault(io_id, (number, advertiser, []))[2].append(_day(*rest))
    out: list[IoMoney] = []
    for io_id, (number, advertiser, days) in grouped.items():

        def total(stage: Stage, days: list[DayMoney] = days) -> int:
            return sum(d.receives or 0 for d in days if d.stage == stage)

        def n(stage: Stage, days: list[DayMoney] = days) -> int:
            return sum(d.stage == stage for d in days)

        out.append(
            IoMoney(
                io_id, number, advertiser, sorted({d.slot for d in days}),
                min(d.day for d in days), max(d.day for d in days),
                total("upcoming"), total("review"), total("settled"),
                any(d.receives is None for d in days),
                n("upcoming"), n("review"), n("settled"),
                sum(d.release_pct is not None and d.release_pct < 100 for d in days),
                days,
            )
        )  # fmt: skip
    return out
