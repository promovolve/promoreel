"""Venue screens, made when a device pairs (pairing.py): it shows a code, the code is claimed for
a slot, the device collects its token. Code handling is koi-market's (devices.py), copied.
Functions take `conn` and never commit."""

import hashlib
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection

from promoreel.networks import normal_ip

PAIRING_TTL = timedelta(minutes=15)
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
BAD_CODE = "That code is not valid. Check it and try again."


class ScreenError(ValueError):
    pass


@dataclass(frozen=True)
class Screen:
    id: UUID
    slot_id: UUID
    name: str


VENUE_FIRST = "Add a venue first."


@dataclass(frozen=True)
class Setup:
    venue: bool  # the org has a venue
    slot: bool  # a screen slot, not rejected or ended
    approved: bool  # one of those is active
    paired: bool  # a screen of the org's is connected and not removed, on such a slot
    web: bool  # a web slot that isn't rejected

    @property
    def done(self) -> bool:
        """Setup is over while a connected screen is left; a web slot counts until it is
        rejected."""
        return self.paired or self.web


async def setup_of(conn: AsyncConnection, org_id: UUID) -> Setup:
    cur = await conn.execute(
        """select exists (select 1 from venues where org_id = %(o)s),
            exists (select 1 from slots where org_id = %(o)s and placement = 'screen'
                    and status in ('pending', 'active')),
            exists (select 1 from slots where org_id = %(o)s and placement = 'screen'
                    and status = 'active'),
            exists (select 1 from screens s join slots l on l.id = s.slot_id
                    where l.org_id = %(o)s and s.paired_at is not null
                    and s.removed_at is null and l.status in ('pending', 'active')),
            exists (select 1 from slots where org_id = %(o)s and placement = 'page'
                    and status <> 'rejected')""",
        {"o": org_id},
    )
    return Setup(*await cur.fetchone())  # type: ignore[misc]


Step = Literal["where", "venue", "slot", "approval", "pairing", "web", "done"]


def step_of(s: Setup, kind: str = "") -> Step:
    """The setup wizard's step: the first undone one. `kind` is what was picked at "where"
    ("screen" or "web"); web pages can be picked at any point before done."""
    if s.done:
        return "done"
    if kind == "web":
        return "web"
    if not (s.venue or s.slot or kind == "screen"):
        return "where"
    if not s.venue:
        return "venue"
    if not s.slot:
        return "slot"
    return "pairing" if s.approved else "approval"


def normalize_code(text: str) -> str:
    """Full-width letters and digits, as a Japanese IME types them, and its dashes count too."""
    text = unicodedata.normalize("NFKC", text).translate({0x30FC: "-", 0x2212: "-"})
    return "".join(text.upper().split()).replace("-", "")


def hash_secret(secret: str) -> str:
    # ponytail: plain sha256; the token has 256 bits, the code is short-lived and rate-limited
    return hashlib.sha256(secret.encode()).hexdigest()


async def check_claim(
    conn: AsyncConnection,
    slot_id: UUID,
    *,
    name: str | None = None,
    screen_id: UUID | None = None,
    venue_id: UUID | None = None,
) -> str | None:
    """Before a code is claimed for `slot_id`, as a new screen `name` at the slot's org's place
    `venue_id`, or for its `screen_id` (which keeps its place): raises ScreenError if it can't be;
    returns the name, stripped."""
    cur = await conn.execute("select placement, org_id from slots where id = %s", (slot_id,))
    row = await cur.fetchone()
    if not row:
        raise ScreenError(f"No such slot: {slot_id}.")
    if row[0] != "screen":
        raise ScreenError("Only a screen slot can pair screens.")
    if screen_id is not None:
        cur = await conn.execute(
            "select 1 from screens where id = %s and slot_id = %s and removed_at is null",
            (screen_id, slot_id),
        )
        if not await cur.fetchone():
            raise ScreenError(f"No such screen: {screen_id}.")
        return None
    if not (name := (name or "").strip()):
        raise ScreenError("Give the screen a name.")
    from promoreel.venues import NO_VENUE  # here: venues imports ios, which imports this module

    cur = await conn.execute(
        "select 1 from venues where id = %s and org_id = %s", (venue_id, row[1])
    )
    if venue_id is None or not await cur.fetchone():
        raise ScreenError(NO_VENUE)
    return name


