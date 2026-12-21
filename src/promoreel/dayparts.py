"""A slot's dayparts ("kinds" in the UI): what it sells, each with positions and prices, painted
on one repeating week of hour cells in the slot's local time. Functions take `conn`, never
commit."""

import re
from dataclasses import astuple, dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import bookings
from promoreel.i18n import TemplateError
from promoreel.loop import build_loop, loop_length
from promoreel.money import parse_amount
from promoreel.slots import parse_advertisers
from promoreel.slots import _COLS as _SLOT_COLS  # pyright: ignore[reportPrivateUsage]
from promoreel.slots import NEED_PRICE, PLACEMENTS, Slot, SlotError


class DaypartError(TemplateError):
    """User-facing: an English template and its values (see TemplateError)."""


AD_SECONDS = 30  # a place's longest (ads.freeze refuses more): what the least plays rest on


def least_plays(loop: int) -> int:
    """Plays an hour each ad gets at the least, once a loop of so many places: every place filled,
    everything its longest."""
    return 3600 // (AD_SECONDS * loop)


@dataclass(frozen=True)
class SoldOut:
    """A screen's loop with every advertiser in it, as an owner setting it up sees it."""

    ads: int
    row: list[bool]  # each place in order: whether it is the owner's
    seconds: int  # the whole loop, at the longest
    gap: int  # seconds from one of the owner's to the next, at the longest
    share: int  # percent of the places that are the owner's
    least: int  # plays an hour of each ad


def sold_out(positions: object, every: int) -> SoldOut | None:
    """None while the advertisers are blank or not a number that fits."""
    try:
        ads, _ = parse_advertisers(str(positions or ""), str(every))
    except TemplateError:
        return None
    if not ads:
        return None
    n = loop_length(ads, every)
    row = [e["own"] for e in build_loop([{"own": False}] * ads, [{"own": True}], n)]
    at = [i for i, own in enumerate(row) if own]
    gap = max((b - a - 1) % n + 1 for a, b in zip(at, at[1:] + at[:1], strict=True))
    share = round(100 * len(at) / n)
    return SoldOut(ads, row, n * AD_SECONDS, gap * AD_SECONDS, share, least_plays(n))


@dataclass(frozen=True)
class Daypart:
    id: UUID
    slot_id: UUID
    name: str
    color: str
    positions: int | None  # the advertisers sharing it; None: held, not on sale
    price_day: int | None
    price_week: int | None
    price_month: int | None
    closed: bool
    own_every: int = 4  # on a screen, the owner's content after every this many ads

    @property
    def loop(self) -> int:
        """The places of its loop, the owner's own among them; 0 while held."""
        return loop_length(self.positions or 0, self.own_every)

    @property
    def least_plays(self) -> int | None:
        return least_plays(self.loop) if self.positions else None


@dataclass(frozen=True)
class Terms:
    """A kind's form."""

    name: str
    color: str
    positions: int | None
    price_day: int | None
    price_week: int | None
    price_month: int | None
    own_every: int = 4


_COLS = (
    "id, slot_id, name, color, positions, price_day, price_week, price_month, closed, own_every"
)

Week = dict[tuple[int, int], UUID]
"""(weekday 0 = Monday, hour) -> daypart id; a missing cell plays own content."""


async def live(conn: AsyncConnection, slot_id: UUID) -> list[Daypart]:
    cur = await conn.execute(
        f"select {_COLS} from dayparts where slot_id = %s and archived_at is null "
        "order by created_at, id",
        (slot_id,),
    )
    return [Daypart(*r) for r in await cur.fetchall()]


async def get(conn: AsyncConnection, daypart_id: UUID) -> Daypart | None:
    cur = await conn.execute(
        f"select {_COLS} from dayparts where id = %s and archived_at is null", (daypart_id,)
    )
    row = await cur.fetchone()
    return Daypart(*row) if row else None


async def only(conn: AsyncConnection, slot_id: UUID) -> Daypart:
    """The slot's single live daypart, for callers that name none (the CLI, old scripts)."""
    dps = await live(conn, slot_id)
    if len(dps) != 1:
        raise DaypartError("Choose a kind.")
    return dps[0]


async def week(conn: AsyncConnection, slot_id: UUID) -> Week:
    cur = await conn.execute(
        "select weekday, hour, daypart_id from timetable where slot_id = %s", (slot_id,)
    )
    return {(wd, h): dp for wd, h, dp in await cur.fetchall()}


