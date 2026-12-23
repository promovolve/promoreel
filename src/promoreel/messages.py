"""Messages on screens: the operator's to every screen, an owner's to its own (at one venue or
all), over the ads or in a strip under them, until they end or are stopped. Functions take
`conn`, never commit; a change tells the screens it reaches."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from promoreel.bookings import notify_slot
from promoreel.i18n import TemplateError
from promoreel.screens import label

TEXT_MAX = 200
LINES_MAX = 5  # more would be cut off when two strips share a screen
KINDS = ("danger", "caution", "info")  # each a design: its colour, symbol and word
MINUTES = (30, 60, 180, 720, 1440)


class MessageError(TemplateError):
    pass


@dataclass(frozen=True)
class Message:
    """An active message as its sender's page lists it. `missing`: the screens that haven't
    fetched it, by name (the operator's with their owner's)."""

    id: UUID
    venue: str | None  # None: every screen of its sender
    kind: str
    text: str
    full: bool
    sent_by: str
    created_at: datetime
    ends_at: datetime
    screens: int
    received: int
    missing: list[str]


# the screens (`s`, of slot `l`) a message for %(org)s at %(venue)s reaches; nulls reach all
_REACHED = """ from screens s join slots l on l.id = s.slot_id where s.removed_at is null
 and (%(org)s::uuid is null or l.org_id = %(org)s)
 and (%(venue)s::uuid is null or s.venue_id = %(venue)s)"""


async def _tell(conn: AsyncConnection, org_id: UUID | None, venue_id: UUID | None) -> None:
    # ponytail: every reached slot refetches at once; spread them if thousands of screens strain it
    cur = await conn.execute(
        "select distinct s.slot_id" + _REACHED, {"org": org_id, "venue": venue_id}
    )
    for (slot,) in await cur.fetchall():
        await notify_slot(conn, slot)


async def check(
    conn: AsyncConnection, org_id: UUID | None, venue_id: UUID | None, kind: str, text: str,
    minutes: int,
) -> str:  # fmt: skip
    """The text as kept; MessageError when it can't be sent."""
    if kind not in KINDS:
        raise MessageError("Choose the type of message.")
    text = text.replace("\r\n", "\n").strip()
    if not text or "\0" in text:
        raise MessageError("Enter the message.")
    if len(text) > TEXT_MAX:
        raise MessageError("At most {n} characters.", n=TEXT_MAX)
    if text.count("\n") >= LINES_MAX:
        raise MessageError("At most {n} lines.", n=LINES_MAX)
    if minutes not in MINUTES:
        raise MessageError("Choose how long.")
    if venue_id is not None:  # held, so it isn't deleted before the message is in
        cur = await conn.execute(
            "select 1 from venues where id = %s and org_id = %s for key share", (venue_id, org_id)
        )
        if not await cur.fetchone():
            raise MessageError("No such venue.")
    return text


async def send(
    conn: AsyncConnection, org_id: UUID | None, venue_id: UUID | None, kind: str, text: str,
    full: bool, minutes: int, by: UUID, at: datetime,
) -> UUID:  # fmt: skip
    """Puts it up, in place of the one this sender has up for the same screens."""
    text = await check(conn, org_id, venue_id, kind, text, minutes)
    # one send at a time, so two for the same screens leave one up
    await conn.execute("select pg_advisory_xact_lock(hashtext('promoreel.messages'))")
    await conn.execute(
        "update messages set stopped_at = %s where stopped_at is null"
        " and org_id is not distinct from %s and venue_id is not distinct from %s",
        (at, org_id, venue_id),
    )
    cur = await conn.execute(
        "insert into messages"
        " (org_id, venue_id, kind, text, full_screen, sent_by, created_at, ends_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (org_id, venue_id, kind, text, full, by, at, at + timedelta(minutes=minutes)),
    )
    row = await cur.fetchone()
    assert row
    await _tell(conn, org_id, venue_id)
    return row[0]