async def pair(
    conn: AsyncConnection,
    slot_id: UUID,
    screen_id: UUID,
    name: str | None,
    venue_id: UUID | None = None,
) -> tuple[Screen, str] | None:
    """The device that collected a claim gets a new token, shown once: screen `screen_id` is made
    as `name` at place `venue_id`, or (name None) moved to the device, and a device it had before
    is no longer paired. Again for the same claim, it pairs the same screen anew. None if the
    slot is no longer a screen slot, or the screen was removed."""
    token = secrets.token_urlsafe(32)
    if name is None:
        cur = await conn.execute(
            "update screens s set token_hash = %s, prev_token_hash = null, paired_at = now(),"
            " token_at = now() from slots l where s.id = %s and s.slot_id = %s"
            " and s.removed_at is null and l.id = s.slot_id and l.placement = 'screen'"
            " returning s.id, s.slot_id, s.name",
            (hash_secret(token), screen_id, slot_id),
        )
    else:
        cur = await conn.execute(
            "insert into screens (id, slot_id, name, token_hash, paired_at, token_at, venue_id)"
            " select %s, id, %s, %s, now(), now(), %s from slots"
            " where id = %s and placement = 'screen'"
            " and (%s::uuid is null or exists (select 1 from venues where id = %s))"
            " on conflict (id) do update set token_hash = excluded.token_hash,"
            " prev_token_hash = null, paired_at = now(), token_at = now()"
            " where screens.removed_at is null returning id, slot_id, name",
            (screen_id, name, hash_secret(token), venue_id, slot_id, venue_id, venue_id),
        )
    row = await cur.fetchone()
    return (Screen(*row), token) if row else None


async def joined(conn: AsyncConnection, slot_id: UUID) -> tuple[str, str]:
    """The names of the slot's organisation and of the slot: where a screen says it joined."""
    cur = await conn.execute(
        "select coalesce(o.name, ''), l.name from slots l left join orgs o on o.id = l.org_id"
        " where l.id = %s",
        (slot_id,),
    )
    row = await cur.fetchone()
    assert row
    return row[0], row[1]


class Refused:
    """A valid token from an address its screen's list doesn't allow: answer 403, never 401,
    since a screen forgets its pairing and its saved events on 401."""


async def authenticate(
    conn: AsyncConnection, token: str, ip: str | None = None
) -> Screen | Refused | None:
    """The screen with this token, unless removed, if `ip` may connect (see networks.py). Marks
    it seen from `ip`: a connected screen asks every 25 s. A refusal is counted and marks
    nothing. No address (or not one) is refused by a list and allowed without one."""
    try:
        ip = normal_ip(ip) if ip is not None else None
    except ValueError:
        ip = None
    cur = await conn.execute(
        "select id, slot_id, name,"
        " not exists (select 1 from screen_networks n where n.screen_id = s.id)"
        " or exists (select 1 from screen_networks n"
        "  where n.screen_id = s.id and %s::inet <<= n.network)"
        " from screens s where %s in (token_hash, prev_token_hash) and removed_at is null",
        (ip, hash_secret(token)),
    )
    row = await cur.fetchone()
    if not row:
        return None
    if not row[3]:
        if ip is not None:
            await conn.execute(
                "insert into screen_refused (screen_id, ip, last_at, tries)"
                " values (%s, %s, now(), 1) on conflict (screen_id, ip)"
                " do update set last_at = now(), tries = screen_refused.tries + 1",
                (row[0], ip),
            )
        return Refused()
    await conn.execute(  # the new token used: the one before it stops working
        "update screens set last_seen = now(), last_ip = coalesce(%s, last_ip),"
        " prev_token_hash = case when token_hash = %s then null else prev_token_hash end"
        " where id = %s",
        (ip, hash_secret(token), row[0]),
    )
    return Screen(*row[:3])