Days = dict[date, dict[int, UUID]]
"""date -> hour -> daypart id; a missing hour plays own content."""

# a date is held while a pending IO's line or an active booking on the slot covers it
_HELD = (
    "(exists (select 1 from io_lines l join ios i on i.id = l.io_id where l.slot_id = %(s)s"
    " and i.status = 'pending' and l.first_day <= {d} and {d} <= l.last_day)"
    " or exists (select 1 from bookings b where b.slot_id = %(s)s and b.status = 'active'"
    " and b.first_day <= {d} and {d} <= b.last_day))"
)


async def days(conn: AsyncConnection, slot_id: UUID, first: date, last: date) -> Days:
    """Each date in [first, last]: its frozen hours if it is held and has any, else the weekly
    template's. Stale rows of a released date are ignored (and replaced by the next freeze)."""
    w = await week(conn, slot_id)
    cur = await conn.execute(
        "select day, hour, daypart_id from timetable_days where slot_id = %(s)s"
        " and day between %(a)s and %(b)s and " + _HELD.format(d="day"),
        {"s": slot_id, "a": first, "b": last},
    )
    frozen: Days = {}
    for d, h, dp in await cur.fetchall():
        hours = frozen.setdefault(d, {})  # a day of null hours is frozen dark, not unfrozen
        if dp is not None:
            hours[h] = dp
    out: Days = {}
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        out[d] = (
            frozen[d] if d in frozen else {h: dp for (wd, h), dp in w.items() if wd == d.weekday()}
        )
    return out


async def freeze(conn: AsyncConnection, slot_id: UUID, dates: list[date]) -> None:
    """Each date keeps its hours if it is already held; otherwise it copies the template's, all
    24 of them (null = own content). A concurrent first freeze of the same date is a no-op."""
    if not dates:
        return
    args = {"s": slot_id, "ds": dates}
    await conn.execute(
        "delete from timetable_days where slot_id = %(s)s and day = any(%(ds)s::date[]) and not "
        + _HELD.format(d="day"),
        args,
    )
    await conn.execute(
        "insert into timetable_days (slot_id, day, hour, daypart_id)"
        " select %(s)s, d, h, t.daypart_id from unnest(%(ds)s::date[]) d"
        " cross join generate_series(0, 23) h"
        " left join timetable t on t.slot_id = %(s)s"
        " and t.weekday = extract(isodow from d)::int - 1 and t.hour = h"
        " where not exists (select 1 from timetable_days x where x.slot_id = %(s)s and x.day = d)"
        " on conflict (slot_id, day, hour) do nothing",
        args,
    )


async def frozen_ahead(conn: AsyncConnection, slot_id: UUID, today: date) -> list[date]:
    """The held frozen dates from `today`, ascending."""
    cur = await conn.execute(
        "select distinct day from timetable_days where slot_id = %(s)s and day >= %(t)s and "
        + _HELD.format(d="day") + " order by day",
        {"s": slot_id, "t": today},
    )
    return [r[0] for r in await cur.fetchall()]


def running_days(d: Days, daypart_id: UUID) -> list[date]:
    """The dates in `d` with at least one hour of the daypart."""
    return [day for day, hours in sorted(d.items()) if daypart_id in hours.values()]


def day_hours(d: Days, daypart_id: UUID, dates: list[date]) -> list[int]:
    """The daypart's hours on each of `dates`."""
    return [sum(dp == daypart_id for dp in d[x].values()) for x in dates]


def in_force(d: Days, local: datetime) -> UUID | None:
    return d[local.date()].get(local.hour)


def next_change(d: Days, local: datetime) -> time | None:
    """The start of the first later hour today whose daypart differs from now's; None if none
    before midnight."""
    now = in_force(d, local)
    for h in range(local.hour + 1, 24):
        if d[local.date()].get(h) != now:
            return time(h)
    return None


COLOR = re.compile(r"#[0-9a-f]{6}")


