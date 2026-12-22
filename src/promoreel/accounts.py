"""Accounts: users, the organisation (an advertiser or an owner) each belongs to, the operator's
approval, and one-time passkey links. Functions take `conn` and never commit, nor open a
transaction: psycopg's `conn.transaction()` on an idle connection is a real COMMIT. The caller
owns the transaction."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from psycopg import AsyncConnection

Side = Literal["advertiser", "owner"]
OrgSide = Literal["advertiser", "owner", "both"]
Status = Literal["pending", "active", "rejected", "suspended", "closing", "closed"]
Role = Literal["admin", "member"]

LINK_TTL = timedelta(hours=24)
MIN_CLOSING = timedelta(days=14)  # leaving can be undone (stay) for at least this long
HOUSE_NAME = "Promoreel House"


class AccountError(Exception):
    """The message is user-facing English, for `t()`."""


@dataclass(frozen=True)
class User:
    id: UUID
    email: str
    display_name: str
    operator: bool


@dataclass(frozen=True)
class Org:
    id: UUID
    name: str
    side: OrgSide
    status: Status
    reject_reason: str  # why it was rejected or suspended
    closing_at: datetime | None = None  # when it started leaving

    def has(self, side: Side) -> bool:
        return self.side in (side, "both")

    @property
    def closes_on(self) -> datetime | None:
        """The earliest a leaving organisation is closed."""
        return self.closing_at + MIN_CLOSING if self.closing_at else None

    @property
    def sides(self) -> tuple[Side, ...]:
        return tuple(s for s in ("advertiser", "owner") if self.has(s))


@dataclass(frozen=True)
class SideRequest:
    id: UUID
    org_id: UUID
    org_name: str
    side: Side
    message: str
    status: str
    reject_reason: str
    requested_by: str
    created_at: datetime


@dataclass(frozen=True)
class Member:
    user: User
    role: Role


_USER = "id, email, display_name, operator"
_ORG = "id, name, side, status, reject_reason, closing_at"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _user(r: Any) -> User:
    return User(*r)


def _email(email: str) -> str:
    email = email.strip().lower()
    local, at, domain = email.partition("@")
    if not (local and at and domain):
        raise AccountError("Enter an email address.")
    return email


async def _insert_user(
    conn: AsyncConnection, email: str, display_name: str, operator: bool = False
) -> User:
    cur = await conn.execute(
        f"insert into users (email, display_name, operator) values (%s, %s, %s) "
        f"on conflict (email) do nothing returning {_USER}",
        (email, display_name, operator),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("That email already has an account.")
    return _user(row)


async def sign_up(
    conn: AsyncConnection, *, email: str, display_name: str, org_name: str, side: Side
) -> User:
    """A user, a pending organisation, and the user as its admin."""
    email = _email(email)
    display_name, org_name = display_name.strip(), org_name.strip()
    if not display_name or not org_name or side not in ("advertiser", "owner"):
        raise AccountError("Fill in every required field.")
    user = await _insert_user(conn, email, display_name)
    cur = await conn.execute(
        "insert into orgs (name, side) values (%s, %s) returning id", (org_name, side)
    )
    row = await cur.fetchone()
    assert row
    await conn.execute(
        "insert into org_members (org_id, user_id, role) values (%s, %s, 'admin')",
        (row[0], user.id),
    )
    return user


async def _decide(conn: AsyncConnection, org_id: UUID, by: User, status: str, reason: str) -> Org:
    cur = await conn.execute(
        f"update orgs set status = %s, reject_reason = %s, reviewed_by = %s, reviewed_at = now() "
        f"where id = %s and status = 'pending' returning {_ORG}",
        (status, reason, by.id, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("Already decided.")
    return Org(*row)


async def approve_org(conn: AsyncConnection, org_id: UUID, *, by: User) -> Org:
    return await _decide(conn, org_id, by, "active", "")


async def reject_org(conn: AsyncConnection, org_id: UUID, *, by: User, reason: str) -> Org:
    reason = reason.strip()
    if not reason:
        raise AccountError("Enter a reason.")
    return await _decide(conn, org_id, by, "rejected", reason)


async def suspend_org(conn: AsyncConnection, org_id: UUID, *, by: User, reason: str) -> Org:
    """An active organisation stops doing new business; it signs in read-only."""
    reason = reason.strip()
    if not reason:
        raise AccountError("Enter a reason.")
    cur = await conn.execute(
        "update orgs set status = 'suspended', reject_reason = %s, reviewed_by = %s,"
        f" reviewed_at = now() where id = %s and status = 'active' and not house returning {_ORG}",
        (reason, by.id, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("This organisation can't be suspended now.")
    return Org(*row)


async def apply_again(conn: AsyncConnection, org_id: UUID, name: str) -> Org:
    """A rejected organisation goes back to waiting for approval, under the name given."""
    name = name.strip()
    if not name:
        raise AccountError("Fill in every required field.")
    cur = await conn.execute(
        "update orgs set status = 'pending', name = %s, reject_reason = '', reviewed_by = null,"
        f" reviewed_at = null where id = %s and status = 'rejected' returning {_ORG}",
        (name, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("Already decided.")
    return Org(*row)


async def leave(conn: AsyncConnection, org_id: UUID, at: datetime) -> Org:
    """An active organisation starts leaving: read-only, closed by the sweep once MIN_CLOSING
    has passed and nothing is open."""
    cur = await conn.execute(
        "update orgs set status = 'closing', closing_at = %s"
        f" where id = %s and status = 'active' and not house returning {_ORG}",
        (at, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("Already decided.")
    return Org(*row)


async def stay(conn: AsyncConnection, org_id: UUID) -> Org:
    cur = await conn.execute(
        "update orgs set status = 'active', closing_at = null"
        f" where id = %s and status = 'closing' returning {_ORG}",
        (org_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("Already decided.")
    return Org(*row)


async def reinstate_org(conn: AsyncConnection, org_id: UUID, *, by: User) -> Org:
    cur = await conn.execute(
        "update orgs set status = 'active', reject_reason = '', reviewed_by = %s,"
        f" reviewed_at = now() where id = %s and status = 'suspended' returning {_ORG}",
        (by.id, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("This organisation isn't suspended.")
    return Org(*row)


async def list_orgs(conn: AsyncConnection) -> list[Org]:
    """Pending first, then newest first; not the house, which is the operator's own."""
    cur = await conn.execute(
        f"select {_ORG} from orgs where not house "
        "order by status = 'pending' desc, created_at desc, id"
    )
    return [Org(*r) for r in await cur.fetchall()]