async def renew(conn: AsyncConnection, screen_id: UUID, token: str) -> str | None:
    """A new token for the screen when `token`, which it authenticated with, is a day old, or is
    the one before (the reply with the new one was lost). The old keeps working until the device
    uses the new one. None: keep this one."""
    new, h = secrets.token_urlsafe(32), hash_secret(token)
    cur = await conn.execute(
        "update screens set token_hash = %s, token_at = now(), prev_token_hash = case"
        " when token_hash = %s then token_hash else prev_token_hash end"
        " where id = %s and (prev_token_hash = %s"
        " or token_hash = %s and token_at < now() - interval '1 day')",
        (hash_secret(new), h, screen_id, h, h),
    )
    return new if cur.rowcount else None


async def slot_screens(
    conn: AsyncConnection, slot_id: UUID
) -> list[tuple[UUID, str, datetime, datetime | None, bool, UUID | None]]:
    """(id, name, paired_at, last_seen, online, place) of a slot's screens, in its local time,
    the newest paired first. Online: heard from in the last 90 seconds (a connected screen's
    event stream checks in every 25)."""
    cur = await conn.execute(
        "select s.id, s.name, s.paired_at at time zone l.timezone,"
        " s.last_seen at time zone l.timezone,"
        " coalesce(s.last_seen > now() - interval '90 seconds', false), s.venue_id"
        " from screens s join slots l on l.id = s.slot_id"
        " where s.slot_id = %s and s.removed_at is null"
        " order by s.paired_at desc, s.name",
        (slot_id,),
    )
    return [(i, n, at, seen, on, p) for i, n, at, seen, on, p in await cur.fetchall()]


async def set_venue(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, screen_id: UUID, venue_id: UUID
) -> None:
    """Moves a live screen of the slot to another of the org's places."""
    cur = await conn.execute(
        "update screens set venue_id = %s where id = %s and slot_id = %s and removed_at is null"
        " and exists (select 1 from venues where id = %s and org_id = %s)",
        (venue_id, screen_id, slot_id, venue_id, org_id),
    )
    if cur.rowcount != 1:
        from promoreel.venues import (
            NO_VENUE,
        )  # here: venues imports ios, which imports this module

        raise ScreenError(NO_VENUE)


async def last_venue(conn: AsyncConnection, org_id: UUID) -> UUID | None:
    """The place of the org's screen paired last (and not removed): a new screen's first guess."""
    cur = await conn.execute(
        "select s.venue_id from screens s join slots l on l.id = s.slot_id"
        " where l.org_id = %s and s.removed_at is null and s.venue_id is not null"
        " order by s.paired_at desc limit 1",
        (org_id,),
    )
    row = await cur.fetchone()
    return row[0] if row else None


def short(screen_id: UUID) -> str:
    """The ID a screen shows in its corner, for its owner to look up: its id's first 4."""
    return str(screen_id)[:4].upper()


def label(name: str, screen_id: UUID) -> str:
    return f"{name} · {short(screen_id)}"


async def find(conn: AsyncConnection, org_id: UUID, q: str) -> list[tuple[UUID, str, UUID, str]]:
    """(id, name, slot id, slot name) of the org's screens whose id starts with `q`, a short ID
    as typed (any case, spaces around); none for anything else."""
    q = q.strip().lower()
    if not (4 <= len(q) <= 36 and all(ch in "0123456789abcdef-" for ch in q)):
        return []
    cur = await conn.execute(
        "select s.id, s.name, l.id, l.name from screens s join slots l on l.id = s.slot_id"
        " where l.org_id = %s and s.removed_at is null and s.id::text like %s"
        " order by l.name, s.name",
        (org_id, q + "%"),
    )
    return [(i, n, si, sn) for i, n, si, sn in await cur.fetchall()]


async def connected(
    conn: AsyncConnection, org_id: UUID, screen_id: UUID
) -> tuple[str, str] | None:
    """The names of a screen of the org's slots that has connected (paired) and of its slot,
    else None."""
    cur = await conn.execute(
        "select s.name, l.name from screens s join slots l on l.id = s.slot_id"
        " where s.id = %s and l.org_id = %s and s.removed_at is null and s.paired_at is not null",
        (screen_id, org_id),
    )
    row = await cur.fetchone()
    return (row[0], row[1]) if row else None