def parse(fields: dict[str, str]) -> Terms:
    """A kind's form, checked as a slot's terms are."""
    name = fields.get("name", "").strip()
    if not name:
        raise DaypartError("A kind needs a name.")
    color = fields.get("color", "").strip().lower()
    if not COLOR.fullmatch(color):
        raise DaypartError("Not a colour.")
    try:
        pos, every = parse_advertisers(fields.get("positions", ""), fields.get("own_every", "4"))
        prices = [
            parse_amount(fields.get(k, "")) for k in ("price_day", "price_week", "price_month")
        ]
    except TemplateError as e:
        raise DaypartError(e.template, **e.params) from None
    except ValueError as e:
        raise DaypartError(str(e)) from None
    if all(p is None for p in prices):
        raise DaypartError(NEED_PRICE)
    return Terms(name, color, pos, *prices, own_every=every)


def parse_week(fields: dict[str, str]) -> Week:
    """The timetable form: `c-{weekday}-{hour}` = a daypart id, or empty for own content. Other
    keys are ignored."""
    w: Week = {}
    for wd in range(7):
        for h in range(24):
            if v := fields.get(f"c-{wd}-{h}", "").strip():
                try:
                    w[wd, h] = UUID(v)
                except ValueError:
                    raise DaypartError("No such kind.") from None
    return w


async def sold_until(conn: AsyncConnection, daypart_id: UUID, today: date) -> date | None:
    """The last day still to come of an active booking or a sent line naming it; None if unsold."""
    cur = await conn.execute(
        """select max(last_day) from (
               select last_day from bookings where daypart_id = %(d)s and status = 'active'
               union all
               select l.last_day from io_lines l join ios i on i.id = l.io_id
               where l.daypart_id = %(d)s and i.status = 'pending') x
           where last_day >= %(t)s""",
        {"d": daypart_id, "t": today},
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def _lock(conn: AsyncConnection, org_id: UUID, slot_id: UUID) -> date:
    """Locks the org's slot, as IO accept does, and gives the slot's today."""
    cur = await conn.execute(
        "select timezone from slots where id = %s and org_id = %s for update", (slot_id, org_id)
    )
    if not (row := await cur.fetchone()):
        raise DaypartError("No such kind.")
    return bookings.today_in(row[0], datetime.now(UTC))


async def placement_locked(conn: AsyncConnection, slot_id: UUID, today: date) -> str | None:
    """Why the slot's type can't change now, or None."""
    for dp in await live(conn, slot_id):
        if await sold_until(conn, dp.id, today):
            return "This slot's type is locked while it has sales still to come."
    cur = await conn.execute(
        "select 1 from io_days d join io_lines l on l.id = d.line_id"
        " where l.slot_id = %s and d.status = 'waiting' limit 1",
        (slot_id,),
    )
    if await cur.fetchone():
        return "This slot's type is locked while a day of its sales waits to settle."
    return None


async def set_placement(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, placement: str
) -> Slot:
    """Venue screen or web page. Locked while any live kind has sales to come, or any day of
    the slot's lines waits to settle."""
    today = await _lock(conn, org_id, slot_id)
    if placement not in PLACEMENTS:
        raise SlotError("Choose Screen or Web page.")
    if reason := await placement_locked(conn, slot_id, today):
        raise SlotError(reason)
    if placement == "page":
        cur = await conn.execute(
            "select 1 from screens where slot_id = %s and removed_at is null", (slot_id,)
        )
        if await cur.fetchone():
            raise SlotError("Remove its screens first.")
    cur = await conn.execute(
        f"update slots set placement = %s where id = %s returning {_SLOT_COLS}",
        (placement, slot_id),
    )
    row = await cur.fetchone()
    assert row
    return Slot(*row)


async def _locked(conn: AsyncConnection, org_id: UUID, daypart_id: UUID) -> tuple[Daypart, date]:
    """The org's live daypart, read again once its slot is locked; the slot's today."""
    if dp := await get(conn, daypart_id):
        today = await _lock(conn, org_id, dp.slot_id)
        if dp := await get(conn, daypart_id):
            return dp, today
    raise DaypartError("No such kind.")


async def _drafts(conn: AsyncConnection, ids: list[UUID]) -> list[UUID]:
    """The lines of draft IOs naming the dayparts; their IOs stay locked, so none is sent until
    we commit."""
    cur = await conn.execute(
        "select l.id from io_lines l join ios i on i.id = l.io_id "
        "where l.daypart_id = any(%s) and i.status = 'draft' order by i.id for update of i",
        (ids,),
    )
    return [r[0] for r in await cur.fetchall()]


async def _archive(conn: AsyncConnection, ids: list[UUID], drafts: list[UUID]) -> None:
    await conn.execute("delete from timetable where daypart_id = any(%s)", (ids,))
    await conn.execute("update dayparts set archived_at = now() where id = any(%s)", (ids,))
    await conn.execute("delete from io_lines where id = any(%s)", (drafts,))


async def _paint(conn: AsyncConnection, slot_id: UUID, w: Week) -> None:
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into timetable (slot_id, weekday, hour, daypart_id) values (%s, %s, %s, %s)",
            [(slot_id, wd, h, dp) for (wd, h), dp in w.items()],
        )


