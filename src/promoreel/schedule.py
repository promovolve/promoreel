"""An accepted line's schedule: which of the advertiser's ads play on each day it bought. A date's
set beats its weekday's, which beats the usual ad (the booking's creative); the ads of a set
take turns, the usual one first, then by name (`bookings.ads_today`). Only an advertiser the
owner pre-approved has one, or an organisation in its own slot. Takes `conn`, never commits."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import bookings, dayparts, variables
from promoreel.bookings import Offer, notify_slot, today_in
from promoreel.i18n import TemplateError
from promoreel.ios import Line


class ScheduleError(TemplateError):
    pass


@dataclass(frozen=True)
class Choice:
    version_id: UUID
    ad_id: UUID
    creative: str
    name: str  # the ad's


# the ads' colours in a schedule's calendar, as a playlist's are picked from
PALETTE = ("#e69500", "#2a9d8f", "#d1495b", "#8e7dbe", "#3d8bd9", "#6a994e", "#c97c5d", "#b5838d")


@dataclass(frozen=True)
class Schedule:
    usual: Choice
    allowed: bool  # pre-approved, or the organisation's own slot
    week: dict[int, tuple[Choice, ...]]  # 0 = Monday; each set in turn order, never empty
    dates: dict[date, tuple[Choice, ...]]
    stopped: dict[UUID, str]  # the ads the owner stopped: id -> name
    runs: list[date]  # the line's running days from today on

    def on(self, day: date) -> tuple[Choice, ...]:
        """What plays, in turns, on a day it runs."""
        if not self.allowed:
            return (self.usual,)
        return self.dates.get(day) or self.week.get(day.weekday()) or (self.usual,)

    @property
    def weekdays(self) -> list[int]:
        """The weekdays it still runs on."""
        return sorted({d.weekday() for d in self.runs})

    @property
    def weeks(self) -> list[list[date]]:
        """The calendar weeks it still runs in, each from Monday."""
        mondays = sorted({d - timedelta(d.weekday()) for d in self.runs})
        return [[m + timedelta(i) for i in range(7)] for m in mondays]

    @property
    def ads(self) -> list[Choice]:
        """Each version on it once, weekdays first, without the usual one."""
        found = [c for d in sorted(self.week) for c in self.week[d]]
        found += [c for d in sorted(self.dates) for c in self.dates[d]]
        return list({c.version_id: c for c in found if c != self.usual}.values())

    @property
    def colours(self) -> dict[UUID, str]:
        """A colour per ad on it (by ad, so an older version shares it), in name order; the
        usual ad has none."""
        mine = sorted({(c.name, c.ad_id) for c in self.ads if c.ad_id != self.usual.ad_id})
        return {a: PALETTE[n % len(PALETTE)] for n, (_, a) in enumerate(mine)}


@dataclass(frozen=True)
class _Booking:
    id: UUID
    slot_id: UUID
    integration_id: UUID | None
    advertiser_id: UUID
    owner_id: UUID
    active: bool
    last_day: date  # earlier than the line's once the operator ended it
    vars: dict[str, str]
    stopped: list[UUID]


async def _booking(conn: AsyncConnection, line: Line, lock: bool = False) -> _Booking | None:
    cur = await conn.execute(
        "select b.id, b.slot_id, s.integration_id, i.advertiser_id, i.owner_org_id,"
        " b.status = 'active', b.last_day, b.vars, b.stopped_ads"
        " from io_lines l join ios i on i.id = l.io_id join bookings b on b.id = l.booking_id"
        " join slots s on s.id = b.slot_id where l.id = %s" + (" for update of b" if lock else ""),
        (line.id,),
    )
    row = await cur.fetchone()
    return _Booking(*row) if row else None


async def _runs(conn: AsyncConnection, line: Line, b: _Booking, now: datetime) -> list[date]:
    first = max(line.first_day, today_in(line.timezone, now))
    if not b.active or b.last_day < first:
        return []
    days = await dayparts.days(conn, b.slot_id, first, b.last_day)
    return dayparts.running_days(days, line.daypart_id)


_CHOICE = "v.id, v.ad_id, v.creative, a.name"


async def load(conn: AsyncConnection, line: Line, now: datetime) -> Schedule | None:
    """None once the line has no day left to run, or before it is accepted."""
    b = await _booking(conn, line)
    runs = await _runs(conn, line, b, now) if b else []
    if not b or not runs:
        return None
    cur = await conn.execute(
        f"select x.weekday, x.day, {_CHOICE} from booking_ads x"
        " join ad_versions v on v.id = x.version_id join ads a on a.id = v.ad_id"
        " where x.booking_id = %s",
        (b.id,),
    )
    found: list[tuple[Any, ...]] = await cur.fetchall()
    cur = await conn.execute(
        f"select {_CHOICE} from ad_versions v join ads a on a.id = v.ad_id where v.id = %s",
        (line.version_id,),
    )
    row = await cur.fetchone()
    assert row
    usual = Choice(*row)
    week: dict[int, list[Choice]] = {}
    dates: dict[date, list[Choice]] = {}
    for wd, day, *c in found:
        (week.setdefault(wd, []) if wd is not None else dates.setdefault(day, [])).append(
            Choice(*c)
        )

    def turns(cs: list[Choice]) -> tuple[Choice, ...]:
        return tuple(sorted(cs, key=lambda c: (c != usual, c.name, c.version_id)))

    cur = await conn.execute(
        "select id, name from ads where id = any(%s) order by name", (b.stopped,)
    )
    return Schedule(
        usual,
        await allowed(conn, b.owner_id, b.advertiser_id),
        {wd: turns(cs) for wd, cs in week.items()},
        {day: turns(cs) for day, cs in dates.items()},
        dict(await cur.fetchall()),
        runs,
    )


async def allowed(conn: AsyncConnection, owner_id: UUID, advertiser_id: UUID) -> bool:
    """Whether the owner lets this advertiser schedule its own ads; its own slots always do."""
    cur = await conn.execute(
        "select 1 from preapprovals where owner_org_id = %s and advertiser_id = %s",
        (owner_id, advertiser_id),
    )
    return owner_id == advertiser_id or await cur.fetchone() is not None


async def allow(conn: AsyncConnection, owner_id: UUID, advertiser_id: UUID, on: bool) -> None:
    """Pre-approves the advertiser on every purchase between the two, or ends that: its schedules
    are kept, but only usual ads play until it is on again."""
    await conn.execute(
        "insert into preapprovals (owner_org_id, advertiser_id) values (%s, %s)"
        " on conflict do nothing"
        if on
        else "delete from preapprovals where owner_org_id = %s and advertiser_id = %s",
        (owner_id, advertiser_id),
    )
    cur = await conn.execute(
        "select distinct b.slot_id from bookings b join io_lines l on l.booking_id = b.id"
        " join ios i on i.id = l.io_id"
        " where i.owner_org_id = %s and i.advertiser_id = %s and b.status = 'active'",
        (owner_id, advertiser_id),
    )
    for (slot_id,) in await cur.fetchall():
        await notify_slot(conn, slot_id)


async def _editable(
    conn: AsyncConnection, advertiser_id: UUID, line: Line, now: datetime
) -> tuple[_Booking, list[date]]:
    """The line's booking, locked so that a stop can't pass a change, and the days left."""
    b = await _booking(conn, line, lock=True)
    if b is None or b.advertiser_id != advertiser_id:
        raise ScheduleError("No such IO.")
    if not await allowed(conn, b.owner_id, advertiser_id):
        raise ScheduleError("The owner hasn't let you schedule ads here.")
    cur = await conn.execute(
        "select 1 from orgs where id = %s and status = 'active'", (b.owner_id,)
    )
    if (
        await cur.fetchone() is None
    ):  # leaving or suspended, it signs in read-only: it can't stop one
        raise ScheduleError("The owner isn't taking changes now, so the schedule stays as it is.")
    return b, await _runs(conn, line, b, now)


async def _check(conn: AsyncConnection, line: Line, b: _Booking, version_id: UUID) -> None:
    """Refuses an ad that can't take the usual one's place on this line."""
    cur = await conn.execute(
        "select v.ad_id, a.name, v.creative, c.creative,"
        " round(coalesce((c.creative->>'duration')::float, 0))::int,"
        " (select round(coalesce((u.creative->>'duration')::float, 0))::int"
        "  from creatives u where u.sha256 = %s)"
        " from ad_versions v join ads a on a.id = v.ad_id"
        " join creatives c on c.sha256 = v.creative where v.id = %s and a.org_id = %s"
        " and a.hidden_at is null",
        (line.creative, version_id, b.advertiser_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise ScheduleError("Choose one of your ads.")
    if version_id == line.version_id:
        return
    ad_id, name, sha, creative, seconds, usual_seconds = row
    if ad_id in b.stopped:
        raise ScheduleError("The owner stopped {ad}.", ad=name)
    if seconds > usual_seconds:
        raise ScheduleError(
            "{ad} is longer than the usual ad ({s} s).", ad=name, s=usual_seconds
        )  # fmt: skip
    if missing := [n for n in variables.used(creative) if n not in b.vars]:
        raise ScheduleError(
            "{ad} uses values this IO doesn't have: {names}.", ad=name, names=", ".join(missing)
        )
    offer = None
    if line.offer_title:
        offer = Offer(line.offer_title, line.offer_code, line.coupon_days)
    await bookings.check_options(conn, b.integration_id, sha, offer, line.survey)


async def toggle(
    conn: AsyncConnection, advertiser_id: UUID, line: Line, when: int | date,
    version_id: UUID | None, now: datetime,
) -> None:  # fmt: skip
    """Adds an ad to the set of a weekday (`when` an int, 0 = Monday) or of one date, or takes
    it out if it is there; None empties the set (a date's then follows its weekday again, a
    weekday's plays the usual ad). On a date with no set of its own, a tap on one of its
    weekday's set (shown chosen) takes it out of a copy of that set; any other starts the date's
    own with it alone, as on a weekday. Only an ad going in is checked."""
    b, runs = await _editable(conn, advertiser_id, line, now)
    on = {d.weekday() for d in runs} if isinstance(when, int) else set(runs)
    if when not in on:
        raise ScheduleError("Choose a day this IO still runs on.")
    col = "weekday" if isinstance(when, int) else "day"
    where = f"booking_id = %s and {col} = %s"
    if version_id is None:
        await conn.execute(f"delete from booking_ads where {where}", (b.id, when))
        return await notify_slot(conn, b.slot_id)
    inherited = False
    if isinstance(when, date):  # one of its weekday's set out: the date starts from that set
        cur = await conn.execute(
            "insert into booking_ads (booking_id, day, version_id)"
            " select booking_id, %(day)s, version_id from booking_ads"
            " where booking_id = %(b)s and weekday = %(wd)s"
            " and not exists (select 1 from booking_ads"
            "  where booking_id = %(b)s and day = %(day)s)"
            " and exists (select 1 from booking_ads"
            "  where booking_id = %(b)s and weekday = %(wd)s and version_id = %(v)s)",
            {"day": when, "b": b.id, "wd": when.weekday(), "v": version_id},
        )
        inherited = cur.rowcount > 0
    cur = await conn.execute(
        f"delete from booking_ads where {where} and version_id = %s", (b.id, when, version_id)
    )
    if not cur.rowcount:
        await _check(conn, line, b, version_id)
        await conn.execute(
            f"insert into booking_ads (booking_id, {col}, version_id) values (%s, %s, %s)",
            (b.id, when, version_id),
        )
    elif inherited:  # its weekday's only ad taken out of this date: the usual one plays
        await conn.execute(
            "insert into booking_ads (booking_id, day, version_id) select %s, %s, %s"
            " where not exists (select 1 from booking_ads where booking_id = %s and day = %s)",
            (b.id, when, line.version_id, b.id, when),
        )
    await notify_slot(conn, b.slot_id)


async def stop(
    conn: AsyncConnection, owner_id: UUID, line: Line, ad_id: UUID, at: datetime
) -> None:
    """Takes an ad, whichever version, off the line's schedule and keeps it off, though the
    advertiser may have taken it off itself since the owner saw it."""
    b = await _booking(conn, line, lock=True)
    if b is None or b.owner_id != owner_id:
        raise ScheduleError("No such IO.")
    await conn.execute(
        "delete from booking_ads where booking_id = %s and version_id in"
        " (select id from ad_versions where ad_id = %s)",
        (b.id, ad_id),
    )
    await conn.execute(
        "update bookings set stopped_ads = stopped_ads || a.id, stopped_at = %s from ads a"
        " where bookings.id = %s and a.id = %s and a.org_id = %s and a.id <> all(stopped_ads)",
        (at, b.id, ad_id, b.advertiser_id),
    )
    await notify_slot(conn, b.slot_id)


async def stopped(
    conn: AsyncConnection, advertiser_id: UUID, now: datetime
) -> dict[UUID, tuple[list[str], datetime | None]]:
    """The advertiser's IOs still running with an ad the owner stopped: the ads' names, and when
    the last was stopped (None: a stop from before that was kept)."""
    cur = await conn.execute(
        "select i.id, array_agg(distinct a.name), max(b.stopped_at) from bookings b"
        " join io_lines l on l.booking_id = b.id join ios i on i.id = l.io_id"
        " join slots s on s.id = b.slot_id join ads a on a.id = any(b.stopped_ads)"
        " where i.advertiser_id = %s and b.status = 'active'"
        " and b.last_day >= (%s at time zone s.timezone)::date group by i.id",
        (advertiser_id, now),
    )
    return {io: (names, at) for io, names, at in await cur.fetchall()}


async def scans_by_ad(conn: AsyncConnection, booking_id: UUID) -> list[tuple[str, int]]:
    """The scans of each ad the booking showed a QR code of, whichever version: (name, scans), the
    usual ad first, then the most scanned."""
    cur = await conn.execute(
        "select x.name, count(s.id)::int from short_links l"
        " join bookings b on b.id = l.booking_id join io_lines n on n.booking_id = b.id"
        " join ios i on i.id = n.io_id join ad_versions u on u.id = n.version_id"
        " join lateral (select a.id, a.name from ad_versions v join ads a on a.id = v.ad_id"
        "  where v.creative = coalesce(l.creative, b.creative) and a.org_id = i.advertiser_id"
        "  order by a.id <> u.ad_id, a.name, a.id limit 1) x on true"
        " left join scans s on s.short_code = l.code where b.id = %s"
        " group by x.id, x.name, u.ad_id order by x.id <> u.ad_id, 2 desc, 1",
        (booking_id,),
    )
    return [(name, n) for name, n in await cur.fetchall()]
