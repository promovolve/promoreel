"""A slot: one place on an owner's page, or one venue's screens, where ads play.
Functions take `conn`, never commit."""

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg import AsyncConnection

from promoreel import install
from promoreel.accounts import Org
from promoreel.i18n import TemplateError
from promoreel.loop import most_ads
from promoreel.money import parse_amount
from promoreel.push import CHANNEL


class SlotError(TemplateError):
    pass


@dataclass(frozen=True)
class Slot:
    id: UUID
    name: str
    timezone: str
    created_at: datetime
    integration_id: UUID | None
    org_id: UUID | None = None
    status: str = "active"
    reject_reason: str = ""
    placement: Literal["screen", "page"] = "page"


_COLS = "id, name, timezone, created_at, integration_id, org_id, status, reject_reason, placement"
PLACEMENTS = ("screen", "page")
NEED_PRICE = "Set at least one price."


@dataclass(frozen=True)
class Terms:
    """A new slot's form: its "All day" daypart takes the capacity and prices."""

    name: str
    timezone: str
    capacity: int | None  # advertisers sharing its kind; None: held
    price_day: int | None
    price_week: int | None
    price_month: int | None
    placement: Literal["screen", "page"] = "page"
    own_every: int = 4  # on a screen, the owner's content after every this many ads


async def create_slot(
    conn: AsyncConnection,
    name: str,
    timezone: str = "",
    integration_id: UUID | None = None,
    placement: Literal["screen", "page"] = "page",
) -> Slot:
    name = name.strip()
    if not name:
        raise SlotError("A slot needs a name.")
    timezone = timezone or install.TIMEZONE
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise SlotError(f"Not a timezone: {timezone!r}.") from None
    if integration_id is not None:
        cur = await conn.execute("select 1 from integrations where id = %s", (integration_id,))
        if not await cur.fetchone():
            raise SlotError(f"No such owner: {integration_id}.")
    cur = await conn.execute(
        f"insert into slots (name, timezone, integration_id, placement) values (%s, %s, %s, %s)"
        f" returning {_COLS}",
        (name, timezone, integration_id, placement),
    )
    row = await cur.fetchone()
    assert row
    await _all_day(conn, row[0], 1, None, None, None)
    return Slot(*row)


async def _all_day(
    conn: AsyncConnection,
    slot_id: UUID,
    positions: int | None,
    day: int | None,
    week: int | None,
    month: int | None,
    name: str = "All day",
    own_every: int = 4,
) -> None:
    """A new slot's one daypart, painted into every hour (as migration 0017 makes them)."""
    await conn.execute(
        """with d as (insert into dayparts
                        (slot_id, name, color, positions, price_day, price_week, price_month,
                         own_every)
                      values (%s, %s, '#6fa8dc', %s, %s, %s, %s, %s) returning id, slot_id)
           insert into timetable (slot_id, weekday, hour, daypart_id)
           select d.slot_id, w, h, d.id
           from d, generate_series(0, 6) w, generate_series(0, 23) h""",
        (slot_id, name, positions, day, week, month, own_every),
    )


async def get_slot(conn: AsyncConnection, slot_id: UUID) -> Slot | None:
    cur = await conn.execute(f"select {_COLS} from slots where id = %s", (slot_id,))
    row = await cur.fetchone()
    return Slot(*row) if row else None


def parse_advertisers(text: str, every: str = "4") -> tuple[int | None, int]:
    """How many advertisers share a kind, and after how many ads the owner's content plays, from a
    form. Blank advertisers hold the kind: nothing sells until set."""
    if every not in ("1", "2", "3", "4"):
        raise TemplateError("Yours plays after every 1 to 4 ads.")
    n, top = unicodedata.normalize("NFKC", text).strip(), most_ads(int(every))
    if not n:
        return None, int(every)
    if not (n.isascii() and n.isdigit() and 1 <= int(n) <= top):
        raise TemplateError("Advertisers are 1 to {n}.", n=top)
    return int(n), int(every)