def _unique(dps: list[Daypart], name: str, but: UUID | None = None) -> None:
    if any(d.name == name and d.id != but for d in dps):
        raise DaypartError("There is already a kind called {name}.", name=name)


async def create(conn: AsyncConnection, org_id: UUID, slot_id: UUID, terms: Terms) -> Daypart:
    """A new kind paints nothing, so screens needn't hear of it."""
    await _lock(conn, org_id, slot_id)
    dps = await live(conn, slot_id)
    if len(dps) >= 8:
        raise DaypartError("A slot has at most 8 kinds.")
    _unique(dps, terms.name)
    cur = await conn.execute(
        "insert into dayparts (slot_id, name, color, positions, price_day, price_week,"
        f" price_month, own_every) values (%s, %s, %s, %s, %s, %s, %s, %s) returning {_COLS}",
        (slot_id, *astuple(terms)),
    )
    row = await cur.fetchone()
    assert row
    return Daypart(*row)


async def edit(conn: AsyncConnection, org_id: UUID, daypart_id: UUID, terms: Terms) -> Daypart:
    dp, today = await _locked(conn, org_id, daypart_id)
    _unique(await live(conn, dp.slot_id), terms.name, dp.id)
    fewer = (terms.positions or 0) < (dp.positions or 0)  # blank, held, is fewer too
    longer = loop_length(terms.positions or 0, terms.own_every) > dp.loop
    if (fewer or longer) and (until := await sold_until(conn, dp.id, today)):
        if fewer:
            raise DaypartError(
                "{name} is sold until {day}: its advertisers can't go down.",
                name=dp.name, day=until,
            )  # fmt: skip
        cur = await conn.execute("select placement from slots where id = %s", (dp.slot_id,))
        if await cur.fetchone() == ("screen",):  # a page promises no plays
            raise DaypartError(
                "{name} is sold until {day}: its ads can't play less often.",
                name=dp.name, day=until,
            )  # fmt: skip
    cur = await conn.execute(
        "update dayparts set name = %s, color = %s, positions = %s, price_day = %s,"
        f" price_week = %s, price_month = %s, own_every = %s where id = %s returning {_COLS}",
        (*astuple(terms), dp.id),
    )
    row = await cur.fetchone()
    assert row
    await bookings.notify_slot(conn, dp.slot_id)
    return Daypart(*row)


async def set_closed(
    conn: AsyncConnection, org_id: UUID, daypart_id: UUID, closed: bool
) -> Daypart:
    dp, _ = await _locked(conn, org_id, daypart_id)
    cur = await conn.execute(
        f"update dayparts set closed = %s where id = %s returning {_COLS}", (closed, dp.id)
    )
    row = await cur.fetchone()
    assert row
    await bookings.notify_slot(conn, dp.slot_id)
    return Daypart(*row)


async def archive(conn: AsyncConnection, org_id: UUID, daypart_id: UUID) -> None:
    """Its cells go (own content plays there) and so do its lines in advertisers' drafts."""
    dp, today = await _locked(conn, org_id, daypart_id)
    drafts = await _drafts(conn, [dp.id])
    if until := await sold_until(conn, dp.id, today):
        raise DaypartError(
            "{name} is sold until {day}: it can't be removed.", name=dp.name, day=until
        )
    if len(await live(conn, dp.slot_id)) == 1:
        raise DaypartError("A slot needs at least one kind.")
    await _archive(conn, [dp.id], drafts)
    await bookings.notify_slot(conn, dp.slot_id)


