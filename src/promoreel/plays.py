"""Play events from venue screens and web embeds. A play is one row, updated by its events; a
screen's progress signals set seconds in a per-hour bitmap, so a resend or overlapping plays can
never add up past what really played. Times are the server's clock minus the event's age. A
member's address is never stored. Functions take `conn` and never commit."""

import math
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from promoreel import dayparts
from promoreel.screens import Screen

MAX_AGE_S = 7 * 86400
COVER_S = 6  # a 5-second signal covers the 6 seconds before it, so timer jitter leaves no gap
WEB_EVENTS = {"impression", "q25", "q50", "q75", "complete", "error"}

_SIGNAL_S = 5  # a progress signal stands for this much play
_MAX_POSITION_S = 86400  # no ad is longer than a day
_REPEAT_S = timedelta(seconds=1)  # slack for a resend's ages, rounded to whole seconds
_MILESTONE = {"impression": 1, "q25": 2, "q50": 3, "q75": 4, "complete": 5}
_PLAY_EVENTS = {"attempt", "view", "progress", "error", *_MILESTONE}
_ERRORS = {None, "file", "playback"}


@dataclass(frozen=True)
class Recorded:
    accepted: int
    rejected: dict[str, int]  # reasons: bad, too_old, not_booked, outside_hours, stuck, conflict


@dataclass(frozen=True)
class _Event:
    kind: str
    local: datetime  # in the slot's timezone
    id: UUID  # the play, or a loop event's loop
    booking: UUID | None = None
    loop: UUID | None = None
    position: float = 0.0
    error: str | None = None


def air_masks(times: list[datetime]) -> dict[tuple[date, int], int]:
    """(local day, hour) -> seconds covered by signals at `times` (aware, in the slot's timezone),
    one bit per second of the hour, second 0 the highest bit (the leftmost of
    `format(mask, "03600b")`)."""
    masks: dict[tuple[date, int], int] = {}
    for t in times:
        utc = t.astimezone(UTC).replace(microsecond=0)  # counted in real seconds, so DST is no gap
        for k in range(COVER_S):
            u = (utc - timedelta(seconds=k)).astimezone(t.tzinfo)
            key = (u.date(), u.hour)
            masks[key] = masks.get(key, 0) | 1 << (3599 - u.minute * 60 - u.second)
    return masks