def parse_place(fields: dict[str, str]) -> tuple[str, str]:
    """(name, timezone) from a slot's form."""
    name = fields.get("name", "").strip()
    if not name:
        raise SlotError("A slot needs a name.")
    tz = fields.get("timezone", "").strip() or install.TIMEZONE
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise SlotError("Not a timezone.") from None
    return name, tz


def parse_terms(fields: dict[str, str]) -> Terms:
    name, tz = parse_place(fields)
    placement = fields.get("placement", "")
    share = "4" if placement == "page" else fields.get("own_every", "4")  # a page has no loop
    try:
        cap, every = parse_advertisers(fields.get("capacity", ""), share)
        prices = [
            parse_amount(fields.get(k, "")) for k in ("price_day", "price_week", "price_month")
        ]
    except TemplateError as e:
        raise SlotError(e.template, **e.params) from None
    except ValueError as e:
        raise SlotError(str(e)) from None
    if all(p is None for p in prices):
        raise SlotError(NEED_PRICE)
    if placement not in PLACEMENTS:
        raise SlotError("Choose Screen or Web page.")
    return Terms(name, tz, cap, *prices, placement=placement, own_every=every)


async def create_org_slot(
    conn: AsyncConnection, org: Org, terms: Terms, kind: str = "All day"
) -> Slot:
    """Pending until the operator approves it. Scans go to the org's integration if it has one.
    `kind` names its one kind, in the shop's language."""
    await conn.execute("select 1 from orgs where id = %s for share", (org.id,))
    cur = await conn.execute("select id from integrations where org_id = %s", (org.id,))
    r = await cur.fetchone()
    cur = await conn.execute(
        f"""insert into slots
            (name, timezone, integration_id, org_id, status, created_at, placement)
            values (%s, %s, %s, %s, 'pending', clock_timestamp(), %s)
            returning {_COLS}""",
        (terms.name, terms.timezone, r[0] if r else None, org.id, terms.placement),
    )  # fmt: skip
    row = await cur.fetchone()
    assert row
    await _all_day(
        conn, row[0], terms.capacity, terms.price_day, terms.price_week, terms.price_month, kind,
        terms.own_every,
    )  # fmt: skip
    return Slot(*row)


async def update_slot(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, name: str, timezone: str
) -> Slot | None:
    """A rejected slot goes back to pending for another look; others keep their status."""
    cur = await conn.execute(
        f"""update slots set name = %s, timezone = %s,
                status = case when status = 'rejected' then 'pending' else status end,
                reject_reason = case when status = 'rejected' then '' else reject_reason end
            where id = %s and org_id = %s returning {_COLS}""",
        (name, timezone, slot_id, org_id),
    )  # fmt: skip
    row = await cur.fetchone()
    if not row:
        return None
    await _notify(conn, slot_id)  # its screens show its name, and wait again if it was rejected
    return Slot(*row)


async def _notify(conn: AsyncConnection, slot_id: UUID) -> None:
    """Tells the slot's screens to fetch their state again (as bookings.notify_slot)."""
    await conn.execute("select pg_notify(%s, %s)", (CHANNEL, str(slot_id)))


async def org_slot(conn: AsyncConnection, org_id: UUID, slot_id: UUID) -> Slot | None:
    cur = await conn.execute(
        f"select {_COLS} from slots where id = %s and org_id = %s", (slot_id, org_id)
    )
    row = await cur.fetchone()
    return Slot(*row) if row else None


async def org_slots(conn: AsyncConnection, org_id: UUID) -> list[Slot]:
    cur = await conn.execute(
        f"select {_COLS} from slots where org_id = %s and status <> 'ended'"
        " order by created_at desc",
        (org_id,),
    )
    return [Slot(*r) for r in await cur.fetchall()]


