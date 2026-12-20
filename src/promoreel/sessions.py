"""Cookie sessions: the browser holds a random token, the database only its hash."""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection

from promoreel.accounts import Org, Role, User, get_org, get_user, membership, refusal, token_hash

COOKIE = "promoreel_session"
IDLE = timedelta(days=14)
MAX_AGE = timedelta(days=90)  # from sign-in, however much it is used

ActiveSide = Literal["operator", "advertiser", "owner"]


@dataclass(frozen=True)
class Session:
    token: str
    user: User
    org: Org | None
    role: Role | None
    side: ActiveSide | None
    sides: tuple[ActiveSide, ...]
    viewing: bool = False  # staff viewing `org` read-only (view-as): nothing it sends is done
    read_only: bool = False  # its org is suspended or leaving: it sees, it changes nothing


async def create(conn: AsyncConnection, user_id: UUID, *, at: datetime | None = None) -> str:
    """`at` is for tests: when the session starts (default now)."""
    token = secrets.token_urlsafe(32)
    await conn.execute(
        "insert into sessions (token_hash, user_id, created_at, last_seen_at) "
        "values (%s, %s, coalesce(%s, now()), coalesce(%s, now()))",
        (token_hash(token), user_id, at, at),
    )
    return token


async def resolve(
    conn: AsyncConnection, token: str, *, at: datetime | None = None
) -> Session | None:
    """None when unknown, idle past IDLE, older than MAX_AGE, or the account may not sign in
    (now)."""
    cur = await conn.execute(
        "update sessions set last_seen_at = coalesce(%s, now()) "
        "where token_hash = %s and last_seen_at > coalesce(%s, now()) - %s "
        "and created_at > coalesce(%s, now()) - %s "
        "returning user_id, side, viewing",
        (at, token_hash(token), at, IDLE, at, MAX_AGE),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    user = await get_user(conn, row[0])
    if user is None:
        return None
    m = await membership(conn, user.id)
    org, role = m if m else (None, None)
    if refusal(user, org, role) is not None:
        return None
    # Staff run the market on the operator side, and work as the house organisation (advertiser
    # and owner) on its other two: to try the market, or to run their own screens.
    read_only = bool(org and org.status in ("suspended", "closing"))
    acts = org and (org.status == "active" or read_only)
    own: tuple[ActiveSide, ...] = org.sides if org and acts else ()
    sides: tuple[ActiveSide, ...] = ("operator", *own) if user.operator else own
    viewing = await get_org(conn, row[2]) if user.operator and row[2] else None
    if viewing and viewing.status == "active":  # view-as: its pages, as its admin sees them
        org, role, sides = viewing, "admin", viewing.sides
    else:
        viewing = None
    side = row[1] if row[1] in sides else (sides[0] if sides else None)
    return Session(
        token, user, org, role, side, sides, viewing is not None, read_only and viewing is None
    )


async def start_view(conn: AsyncConnection, token: str, staff: User, org_id: UUID) -> bool:
    """Staff view an active organisation's pages read-only; the view is recorded. False when
    there is no such organisation, or it isn't active."""
    cur = await conn.execute(
        "update sessions set viewing = o.id, side = null from orgs o "
        "where token_hash = %s and o.id = %s and o.status = 'active' returning o.id",
        (token_hash(token), org_id),
    )
    if await cur.fetchone() is None:
        return False
    await conn.execute(
        "insert into staff_views (staff_id, org_id) values (%s, %s)", (staff.id, org_id)
    )
    return True


async def end_view(conn: AsyncConnection, token: str, staff: User) -> None:
    """Back to the operator side; the open view is closed."""
    cur = await conn.execute(
        "with was as (select token_hash, viewing from sessions "
        "where token_hash = %s and viewing is not null for update) "
        "update sessions s set viewing = null, side = 'operator' from was "
        "where s.token_hash = was.token_hash returning was.viewing",
        (token_hash(token),),
    )
    if row := await cur.fetchone():
        await conn.execute(
            "update staff_views set ended_at = now() where staff_id = %s and org_id = %s "
            "and ended_at is null",
            (staff.id, row[0]),
        )


@dataclass(frozen=True)
class View:
    staff: str
    org: str
    started_at: datetime
    ended_at: datetime | None


async def recent_views(conn: AsyncConnection, limit: int = 50) -> list[View]:
    """Who viewed which organisation, newest first."""
    cur = await conn.execute(
        "select u.email, o.name, v.started_at, v.ended_at from staff_views v "
        "join users u on u.id = v.staff_id join orgs o on o.id = v.org_id "
        "order by v.started_at desc, v.id desc limit %s",
        (limit,),
    )
    return [View(*r) for r in await cur.fetchall()]


async def set_side(conn: AsyncConnection, token: str, side: ActiveSide) -> None:
    await conn.execute(
        "update sessions set side = %s where token_hash = %s", (side, token_hash(token))
    )


async def end(conn: AsyncConnection, token: str) -> None:
    await conn.execute("delete from sessions where token_hash = %s", (token_hash(token),))