async def save_week(conn: AsyncConnection, org_id: UUID, slot_id: UUID, w: Week) -> None:
    """Replaces the slot's cells; sold dates keep their own frozen hours. Advertisers' draft
    lines of every daypart whose cells change go: their days and amounts would be stale."""
    await _lock(conn, org_id, slot_id)
    dps = await live(conn, slot_id)
    if not set(w.values()) <= {d.id for d in dps}:
        raise DaypartError("No such kind.")
    old = await week(conn, slot_id)
    diff = {c for c in old.keys() | w.keys() if old.get(c) != w.get(c)}
    hit = {old.get(c) for c in diff} | {w.get(c) for c in diff}
    changed = [d for d in dps if d.id in hit]
    drafts = await _drafts(conn, [d.id for d in changed])
    await conn.execute("delete from timetable where slot_id = %s", (slot_id,))
    await _paint(conn, slot_id, w)
    await conn.execute("delete from io_lines where id = any(%s)", (drafts,))
    await bookings.notify_slot(conn, slot_id)


async def copy_to_all(conn: AsyncConnection, org_id: UUID, slot_id: UUID) -> tuple[int, list[str]]:
    """This slot's dayparts and week onto the org's other slots, whose own dayparts are archived;
    a slot with a sold daypart is skipped. Gives (slots copied, names of slots skipped)."""
    cur = await conn.execute(  # every slot of the org, in one order, so two copies can't deadlock
        "select id, name, timezone from slots where org_id = %s order by id for update", (org_id,)
    )
    slots = await cur.fetchall()
    if slot_id not in {s[0] for s in slots}:
        raise DaypartError("No such kind.")
    src, w = await live(conn, slot_id), await week(conn, slot_id)
    now = datetime.now(UTC)
    copied, skipped = 0, list[str]()
    for target, name, tz in sorted(slots, key=lambda s: s[1]):
        if target == slot_id:
            continue
        old = [d.id for d in await live(conn, target)]
        drafts = await _drafts(conn, old)
        today = bookings.today_in(tz, now)
        if any([await sold_until(conn, d, today) for d in old]):
            skipped.append(name)
            continue
        await _archive(conn, old, drafts)
        new: dict[UUID, UUID] = {}
        for d in src:
            cur = await conn.execute(
                "insert into dayparts (slot_id, name, color, positions, price_day, price_week,"
                " price_month, own_every) select %s, name, color, positions, price_day,"
                " price_week, price_month, own_every from dayparts where id = %s returning id",
                (target, d.id),
            )
            row = await cur.fetchone()
            assert row
            new[d.id] = row[0]
        await _paint(conn, target, {c: new[dp] for c, dp in w.items()})
        await bookings.notify_slot(conn, target)
        copied += 1
    return copied, skipped


async def copy_plan(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID
) -> tuple[list[str], list[str]]:
    """What copy_to_all would do now: the other slots' names it would replace, then the ones it
    would skip for a sold daypart."""
    cur = await conn.execute(
        "select id, name, timezone from slots where org_id = %s and id <> %s order by name",
        (org_id, slot_id),
    )
    now = datetime.now(UTC)
    replaced, skipped = list[str](), list[str]()
    for target, name, tz in await cur.fetchall():
        today = bookings.today_in(tz, now)
        sold = [await sold_until(conn, d.id, today) for d in await live(conn, target)]
        (skipped if any(sold) else replaced).append(name)
    return replaced, skipped


def hours_text(
    w: Week, daypart_id: UUID | None, day_names: list[str], all_day: str = "0–24", tr=str
) -> str:
    """Its hours in words, e.g. "Mon–Fri 6–9, 17–19; Sat 11–20"; `day_names` Monday first, a
    whole day said as `all_day`, the spans and separators in the page's words (`tr`). None: the
    unpainted hours."""

    def hours(wd: int) -> str:
        on = [h for h in range(24) if w.get((wd, h)) == daypart_id]
        runs = [[h for _, h in g] for _, g in groupby(enumerate(on), lambda p: p[1] - p[0])]
        if on == list(range(24)):
            return all_day
        return tr(", ").join(tr("{a}–{b}").format(a=r[0], b=r[-1] + 1) for r in runs)

    out: list[str] = []
    for text, group in groupby(range(7), hours):  # consecutive days with the same hours
        if text:
            wds = list(group)
            days = day_names[wds[0]] + (f"–{day_names[wds[-1]]}" if len(wds) > 1 else "")
            out.append(f"{days} {text}")
    return tr("; ").join(out)