def _uuid(v: Any) -> UUID | None:
    try:
        return UUID(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    try:
        f = float(v)
    except OverflowError:  # an int too big for a float, as json.loads may give
        return None
    return f if math.isfinite(f) else None


def _parse(e: Any, at: datetime, tz: ZoneInfo) -> tuple[date, _Event | str]:
    """The event's local day, and the event or why it's refused ("bad", "too_old")."""
    w = cast(dict[str, Any], e) if isinstance(e, dict) else {}
    age = _num(w.get("age"))
    if age is None or age < 0:
        return at.astimezone(tz).date(), "bad"
    try:
        local = (at - timedelta(seconds=age)).astimezone(tz)
    except OverflowError:
        return at.astimezone(tz).date(), "bad"
    if age > MAX_AGE_S:
        return local.date(), "too_old"
    kind = w.get("event")
    if kind in ("loop_start", "loop_end"):
        loop = _uuid(w.get("loop"))
        return local.date(), _Event(kind, local, loop) if loop else "bad"
    play, booking, loop = _uuid(w.get("play")), _uuid(w.get("booking")), _uuid(w.get("loop"))
    position = _num(w.get("position")) if kind == "progress" else 0.0
    error = w.get("reason") if kind == "error" else None
    if (
        not isinstance(kind, str)
        or kind not in _PLAY_EVENTS
        or play is None
        or (booking is None and w.get("booking") is not None)
        or (loop is None and w.get("loop") is not None)
        or position is None
        or not 0 <= position <= _MAX_POSITION_S
        or not isinstance(error, str | None)
        or error not in _ERRORS
    ):
        return local.date(), "bad"
    position = round(position, 3)  # so a tiny one is 0, not an underflow in a `real`
    return local.date(), _Event(kind, local, play, booking, loop, position, error)


_UPSERT = """insert into plays (id, booking_id, screen_id, loop_id, day, hour, started_at, last_at,
    received_at, position, seconds, milestone, viewable, error, ip)
{source}
on conflict (id) do update set
    last_at = greatest(plays.last_at, excluded.last_at),
    loop_id = coalesce(plays.loop_id, excluded.loop_id),
    position = greatest(plays.position, excluded.position),
    seconds = plays.seconds + excluded.seconds,
    milestone = greatest(plays.milestone, excluded.milestone),
    viewable = plays.viewable or excluded.viewable,
    error = coalesce(excluded.error, plays.error)
where plays.screen_id is not distinct from excluded.screen_id
    and plays.booking_id is not distinct from excluded.booking_id
    -- only progress has seconds, and it must move the position on
    and (excluded.seconds = 0 or excluded.position > plays.position)"""

_SCREEN = _UPSERT.format(
    source="values (%(id)s, %(booking)s, %(screen)s, %(loop)s, %(day)s, %(hour)s, %(t)s, %(t)s,"
    " %(at)s, %(position)s, %(seconds)s, %(milestone)s, %(viewable)s, %(error)s, %(ip)s)"
)

_WEB = _UPSERT.format(
    source="select %(id)s, b.id, null, null, (%(at)s at time zone s.timezone)::date,"
    " extract(hour from %(at)s at time zone s.timezone)::int, %(at)s, %(at)s, %(at)s, 0, 0,"
    " %(milestone)s, false, null, null"
    " from bookings b join slots s on s.id = b.slot_id left join io_lines l on l.booking_id = b.id"
    " where b.id = %(booking)s"  # a line's type is fixed at send; with no line, the slot's
    " and case when l.id is null then s.placement = 'page' else l.screens is null end"
)


async def record_upload(
    conn: AsyncConnection, screen: Screen, ip: str, at: datetime, events: list[dict[str, Any]]
) -> Recorded:
    """A screen's batch, `at` the server's clock on receipt. Each refused event is counted by
    reason and writes nothing else; a resent batch changes nothing."""
    cur = await conn.execute("select timezone from slots where id = %s", (screen.slot_id,))
    row = await cur.fetchone()
    assert row
    tz = ZoneInfo(row[0])
    bookings: dict[UUID, tuple[Any, ...] | None] = {}
    hours: dict[date, dayparts.Days] = {}  # each local date's hours, loaded once

    async def why_not(e: _Event) -> str | None:
        """Why a booked event can't count: not this slot's active booking that day, or outside
        its kind's hours."""
        assert e.booking
        if e.booking not in bookings:
            cur = await conn.execute(
                "select slot_id, daypart_id, first_day, last_day from bookings"
                " where id = %s and status = 'active'",
                (e.booking,),
            )
            bookings[e.booking] = await cur.fetchone()
        b = bookings[e.booking]
        if not b or b[0] != screen.slot_id or not b[2] <= e.local.date() <= b[3]:
            return "not_booked"
        if (local := e.local.date()) not in hours:
            hours[local] = await dayparts.days(conn, screen.slot_id, local, local)
        return None if dayparts.in_force(hours[local], e.local) == b[1] else "outside_hours"

    accepted, rejected, aired = 0, Counter[tuple[date, str]](), list[datetime]()
    for raw in events:
        day, e = _parse(raw, at, tz)
        if isinstance(e, str):
            rejected[day, e] += 1
            continue
        when = {"day": day, "hour": e.local.hour, "t": e.local}
        if e.kind == "loop_start":
            cur = await conn.execute(
                "insert into play_loops (id, screen_id, day, hour, started_at)"
                " values (%(id)s, %(screen)s, %(day)s, %(hour)s, %(t)s)"
                " on conflict (id) do update set started_at = play_loops.started_at"
                " where play_loops.screen_id = excluded.screen_id",
                {"id": e.id, "screen": screen.id, **when},
            )
            why = None if cur.rowcount else "conflict"
        elif e.kind == "loop_end":
            cur = await conn.execute(
                "update play_loops set finished = true where id = %s and screen_id = %s",
                (e.id, screen.id),
            )
            why = None if cur.rowcount else "conflict"
        elif e.booking and (why := await why_not(e)):
            pass
        else:
            progress = e.kind == "progress"
            cur = await conn.execute(
                _SCREEN,
                {
                    "id": e.id,
                    "booking": e.booking,
                    "screen": screen.id,
                    "loop": e.loop,
                    **when,
                    "at": at,
                    "position": e.position,
                    "seconds": _SIGNAL_S if progress else 0,
                    "milestone": _MILESTONE.get(e.kind, 0),
                    "viewable": e.kind == "view",
                    "error": e.error,
                    "ip": ip,
                },
            )
            why = None
            if not cur.rowcount:
                cur = await conn.execute(
                    "select screen_id = %s and booking_id is not distinct from %s, last_at"
                    " from plays where id = %s",
                    (screen.id, e.booking, e.id),
                )
                mine = await cur.fetchone()
                if not mine or not mine[0]:
                    why = "conflict"
                elif e.local > mine[1] + _REPEAT_S:  # later, yet the position hasn't moved
                    why = "stuck"
                # else a progress already recorded, resent or reordered: a repeat, written once
            elif progress:
                aired.append(e.local)
        if why:
            rejected[day, why] += 1
        else:
            accepted += 1
    async with conn.cursor() as cur:  # in key order, so overlapping uploads can't deadlock
        await cur.executemany(
            "insert into screen_air (screen_id, day, hour, seconds)"
            " values (%s, %s, %s, %s::bit(3600)) on conflict (screen_id, day, hour)"
            " do update set seconds = screen_air.seconds | excluded.seconds",
            [
                (screen.id, d, h, format(m, "03600b"))
                for (d, h), m in sorted(air_masks(aired).items())
            ],
        )
        await cur.executemany(
            "insert into play_rejects (screen_id, day, reason, n) values (%s, %s, %s, %s)"
            " on conflict (screen_id, day, reason) do update set n = play_rejects.n + excluded.n",
            [(screen.id, d, r, n) for (d, r), n in sorted(rejected.items())],
        )
    reasons = Counter[str]()
    for (_, r), n in rejected.items():
        reasons[r] += n
    return Recorded(accepted, dict(reasons))


async def record_web(
    conn: AsyncConnection, events: list[tuple[UUID, UUID, str, datetime]]
) -> None:
    """Web embed events (booking, play, event, at). Only a page slot's existing bookings count;
    anything else, or an event that would change another play, is dropped. No address is kept."""
    for booking, play, event, at in events:
        if event in WEB_EVENTS:
            await conn.execute(
                _WEB,
                {"id": play, "booking": booking, "at": at, "milestone": _MILESTONE.get(event, 0)},
            )


async def record_views(
    conn: AsyncConnection, views: list[tuple[UUID, datetime, str | None]]
) -> None:
    """2-second views (booking, at, the scheduled ad seen), as the `/v/` beacon reports them;
    unknown bookings are dropped."""
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into views (booking_id, at, creative) select id, %s, %s from bookings"
            " where id = %s",
            [(at, ad, b) for b, at, ad in views],
        )