async def slots_for_review(conn: AsyncConnection) -> list[tuple[Slot, str]]:
    cols = ", ".join(f"s.{c.strip()}" for c in _COLS.split(","))
    cur = await conn.execute(
        f"""select {cols}, o.name from slots s join orgs o on o.id = s.org_id
            where s.status <> 'ended' order by (s.status = 'pending') desc, s.created_at desc"""
    )
    return [(Slot(*r[:-1]), r[-1]) for r in await cur.fetchall()]


async def screen_counts(conn: AsyncConnection, slot_ids: list[UUID]) -> dict[UUID, int]:
    """Paired screens per slot, counted as `screens.paired_count` does."""
    cur = await conn.execute(
        "select slot_id, count(*) from screens where slot_id = any(%s)"
        " and removed_at is null and token_hash is not null group by slot_id",
        (slot_ids,),
    )
    return {i: n for i, n in await cur.fetchall()}


async def count_pending_slots(conn: AsyncConnection) -> int:
    cur = await conn.execute(
        "select count(*) from slots where status = 'pending' and org_id is not null"
    )
    return (await cur.fetchone())[0]  # type: ignore


async def _decide(conn: AsyncConnection, slot_id: UUID, status: str, reason: str) -> Slot:
    cur = await conn.execute(
        f"""update slots set status = %s, reject_reason = %s
            where id = %s and status = 'pending' and org_id is not null returning {_COLS}""",
        (status, reason, slot_id),
    )
    row = await cur.fetchone()
    if not row:
        raise SlotError("Already decided.")
    await _notify(conn, slot_id)  # its screens start playing, or say it was not approved
    return Slot(*row)


async def end_slot(conn: AsyncConnection, org_id: UUID, slot_id: UUID, at: datetime) -> None:
    """Ends a slot nothing is sold on or waiting for an answer: it leaves every list, its screens
    are unpaired, and draft lines on it go (nothing was held for them). Its records stay."""
    cur = await conn.execute(
        "select from slots where id = %s and org_id = %s and status <> 'ended' for update",
        (slot_id, org_id),
    )
    if await cur.fetchone() is None:
        raise SlotError("No such slot.")
    cur = await conn.execute(
        "select from bookings b join slots s on s.id = b.slot_id where b.slot_id = %(s)s"
        " and b.status = 'active' and b.last_day >= (%(at)s at time zone s.timezone)::date"
        " union all select from io_lines l join ios i on i.id = l.io_id"
        " where l.slot_id = %(s)s and i.status = 'pending' limit 1",
        {"s": slot_id, "at": at},
    )
    if await cur.fetchone() is not None:
        raise SlotError("Something is sold or waiting for an answer here.")
    await conn.execute("update slots set status = 'ended' where id = %s", (slot_id,))
    await conn.execute(
        "update screens set removed_at = now() where slot_id = %s and removed_at is null",
        (slot_id,),
    )
    await conn.execute(
        "delete from io_lines l using ios i where i.id = l.io_id and i.status = 'draft'"
        " and l.slot_id = %s",
        (slot_id,),
    )
    await conn.execute(  # a draft left with no line is no draft (as ios.remove_line does)
        "delete from ios i where i.status = 'draft'"
        " and not exists (select from io_lines l where l.io_id = i.id)"
    )


async def approve_slot(conn: AsyncConnection, slot_id: UUID) -> Slot:
    return await _decide(conn, slot_id, "active", "")


async def reject_slot(conn: AsyncConnection, slot_id: UUID, reason: str) -> Slot:
    reason = reason.strip()
    if not reason:
        raise SlotError("Enter a reason.")
    return await _decide(conn, slot_id, "rejected", reason)


async def news_url(conn: AsyncConnection, slot_id: UUID) -> str | None:
    """The feed the slot's ニュース widget shows."""
    cur = await conn.execute("select news_url from slots where id = %s", (slot_id,))
    row = await cur.fetchone()
    return row[0] if row else None


async def set_news_url(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, url: str | None
) -> None:
    """Sets the feed (checked by news.check_url first), or none."""
    await conn.execute(
        "update slots set news_url = %s where id = %s and org_id = %s", (url, slot_id, org_id)
    )
