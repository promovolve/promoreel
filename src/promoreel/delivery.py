"""Verified delivery: what a booked venue-screen day actually aired. Functions take `conn` and
never commit."""

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import LiteralString, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from promoreel import dayparts

MATCH = Fraction(95, 100)


@dataclass(frozen=True)
class ScreenHour:
    screen_id: UUID
    hour: int
    on_air_s: int
    loops: int  # finished loops started in this hour
    plays: int  # of those, loops where the ad reached its end
    file_missed: int  # of those, loops with a file error and no complete play
    any_complete: int  # complete plays in this hour, in any loop


@dataclass(frozen=True)
class Measure:
    bought_s: int
    on_air_s: int
    loops: int
    plays: int
    file_missed: int
    delivered: Fraction
    credited: Fraction
    screens_delivered: int

    @property
    def pays(self) -> bool:
        return self.bought_s == 0 or self.delivered >= MATCH

    @property
    def refund_pct(self) -> int:
        return 0 if self.credited >= MATCH else 100 - int(self.credited * 100)


def measure(rows: list[ScreenHour], hours: list[int], screens: int) -> Measure:
    """Delivery = on-air share x plays per loop. Each hour counts the `screens` rows with most
    air. A loop missed on the advertiser's own file counts toward `credited` only."""
    chosen: list[ScreenHour] = []
    for h in hours:
        mine = sorted((r for r in rows if r.hour == h), key=lambda r: (-r.on_air_s, r.screen_id))
        chosen += mine[:screens]
    bought_s = len(hours) * 3600 * screens
    on_air = sum(r.on_air_s for r in chosen)
    loops = sum(r.loops for r in chosen)
    plays = sum(r.plays for r in chosen)
    missed = sum(r.file_missed for r in chosen)
    if not bought_s:
        return Measure(0, on_air, loops, plays, missed, Fraction(1), Fraction(1), 0)
    air = Fraction(on_air, bought_s)
    if loops:
        play, kept = Fraction(plays, loops), Fraction(min(loops, plays + missed), loops)
    else:
        play = kept = Fraction(int(any(r.any_complete for r in chosen)))
    return Measure(
        bought_s,
        on_air,
        loops,
        plays,
        missed,
        air * play,
        air * kept,
        min(screens, on_air * 100 // (len(hours) * 3600 * 95)),
    )


def bought_hours(day: date, tz: str, painted: list[int], accepted_at: datetime) -> list[int]:
    """Painted hours that start after acceptance and exist on that local day."""
    zone, out = ZoneInfo(tz), list[int]()
    for h in painted:
        start = datetime(day.year, day.month, day.day, h, tzinfo=zone).astimezone(UTC)
        if start >= accepted_at and start.astimezone(zone).hour == h:
            out.append(h)
    return out


# Per screen and local hour of the day, for every screen the slot ever had (a replacement counts):
# seconds on air, then finished loops started in that hour, with the loops where this booking's
# ad reached its end and those it missed only on a file error. Each loop counts once, however many
# plays it holds. Last, complete plays in that hour in any loop or none.
_ROWS = """
with mine as (select id from screens where slot_id = %(slot)s),
air as (
    select screen_id, hour, length(replace(seconds::text, '0', '')) n from screen_air
    where day = %(day)s and screen_id in (select id from mine)
),
loops as (
    select l.screen_id, l.hour, count(*) n,
        count(*) filter (where p.done) plays,
        count(*) filter (where p.file and not p.done) file_missed
    from play_loops l
    left join lateral (
        select bool_or(milestone = 5) done, bool_or(error = 'file') file from plays
        where loop_id = l.id and screen_id = l.screen_id and booking_id = %(booking)s
    ) p on true
    where l.day = %(day)s and l.finished and l.screen_id in (select id from mine)
    group by 1, 2
),
complete as (
    select screen_id, hour, count(*) n from plays
    where booking_id = %(booking)s and day = %(day)s and milestone = 5
        and screen_id in (select id from mine)
    group by 1, 2
)
select screen_id, hour, coalesce(a.n, 0), coalesce(l.n, 0), coalesce(l.plays, 0),
    coalesce(l.file_missed, 0), coalesce(c.n, 0)
from air a full join loops l using (screen_id, hour) full join complete c using (screen_id, hour)
where hour = any(%(hours)s)
order by hour, screen_id"""


async def rollup(conn: AsyncConnection, line_id: UUID, day: date) -> Measure:
    """Measures a venue-screen line's day from what its screens stored, and replaces the day's
    rows in `delivery_days` and `delivery_hours`."""
    cur = await conn.execute(
        "select l.slot_id, l.daypart_id, l.booking_id, l.screens, i.decided_at, s.timezone"
        " from io_lines l join ios i on i.id = l.io_id join slots s on s.id = l.slot_id"
        " where l.id = %s",
        (line_id,),
    )
    row = await cur.fetchone()
    assert row and row[2] and row[3] and row[4], "an accepted venue-screen line"
    slot, daypart, booking, screens, accepted_at, tz = row
    hours_of = (await dayparts.days(conn, slot, day, day))[day]
    painted = sorted(h for h, dp in hours_of.items() if dp == daypart)
    hours = bought_hours(day, tz, painted, accepted_at)
    cur = await conn.execute(_ROWS, {"slot": slot, "booking": booking, "day": day, "hours": hours})
    rows = [ScreenHour(*r) for r in await cur.fetchall()]
    m = measure(rows, hours, screens)
    await conn.execute(
        "delete from delivery_hours where line_id = %s and day = %s", (line_id, day)
    )
    async with conn.cursor() as c:
        await c.executemany(
            "insert into delivery_hours (line_id, day, hour, screen_id, on_air_s, loops, plays,"
            " file_missed) values (%s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (line_id, day, r.hour, r.screen_id, r.on_air_s, r.loops, r.plays, r.file_missed)
                for r in rows
            ],
        )
    await conn.execute(
        "insert into delivery_days (line_id, day, bought_s, on_air_s, loops, plays, file_missed,"
        " delivered_pct, refund_pct, screens_delivered)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (line_id, day) do update set"
        " bought_s = excluded.bought_s, on_air_s = excluded.on_air_s, loops = excluded.loops,"
        " plays = excluded.plays, file_missed = excluded.file_missed,"
        " delivered_pct = excluded.delivered_pct, refund_pct = excluded.refund_pct,"
        " screens_delivered = excluded.screens_delivered",
        (line_id, day, m.bought_s, m.on_air_s, m.loops, m.plays, m.file_missed,
         math.floor(m.delivered * 100), m.refund_pct, m.screens_delivered),
    )  # fmt: skip
    return m