async def count_pending(conn: AsyncConnection) -> tuple[int, int]:
    """Organisations waiting for approval, and requests to add a side."""
    cur = await conn.execute(
        "select (select count(*) from orgs where status = 'pending'),"
        " (select count(*) from side_requests where status = 'pending')"
    )
    row = await cur.fetchone()
    assert row
    return row[0], row[1]


async def org_admins(conn: AsyncConnection) -> dict[UUID, tuple[str, datetime]]:
    """Each organisation's first admin by email, and when the organisation was created."""
    cur = await conn.execute(
        "select distinct on (o.id) o.id, u.email, o.created_at "
        "from orgs o join org_members m on m.org_id = o.id and m.role = 'admin' "
        "join users u on u.id = m.user_id order by o.id, u.email"
    )
    return {r[0]: (r[1], r[2]) for r in await cur.fetchall()}


@dataclass(frozen=True)
class Activity:
    members: int
    slots: int
    sent: int  # IOs the organisation sent as an advertiser
    received: int  # IOs sent to it as an owner
    last_seen: datetime | None  # its members' latest use


async def org_activity(conn: AsyncConnection) -> dict[UUID, Activity]:
    """What each organisation does in the market, for 組織一覧."""
    cur = await conn.execute(
        "select o.id, "
        "(select count(*) from org_members m where m.org_id = o.id), "
        "(select count(*) from slots s where s.org_id = o.id), "
        "(select count(*) from ios i where i.advertiser_id = o.id and i.status <> 'draft'), "
        "(select count(*) from ios i where i.owner_org_id = o.id and i.status <> 'draft'), "
        "(select max(s.last_seen_at) from sessions s join org_members m using (user_id) "
        "where m.org_id = o.id) from orgs o"
    )
    return {r[0]: Activity(*r[1:]) for r in await cur.fetchall()}


