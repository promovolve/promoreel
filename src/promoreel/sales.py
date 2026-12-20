"""What is sold, pending and free on a slot: per kind and day, the IOs behind it, the summary.
Functions take `conn` and never commit. Never imports `ios`."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import dayparts, settlement
from promoreel.dayparts import Daypart, running_days


@dataclass(frozen=True)
class Cell:
    day: date
    runs: bool  # the kind has hours that date
    positions: int
    sold: int  # active bookings covering the date
    pending: int  # lines of pending IOs covering the date

    @property
    def free(self) -> int:
        return max(self.positions - self.sold - self.pending, 0)

    @property
    def contested(self) -> int:
        return max(self.sold + self.pending - self.positions, 0)


@dataclass(frozen=True)
class KindRow:
    daypart: Daypart
    cells: list[Cell]


@dataclass(frozen=True)
class Run:
    io_id: UUID
    number: str
    status: Literal["pending", "accepted"]
    advertiser: str
    daypart: Daypart
    first: date
    last: date
    dates: list[date]
    hours: list[int]
    share: int
    expires_at: datetime | None


@dataclass(frozen=True)
class Summary:
    sold: int  # 枠日 sold (accepted) in the window
    total: int  # 枠日 on running days in the window
    upcoming: int  # the slot's whole これから stage
    pending: int  # pending IOs on this slot


async def counts(
    conn: AsyncConnection, daypart_id: UUID, dates: list[date]
) -> dict[date, tuple[int, int]]:
    """(sold, pending) per date: active bookings and pending IOs' lines of the daypart."""
    cur = await conn.execute(
        """select d,
              (select count(*) from bookings b where b.daypart_id = %(p)s
                   and b.status = 'active' and d between b.first_day and b.last_day),
              (select count(*) from io_lines l join ios i on i.id = l.io_id
                   where l.daypart_id = %(p)s and i.status = 'pending'
                   and d between l.first_day and l.last_day)
           from unnest(%(d)s::date[]) d""",
        {"p": daypart_id, "d": dates},
    )
    return {d: (int(s), int(p)) for d, s, p in await cur.fetchall()}


async def grid(conn: AsyncConnection, slot_id: UUID, first: date, n: int) -> list[KindRow]:
    dates = [first + timedelta(i) for i in range(n)]
    d = await dayparts.days(conn, slot_id, dates[0], dates[-1])
    rows: list[KindRow] = []
    for dp in await dayparts.live(conn, slot_id):
        runs = set(running_days(d, dp.id))
        c = await counts(conn, dp.id, dates)
        rows.append(KindRow(dp, [Cell(x, x in runs, dp.positions or 0, *c[x]) for x in dates]))
    return rows


async def line_shares(conn: AsyncConnection, io_id: UUID, fee_pct: int) -> dict[UUID, int]:
    """Each line's owner share: an accepted line's money as accept split it, else its amount
    split over its running days at `fee_pct`."""
    cur = await conn.execute(
        "select l.id, sum(d.amount - d.fee) from io_lines l join io_days d on d.line_id = l.id"
        " where l.io_id = %s group by l.id",
        (io_id,),
    )
    paid = dict(await cur.fetchall())
    cur = await conn.execute(
        "select id, slot_id, daypart_id, first_day, last_day, amount from io_lines"
        " where io_id = %s",
        (io_id,),
    )
    out: dict[UUID, int] = {}
    for id_, slot_id, daypart_id, first, last, amount in await cur.fetchall():
        if id_ in paid:
            out[id_] = int(paid[id_])
            continue
        d = await dayparts.days(conn, slot_id, first, last)
        n = len(running_days(d, daypart_id))  # as accept splits
        n = n or (last - first).days + 1  # its kind no longer runs
        out[id_] = sum(a - f for a, f in settlement.split(amount, fee_pct, n))
    return out


async def runs(conn: AsyncConnection, slot_id: UUID, first: date, last: date) -> list[Run]:
    """The pending and accepted IO lines on the slot touching first..last, soonest first."""
    cur = await conn.execute(
        """select l.id, i.id, i.number, i.status, o.name, l.daypart_id, l.first_day, l.last_day,
                  i.fee_pct, i.expires_at
           from io_lines l join ios i on i.id = l.io_id join orgs o on o.id = i.advertiser_id
           where l.slot_id = %s and i.status in ('pending', 'accepted')
             and l.last_day >= %s and l.first_day <= %s
           order by l.first_day, l.created_at""",
        (slot_id, first, last),
    )
    rows = await cur.fetchall()
    if not rows:
        return []
    kinds = {dp.id: dp for dp in await _kinds(conn, {r[5] for r in rows})}
    d = await dayparts.days(conn, slot_id, min(r[6] for r in rows), max(r[7] for r in rows))
    shares: dict[UUID, dict[UUID, int]] = {}
    out: list[Run] = []
    for line_id, io_id, number, status, advertiser, dp_id, lf, ll, fee_pct, expires in rows:
        if io_id not in shares:
            shares[io_id] = await line_shares(conn, io_id, fee_pct)
        dates = running_days({x: d[x] for x in d if lf <= x <= ll}, dp_id)
        out.append(
            Run(
                io_id,
                number,
                status,
                advertiser,
                kinds[dp_id],
                lf,
                ll,
                dates,
                dayparts.day_hours(d, dp_id, dates),
                shares[io_id][line_id],
                expires if status == "pending" else None,
            )
        )
    return out


async def _kinds(conn: AsyncConnection, ids: set[UUID]) -> list[Daypart]:
    cur = await conn.execute(
        f"select {dayparts._COLS} from dayparts where id = any(%s)",  # pyright: ignore[reportPrivateUsage]
        (list(ids),),
    )
    return [Daypart(*r) for r in await cur.fetchall()]


async def upcoming(conn: AsyncConnection, slot_id: UUID) -> int:
    """The slot's これから stage: amount less fee of io_days not yet decided or under review."""
    cur = await conn.execute(
        "select coalesce(sum(d.amount - d.fee), 0) from io_days d"
        " join io_lines l on l.id = d.line_id where l.slot_id = %s"
        " and d.status = 'waiting' and d.review_at is null",
        (slot_id,),
    )
    row = await cur.fetchone()
    assert row
    return int(row[0])


async def summary(conn: AsyncConnection, slot_id: UUID, today: date, n: int = 30) -> Summary:
    sold = total = 0
    for row in await grid(conn, slot_id, today, n):
        total += sum(x.positions for x in row.cells if x.runs)
        sold += sum(x.sold for x in row.cells if x.runs)
    cur = await conn.execute(
        "select count(*) from ios i where i.status = 'pending' and exists"
        " (select 1 from io_lines l where l.io_id = i.id and l.slot_id = %s)",
        (slot_id,),
    )
    row = await cur.fetchone()
    assert row
    return Summary(sold, total, await upcoming(conn, slot_id), int(row[0]))