async def stop(conn: AsyncConnection, org_id: UUID | None, message_id: UUID, at: datetime) -> None:
    """Takes this sender's message down; one already down stays so."""
    cur = await conn.execute(
        "update messages set stopped_at = coalesce(stopped_at, %s)"
        " where id = %s and org_id is not distinct from %s returning venue_id",
        (at, message_id, org_id),
    )
    row = await cur.fetchone()
    if not row:
        raise MessageError("No such message.")
    await _tell(conn, org_id, row[0])


async def take_down(conn: AsyncConnection, org_id: UUID, at: datetime) -> None:
    """Takes down all of an owner's: suspended or leaving, it can't itself."""
    cur = await conn.execute(
        "update messages set stopped_at = %s where org_id = %s and stopped_at is null returning 1",
        (at, org_id),
    )
    if await cur.fetchall():
        await _tell(conn, org_id, None)


async def active(conn: AsyncConnection, org_id: UUID | None, at: datetime) -> list[Message]:
    """This sender's messages up now, the newest first."""
    cur = await conn.execute(
        "select m.venue_id, m.id, v.name, m.kind, m.text, m.full_screen,"
        " coalesce(u.email, ''), m.created_at, m.ends_at"
        " from messages m left join venues v on v.id = m.venue_id left join users u"
        " on u.id = m.sent_by where m.org_id is not distinct from %s and m.stopped_at is null"
        " and m.ends_at > %s order by m.created_at desc, m.id",
        (org_id, at),
    )
    out: list[Message] = []
    for venue_id, *row in await cur.fetchall():
        cur = await conn.execute(
            "select s.id, s.name, coalesce((select name from orgs where id = l.org_id), ''),"
            " exists (select 1 from message_receipts r"
            "  where r.message_id = %(id)s and r.screen_id = s.id)"
            + _REACHED + " order by 3, s.name, s.id",
            {"id": row[0], "org": org_id, "venue": venue_id},
        )  # fmt: skip
        reached = await cur.fetchall()
        missing = [
            f"{owner} · {label(name, i)}" if org_id is None and owner else label(name, i)
            for i, name, owner, got in reached
            if not got
        ]
        n = len(reached)
        out.append(Message(*row, screens=n, received=n - len(missing), missing=missing))
    return out


async def for_screen(conn: AsyncConnection, screen_id: UUID, at: datetime) -> list[dict[str, Any]]:
    """What is up for this screen, as /screen/state carries it: the operator's, then its venue's,
    then its owner's for every venue. The screen has them now, which is kept."""
    cur = await conn.execute(
        "select m.id, m.org_id, m.kind, m.text, m.full_screen, m.ends_at,"
        " coalesce(v.name, o.name, ''), m.created_at, l.timezone"
        " from screens s join slots l on l.id = s.slot_id join messages m"
        " on (m.org_id is null or m.org_id = l.org_id)"
        " and (m.venue_id is null or m.venue_id = s.venue_id)"
        " left join venues v on v.id = m.venue_id left join orgs o on o.id = m.org_id"
        " where s.id = %s and m.stopped_at is null and m.ends_at > %s"
        " order by m.org_id is not null, m.venue_id is null, m.created_at desc",
        (screen_id, at),
    )
    rows = await cur.fetchall()
    for row in rows:
        await conn.execute(
            "insert into message_receipts (message_id, screen_id, at) values (%s, %s, %s)"
            " on conflict do nothing",
            (row[0], screen_id, at),
        )
    return [
        {
            "id": str(i),
            "from": "owner" if org else "operator",
            "kind": kind,
            "text": text,
            "full": full,
            "seconds": round((ends - at).total_seconds()),
            "by": by,  # its place or its owner; "" the operator's
            "at": f"{sent.astimezone(ZoneInfo(timezone)):%H:%M}",
        }
        for i, org, kind, text, full, ends, by, sent, timezone in rows
    ]


async def connected(conn: AsyncConnection, org_id: UUID | None, venue_id: UUID | None) -> int:
    """The screens it would reach that were heard from in the last 90 seconds."""
    cur = await conn.execute(
        "select count(*)" + _REACHED + " and s.last_seen > now() - interval '90 seconds'",
        {"org": org_id, "venue": venue_id},
    )
    row = await cur.fetchone()
    assert row
    return row[0]