async def get_org(conn: AsyncConnection, org_id: UUID) -> Org | None:
    cur = await conn.execute(f"select {_ORG} from orgs where id = %s", (org_id,))
    row = await cur.fetchone()
    return Org(*row) if row else None


async def org_name(conn: AsyncConnection, org_id: UUID) -> str:
    """The organisation's name; "" when there is none."""
    cur = await conn.execute("select name from orgs where id = %s", (org_id,))
    row = await cur.fetchone()
    return row[0] if row else ""


async def house(conn: AsyncConnection) -> Org | None:
    cur = await conn.execute(f"select {_ORG} from orgs where house")
    row = await cur.fetchone()
    return Org(*row) if row else None


async def make_operator(conn: AsyncConnection, email: str) -> User:
    """Creates the user, or flags an existing one that belongs to no organisation, and makes
    the user an admin of the house organisation (made on first use)."""
    email = _email(email)
    user = await get_user_by_email(conn, email)
    if user is None:
        user = await _insert_user(conn, email, "", True)
    else:
        existing, h = await membership(conn, user.id), await house(conn)
        if existing and not (h and existing[0].id == h.id):
            raise AccountError("That user belongs to an organisation.")
        await conn.execute("update users set operator = true where id = %s", (user.id,))
        user = User(user.id, user.email, user.display_name, True)
    await conn.execute(
        "insert into orgs (name, side, status, house) values (%s, 'both', 'active', true) "
        "on conflict (house) where house do nothing",
        (HOUSE_NAME,),
    )
    h = await house(conn)
    assert h
    await conn.execute(
        "insert into org_members (org_id, user_id, role) values (%s, %s, 'admin') "
        "on conflict (org_id, user_id) do update set role = 'admin'",
        (h.id, user.id),
    )
    return user


async def revoke_operator(conn: AsyncConnection, user_id: UUID) -> None:
    """They stay an admin of the house. The lock makes two operators who revoke each other at
    once take turns."""
    await conn.execute("select 1 from orgs where house for no key update")
    cur = await conn.execute("select 1 from users where operator and id <> %s limit 1", (user_id,))
    if await cur.fetchone() is None:
        raise AccountError("There must be at least one operator.")
    await conn.execute("update users set operator = false where id = %s", (user_id,))
    # an organisation they were viewing: the view ends, and is recorded as ended
    await conn.execute("update sessions set viewing = null where user_id = %s", (user_id,))
    await conn.execute(
        "update staff_views set ended_at = now() where staff_id = %s and ended_at is null",
        (user_id,),
    )


_REQ = (
    "r.id, r.org_id, o.name, r.side, r.message, r.status, r.reject_reason, "
    "coalesce(u.email, ''), r.created_at"
)
_REQ_FROM = (
    "side_requests r join orgs o on o.id = r.org_id left join users u on u.id = r.requested_by"
)