async def paired_count(conn: AsyncConnection, slot_id: UUID) -> int:
    cur = await conn.execute(
        "select count(*) from screens where slot_id = %s and removed_at is null",
        (slot_id,),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def connected_count(conn: AsyncConnection, org_id: UUID) -> int:
    """How many screens of the org's slots are connected: paired and not removed."""
    cur = await conn.execute(
        "select count(*) from screens join slots on slots.id = screens.slot_id"
        " where slots.org_id = %s and screens.paired_at is not null"
        " and screens.removed_at is null",
        (org_id,),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def remove(conn: AsyncConnection, slot_id: UUID, screen_id: UUID) -> bool:
    """Unpairs a screen of the slot: its token stops working, so it shows the pairing form."""
    cur = await conn.execute(
        "update screens set removed_at = now()"
        " where id = %s and slot_id = %s and removed_at is null",
        (screen_id, slot_id),
    )
    return cur.rowcount == 1


@dataclass(frozen=True)
class OfflinePeriod:
    """A time a screen had no connection, as it sends it: ages in seconds before the batch came."""

    id: UUID
    kind: str  # saved, own or none
    start_age: int
    end_age: int


async def record_offline(
    conn: AsyncConnection, screen_id: UUID, at: datetime, periods: list[OfflinePeriod]
) -> int:
    """Stores the periods, received at `at`; one already stored is left as it is. How many were
    new."""
    new = 0
    for p in periods:
        cur = await conn.execute(
            "insert into screen_offline (screen_id, id, kind, started_at, ended_at)"
            " values (%s, %s, %s, %s, %s) on conflict do nothing",
            (
                screen_id,
                p.id,
                p.kind,
                at - timedelta(seconds=p.start_age),
                at - timedelta(seconds=p.end_age),
            ),
        )
        new += cur.rowcount
    return new


async def offline_periods(
    conn: AsyncConnection, slot_id: UUID, at: datetime
) -> dict[UUID, list[tuple[datetime, datetime, str]]]:
    """Per screen of the slot, its 10 latest periods without a connection that ended in the 7
    days before `at`: (start, end, kind) in the slot's local time, newest first. One under a
    minute is left out: a reconnect (a deploy, a network blip) the saved list played through."""
    cur = await conn.execute(
        "select o.screen_id, o.started_at at time zone l.timezone,"
        " o.ended_at at time zone l.timezone, o.kind"
        " from screen_offline o join screens s on s.id = o.screen_id"
        " join slots l on l.id = s.slot_id"
        " where s.slot_id = %s and o.ended_at > %s"
        " and o.ended_at - o.started_at >= interval '1 minute'"
        " order by o.started_at desc",
        (slot_id, at - timedelta(days=7)),
    )
    out: dict[UUID, list[tuple[datetime, datetime, str]]] = {}
    for sid, start, end, kind in await cur.fetchall():
        if len(got := out.setdefault(sid, [])) < 10:
            got.append((start, end, kind))
    return out


async def prefecture(conn: AsyncConnection, screen_id: UUID) -> int | None:
    """The prefecture of the screen's venue; None with no venue or none given."""
    cur = await conn.execute(
        "select v.prefecture from screens s left join venues v on v.id = s.venue_id"
        " where s.id = %s",
        (screen_id,),
    )
    row = await cur.fetchone()
    return row[0] if row else None


async def placed(conn: AsyncConnection, slot_id: UUID) -> bool:
    """Whether a paired screen of the slot is at a venue with a prefecture: widgets need one."""
    cur = await conn.execute(
        "select exists (select 1 from screens s join venues v on v.id = s.venue_id"
        " where s.slot_id = %s and s.paired_at is not null and s.removed_at is null"
        " and v.prefecture is not null)",
        (slot_id,),
    )
    row = await cur.fetchone()
    return bool(row and row[0])