@dataclass(frozen=True)
class ReviewDay:
    line_id: UUID
    day: date
    io_number: str
    advertiser: str
    owner: str
    slot: str
    kind: str
    amount: int
    bought_s: int
    on_air_s: int
    loops: int
    plays: int
    file_missed: int
    delivered_pct: int
    refund_pct: int
    errors: dict[str, int]  # this day's plays of the line's booking, by error reason
    fee: int = 0
    measured: bool = True  # false: the sweep could not measure the day; the operator decides


async def review_days(conn: AsyncConnection) -> list[ReviewDay]:
    """Venue-screen days waiting for the operator, oldest first. A day with no measurement shows
    zeros and prefills no refund."""
    cur = await conn.execute(
        "select d.line_id, d.day, i.number, b.name, r.name, s.name, l.kind, d.amount,"
        " coalesce(m.bought_s, 0), coalesce(m.on_air_s, 0), coalesce(m.loops, 0),"
        " coalesce(m.plays, 0), coalesce(m.file_missed, 0), coalesce(m.delivered_pct, 0),"
        " coalesce(m.refund_pct, 0), d.fee, m.line_id is not null,"
        " (select coalesce(jsonb_object_agg(error, n), '{}') from ("
        "   select p.error, count(*) n from plays p where p.booking_id = l.booking_id"
        "   and p.day = d.day and p.error is not null group by p.error) e)"
        " from io_days d join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id"
        " join orgs b on b.id = i.advertiser_id join orgs r on r.id = i.owner_org_id"
        " join slots s on s.id = l.slot_id"
        " left join delivery_days m on m.line_id = d.line_id and m.day = d.day"
        " where d.status = 'waiting' and d.review_at is not null"
        " and l.screens is not null"  # the line's type, never the slot's current one
        " order by d.day, d.review_at, d.line_id"
    )
    return [
        ReviewDay(*row[:15], errors=row[17], fee=row[15], measured=row[16])
        for row in await cur.fetchall()
    ]


RETAIN = timedelta(days=90)

# The slot and local day of each row, and whether that day is still open (`w`) or when it last
# settled (`dec`). No io_days row (own content, a day never sold) leaves `sd` null. A day with no
# waiting line and no `decided_at` (cancelled) is kept, deliberately: `dec < ...` is then null.
# The first `where` term is an index prefilter: nothing qualifies before 88 days ago by the UTC
# date, whatever the slot's timezone (a local date is at most a day ahead), so it only narrows.
_GONE = """
select x.id from {table} x
{join}
join slots s on s.id = {slot}
left join (
    select l.slot_id, d.day, bool_or(d.status = 'waiting') w, max(d.decided_at) dec
    from io_days d join io_lines l on l.id = d.line_id group by 1, 2
) sd on sd.slot_id = s.id and sd.day = x.day
where x.day < (%(at)s at time zone 'UTC')::date - %(n)s + 2
    and case when sd.slot_id is null then x.day < (%(at)s at time zone s.timezone)::date - %(n)s
    else not sd.w and sd.dec < %(at)s - make_interval(days => %(n)s) end"""


async def purge(conn: AsyncConnection, at: datetime) -> int:
    """Deletes raw plays and loops 90 days after their day settled (or, with nothing sold, 90
    days after the day), and old refused addresses. A day still waiting keeps everything; the
    totals (`screen_air`, `delivery_*`, `play_rejects`) stay. Returns the plays and loops
    deleted."""
    args = {"at": at, "n": RETAIN.days}
    gone = {
        "plays": _GONE.format(
            table="plays",
            join="left join bookings b on b.id = x.booking_id"
            " left join screens sc on sc.id = x.screen_id",
            slot="coalesce(b.slot_id, sc.slot_id)",
        ),
        "play_loops": _GONE.format(
            table="play_loops", join="join screens sc on sc.id = x.screen_id", slot="sc.slot_id"
        ),
    }
    total = 0
    # ponytail: one unbatched delete per table per sweep; ctid/limit batches if it grows large.
    for table, sql in gone.items():
        cur = await conn.execute(
            cast(LiteralString, f"delete from {table} where id in ({sql})"), args
        )
        total += cur.rowcount
    await conn.execute("delete from screen_refused where last_at < %s", (at - RETAIN,))
    return total
