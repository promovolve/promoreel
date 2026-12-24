"""Owners: a scan of their slots' screens lands on their scan page, and their server calls
back with a key for a logged-in member. Functions take `conn`, never commit."""

import ipaddress
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from psycopg import AsyncConnection

from datetime import datetime

from promoreel.accounts import Org
from promoreel.screens import hash_secret as _hash


class IntegrationError(ValueError):
    pass


OLD_KEY = "24 hours"  # how long the key before a rotation still works
RUNNING = "Your slots have bookings running. Turn it on when they end."


@dataclass(frozen=True)
class Integration:
    id: UUID
    name: str
    scan_page: str
    old_key_until: datetime | None = None  # org_integration's: while a rotated key still works


def _local(host: str) -> bool:
    """This machine or a private network, where a developer tries the scan page without https."""
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def _check_scan_page(scan_page: str) -> None:
    try:
        url = urlsplit(scan_page)
        host = url.hostname or ""
    except ValueError:
        url, host = None, ""
    if (
        url is None
        or not host
        or not (url.scheme == "https" or (url.scheme == "http" and _local(host)))
        or "#" in scan_page
        or not scan_page.isprintable()
        or " " in scan_page
    ):
        raise IntegrationError("The scan page must be an https URL without a #fragment.")


async def create_integration(
    conn: AsyncConnection, name: str, scan_page: str
) -> tuple[Integration, str]:
    """The owner, and its key: shown once, stored only as a hash."""
    name = name.strip()
    if not name:
        raise IntegrationError("An owner needs a name.")
    _check_scan_page(scan_page)
    key = secrets.token_urlsafe(32)
    cur = await conn.execute(
        "insert into integrations (name, scan_page, key_hash) values (%s, %s, %s) returning id",
        (name, scan_page, _hash(key)),
    )
    row = await cur.fetchone()
    assert row
    return Integration(row[0], name, scan_page), key


async def authenticate_integration(conn: AsyncConnection, key: str) -> Integration | None:
    cur = await conn.execute(
        "select id, name, scan_page from integrations where key_hash = %(key)s "
        "or (old_key_hash = %(key)s and old_key_until > now())",
        {"key": _hash(key)},
    )
    row = await cur.fetchone()
    return Integration(*row) if row else None


async def org_integration(conn: AsyncConnection, org_id: UUID) -> Integration | None:
    cur = await conn.execute(
        "select id, name, scan_page, case when old_key_until > now() then old_key_until end "
        "from integrations where org_id = %s",
        (org_id,),
    )
    row = await cur.fetchone()
    return Integration(*row) if row else None


async def turn_on_integration(
    conn: AsyncConnection, org: Org, scan_page: str
) -> tuple[Integration, str]:
    """The org's owner and its key (shown once). Refused while a booking runs on any of its
    slots: scans route by the slot's live owner, and accepted bookings keep their terms."""
    if not org.has("owner") or org.status != "active":
        raise IntegrationError("Only an active owner can turn the integration on.")
    if await org_integration(conn, org.id):
        raise IntegrationError("The integration is already on.")
    # Both sides lock the slot row: bookings.book reads integration_id FOR KEY SHARE, which waits
    # for this FOR UPDATE and then sees the committed integration_id. The org row lock keeps
    # slots.create_org_slot (FOR SHARE) from adding a slot this update would miss.
    await conn.execute("select 1 from orgs where id = %s for update", (org.id,))
    await conn.execute("select id from slots where org_id = %s for update", (org.id,))
    cur = await conn.execute(
        "select 1 from bookings b join slots s on s.id = b.slot_id "
        "where s.org_id = %s and b.status = 'active' "
        "and b.last_day >= (now() at time zone s.timezone)::date limit 1",
        (org.id,),
    )
    if await cur.fetchone():
        raise IntegrationError(RUNNING)
    r, key = await create_integration(conn, org.name, scan_page)
    await conn.execute("update integrations set org_id = %s where id = %s", (org.id, r.id))
    await conn.execute("update slots set integration_id = %s where org_id = %s", (r.id, org.id))
    return r, key


async def turn_off_integration(conn: AsyncConnection, org: Org, at: datetime) -> None:
    """The org's slots lose the integration and its key stops working; the integration stays
    as a record (scans and coupons used name it). Refused while a booking runs on its slots."""
    await conn.execute("select 1 from orgs where id = %s for update", (org.id,))
    await conn.execute("select id from slots where org_id = %s for update", (org.id,))
    if not await org_integration(conn, org.id):
        raise IntegrationError("The integration is already off.")
    cur = await conn.execute(
        "select 1 from bookings b join slots s on s.id = b.slot_id "
        "where s.org_id = %s and b.status = 'active' "
        "and b.last_day >= (%s at time zone s.timezone)::date limit 1",
        (org.id, at),
    )
    if await cur.fetchone():
        raise IntegrationError("Your slots have bookings running. Turn it off when they end.")
    cur = await conn.execute(
        "select 1 from io_lines l join ios i on i.id = l.io_id join slots s on s.id = l.slot_id"
        " where s.org_id = %s and i.status = 'pending' and (l.offer_title is not null or l.survey)"
        " limit 1",
        (org.id,),
    )
    if await cur.fetchone():
        raise IntegrationError(
            "A coupon or survey on your slots is waiting for an answer. Answer it first."
        )
    await conn.execute(
        "update integrations set org_id = null, key_hash = 'off:' || id, old_key_hash = null, "
        "old_key_until = null where org_id = %s",
        (org.id,),
    )
    await conn.execute("update slots set integration_id = null where org_id = %s", (org.id,))


async def rotate_key(conn: AsyncConnection, integration_id: UUID) -> str:
    """A new key, shown once; the one before it works OLD_KEY longer (or until stop_old_key).
    Rotated again within that time (the new key was lost), the old one, still in use, stays."""
    key = secrets.token_urlsafe(32)
    cur = await conn.execute(
        "update integrations set key_hash = %s, "
        "old_key_hash = case when old_key_until > now() then old_key_hash else key_hash end, "
        "old_key_until = case when old_key_until > now() then old_key_until "
        "else now() + %s::interval end where id = %s returning id",
        (_hash(key), OLD_KEY, integration_id),
    )
    if not await cur.fetchone():
        raise IntegrationError("No such owner.")
    return key


async def stop_old_key(conn: AsyncConnection, integration_id: UUID) -> None:
    await conn.execute(
        "update integrations set old_key_hash = null, old_key_until = null where id = %s",
        (integration_id,),
    )


async def valid_coupons(conn: AsyncConnection, integration_id: UUID) -> int:
    """Coupons members still hold: their use can't be reported once the integration is off."""
    cur = await conn.execute(
        "select count(*) from scans s join short_links l on l.code = s.short_code "
        "join screens sc on sc.id = l.screen_id join slots t on t.id = sc.slot_id "
        "where t.integration_id = %s and s.coupon_until > now() and s.used_at is null",
        (integration_id,),
    )
    return (await cur.fetchone() or (0,))[0]


async def set_scan_page(conn: AsyncConnection, integration_id: UUID, scan_page: str) -> None:
    _check_scan_page(scan_page)
    cur = await conn.execute(
        "update integrations set scan_page = %s where id = %s returning id",
        (scan_page, integration_id),
    )
    if not await cur.fetchone():
        raise IntegrationError("No such owner.")