async def request_side(
    conn: AsyncConnection, org: Org, side: Side, *, by: User, message: str = ""
) -> SideRequest:
    if org.status != "active":
        raise AccountError("Only an approved organisation can ask.")
    if org.has(side):
        raise AccountError("Your organisation already has that side.")
    cur = await conn.execute(
        "insert into side_requests (org_id, side, message, requested_by) "
        "values (%s, %s, %s, %s) on conflict (org_id) where status = 'pending' "
        "do nothing returning id",
        (org.id, side, message.strip(), by.id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("A request is already waiting for review.")
    cur = await conn.execute(f"select {_REQ} from {_REQ_FROM} where r.id = %s", (row[0],))
    return SideRequest(*(await cur.fetchone() or ()))


async def latest_side_request(conn: AsyncConnection, org_id: UUID) -> SideRequest | None:
    cur = await conn.execute(
        f"select {_REQ} from {_REQ_FROM} where r.org_id = %s order by r.created_at desc limit 1",
        (org_id,),
    )
    row = await cur.fetchone()
    return SideRequest(*row) if row else None


async def list_side_requests(conn: AsyncConnection) -> list[SideRequest]:
    """Pending, oldest first; then the approved and rejected ones."""
    cur = await conn.execute(
        f"select {_REQ} from {_REQ_FROM} order by r.status = 'pending' desc, r.created_at, r.id"
    )
    return [SideRequest(*r) for r in await cur.fetchall()]


async def side_request(conn: AsyncConnection, request_id: UUID) -> SideRequest | None:
    """Any status."""
    cur = await conn.execute(f"select {_REQ} from {_REQ_FROM} where r.id = %s", (request_id,))
    row = await cur.fetchone()
    return SideRequest(*row) if row else None


async def _decide_side(
    conn: AsyncConnection, request_id: UUID, by: User, status: str, reason: str
) -> tuple[UUID, str]:
    cur = await conn.execute(
        "update side_requests set status = %s, reject_reason = %s, reviewed_by = %s, "
        "reviewed_at = now() where id = %s and status = 'pending' returning org_id, side",
        (status, reason, by.id, request_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("Already decided.")
    return row


async def approve_side(conn: AsyncConnection, request_id: UUID, *, by: User) -> Org:
    org_id, _ = await _decide_side(conn, request_id, by, "approved", "")
    cur = await conn.execute(
        f"update orgs set side = 'both' where id = %s and status = 'active' returning {_ORG}",
        (org_id,),
    )
    row = await cur.fetchone()
    if row is None:  # suspended or leaving since it asked
        raise AccountError("This organisation can't take a side now.")
    return Org(*row)


async def reject_side(
    conn: AsyncConnection, request_id: UUID, *, by: User, reason: str
) -> SideRequest:
    reason = reason.strip()
    if not reason:
        raise AccountError("Enter a reason.")
    await _decide_side(conn, request_id, by, "rejected", reason)
    cur = await conn.execute(f"select {_REQ} from {_REQ_FROM} where r.id = %s", (request_id,))
    return SideRequest(*(await cur.fetchone() or ()))


async def create_passkey_link(
    conn: AsyncConnection, user_id: UUID, *, at: datetime | None = None
) -> str:
    """`at` is for tests: when the link is made (default now)."""
    token = secrets.token_urlsafe(32)
    await conn.execute(
        "insert into passkey_links (token_hash, user_id, expires_at) "
        "values (%s, %s, coalesce(%s, now()) + %s)",
        (token_hash(token), user_id, at, LINK_TTL),
    )
    return token


async def peek_passkey_link(conn: AsyncConnection, token: str) -> User | None:
    cur = await conn.execute(
        "select u.id, u.email, u.display_name, u.operator from passkey_links l "
        "join users u on u.id = l.user_id "
        "where l.token_hash = %s and l.used_at is null and l.expires_at > now()",
        (token_hash(token),),
    )
    row = await cur.fetchone()
    return _user(row) if row else None


async def take_passkey_link(conn: AsyncConnection, token: str) -> User:
    cur = await conn.execute(
        "update passkey_links set used_at = now() "
        "where token_hash = %s and used_at is null and expires_at > now() returning user_id",
        (token_hash(token),),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("This link is invalid or has expired.")
    user = await get_user(conn, row[0])
    assert user
    return user


async def create_invite(
    conn: AsyncConnection, org_id: UUID, *, by: User, at: datetime | None = None
) -> str:
    """`at` is for tests: when the invite is made (default now)."""
    token = secrets.token_urlsafe(32)
    await conn.execute(
        "insert into invites (token_hash, org_id, created_by, expires_at) "
        "values (%s, %s, %s, coalesce(%s, now()) + %s)",
        (token_hash(token), org_id, by.id, at, LINK_TTL),
    )
    return token


async def invite_org(conn: AsyncConnection, token: str) -> Org | None:
    """The organisation of an invite that can still be used."""
    cur = await conn.execute(
        "select o.id, o.name, o.side, o.status, o.reject_reason, o.closing_at from invites i "
        "join orgs o on o.id = i.org_id "
        "where i.token_hash = %s and i.used_at is null and i.expires_at > now()",
        (token_hash(token),),
    )
    row = await cur.fetchone()
    return Org(*row) if row else None


async def accept_invite(
    conn: AsyncConnection, token: str, *, email: str, display_name: str
) -> User:
    """A refused email or link writes nothing. Should the invite be taken between the check
    and the update, the user is already inserted: the caller rolls back on AccountError."""
    email = _email(email)
    if await invite_org(conn, token) is None:
        raise AccountError("This link is invalid or has expired.")
    user = await _insert_user(conn, email, display_name.strip())
    cur = await conn.execute(
        "update invites set used_at = now() "
        "where token_hash = %s and used_at is null and expires_at > now() returning org_id",
        (token_hash(token),),
    )
    row = await cur.fetchone()
    if row is None:
        raise AccountError("This link is invalid or has expired.")
    await conn.execute(
        "insert into org_members (org_id, user_id) values (%s, %s)", (row[0], user.id)
    )
    return user


async def list_members(conn: AsyncConnection, org_id: UUID) -> list[Member]:
    """Admins first, then by email."""
    cur = await conn.execute(
        "select u.id, u.email, u.display_name, u.operator, m.role "
        "from org_members m join users u on u.id = m.user_id where m.org_id = %s "
        "order by m.role = 'admin' desc, u.email",
        (org_id,),
    )
    return [Member(_user(r[:4]), r[4]) for r in await cur.fetchall()]


async def _keep_an_admin(conn: AsyncConnection, org_id: UUID, user_id: UUID) -> None:
    """Refuses when nobody but this user is an admin. The lock makes two admins who remove or
    demote each other at once take turns."""
    await conn.execute("select 1 from orgs where id = %s for no key update", (org_id,))
    cur = await conn.execute(
        "select 1 from org_members where org_id = %s and user_id <> %s and role = 'admin' limit 1",
        (org_id, user_id),
    )
    if await cur.fetchone() is None:
        raise AccountError("An organisation needs at least one admin.")


async def set_role(conn: AsyncConnection, org_id: UUID, user_id: UUID, role: Role) -> None:
    """An operator stays an admin of the house. Another organisation's user is left alone."""
    if role == "member":
        await _keep_an_admin(conn, org_id, user_id)
    cur = await conn.execute(  # locked: `make_operator` at the same moment takes its turn
        "select operator from users where id = %s for no key update", (user_id,)
    )
    row = await cur.fetchone()
    if row and row[0]:
        raise AccountError("An operator's role can't be changed here.")
    await conn.execute(
        "update org_members set role = %s where org_id = %s and user_id = %s",
        (role, org_id, user_id),
    )


async def remove_member(conn: AsyncConnection, org_id: UUID, user_id: UUID, *, by: User) -> None:
    """One org per user, so the user goes (credentials and sessions cascade)."""
    if user_id == by.id:
        raise AccountError("You can't remove yourself.")
    cur = await conn.execute("select operator from users where id = %s", (user_id,))
    row = await cur.fetchone()
    if row and row[0]:
        raise AccountError("An operator can't be removed here.")
    await _keep_an_admin(conn, org_id, user_id)
    await conn.execute(
        "delete from users where id = %s and not operator "  # made one just now: stays
        "and id in (select user_id from org_members where org_id = %s)",
        (user_id, org_id),
    )


async def get_user(conn: AsyncConnection, user_id: UUID, *, lock: bool = False) -> User | None:
    """`lock`: waits for a removal under way, and holds off the next one."""
    cur = await conn.execute(
        f"select {_USER} from users where id = %s{' for no key update' if lock else ''}",
        (user_id,),
    )
    row = await cur.fetchone()
    return _user(row) if row else None


async def get_user_by_email(conn: AsyncConnection, email: str) -> User | None:
    cur = await conn.execute(
        f"select {_USER} from users where email = %s", (email.strip().lower(),)
    )
    row = await cur.fetchone()
    return _user(row) if row else None


async def membership(conn: AsyncConnection, user_id: UUID) -> tuple[Org, Role] | None:
    cur = await conn.execute(
        "select o.id, o.name, o.side, o.status, o.reject_reason, o.closing_at, m.role "
        "from org_members m join orgs o on o.id = m.org_id where m.user_id = %s",
        (user_id,),
    )
    row = await cur.fetchone()
    return (Org(*row[:6]), row[6]) if row else None


def refusal(user: User, org: Org | None, role: Role | None) -> str | None:
    """Why this user can't sign in (English, for `t()`), or None. The operator needs no org."""
    if user.operator:
        return None
    if org is None or role is None:
        return "This account has no organisation."
    if org.status == "pending":
        return "Your organisation is waiting for approval."
    if org.status == "closed":
        return "This account has no organisation."
    return None
