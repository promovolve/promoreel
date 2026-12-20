"""An organization's web sites: the host rules. A site is a host, lowercased, without `www.` and
a port; a public site is https only. A test site (localhost, loopback) keeps its port and may
be http."""

import ipaddress
import re
import unicodedata
from dataclasses import dataclass
import secrets
from collections.abc import Collection
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import bookings, dayparts
from promoreel.accounts import User
from promoreel.i18n import TemplateError

VALUE = "promoreel-site-verification={token}"

REFUSED_SHOWN = 5  # most recent refused sites shown per slot

_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class SiteError(TemplateError):
    pass


@dataclass(frozen=True)
class Site:
    id: UUID
    org_id: UUID
    host: str
    token: str
    added_at: datetime
    verified_at: datetime | None


def _loopback(name: str) -> bool:
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return name == "localhost" or name.endswith(".localhost")


def is_test(host: str) -> bool:
    """A test site: localhost, *.localhost or a loopback address, any port."""
    return _loopback(urlsplit("//" + host).hostname or "")


def parse_host(text: str) -> str:
    """What an owner typed (a host or a url) -> the host as stored. SiteError if it is not a
    site: not https, a port on a public host, or an address that is not loopback."""
    bad = SiteError("Enter a site, like example.com.")
    text = unicodedata.normalize("NFKC", text).strip()
    if "://" not in text:
        text = "https://" + text
    try:
        u = urlsplit(text)
        name, port = u.hostname, u.port
    except ValueError:
        raise bad from None
    if not name or u.scheme not in ("http", "https"):
        raise bad
    if _loopback(name):
        if ":" in name:
            name = f"[{ipaddress.ip_address(name)}]"
        return name if port is None else f"{name}:{port}"
    if u.scheme != "https" or port not in (None, 443):
        raise bad
    try:
        name = name.removeprefix("www.").encode("idna").decode()
    except UnicodeError:
        raise bad from None
    labels = name.split(".")
    if len(labels) < 2 or not all(_LABEL.match(x) for x in labels) or labels[-1].isdigit():
        raise bad
    return name


def origin_host(origin: str) -> str | None:
    """An `Origin` header -> the host as stored, or None for `null`, junk or a non-https public
    origin."""
    if not origin.startswith(("http://", "https://")):
        return None
    try:
        return parse_host(origin)
    except SiteError:
        return None


_COLS = "id, org_id, host, token, added_at, verified_at"


@dataclass(frozen=True)
class Change:
    at: datetime
    org: str
    slot: str | None
    action: str
    host: str
    by: str


async def _log(
    conn: AsyncConnection, site: Site, slot_id: UUID | None, action: str, by: User, at: datetime
) -> None:
    # one change at a time, to commit: ids then follow commit order, so a read that sees a newer
    # change always sees a higher max(id), the site map's version
    await conn.execute("select pg_advisory_xact_lock(hashtext('site_changes'))")
    await conn.execute(
        "insert into site_changes (org_id, site_id, slot_id, action, by_user, at)"
        " values (%s, %s, %s, %s, %s, %s)",
        (site.org_id, site.id, slot_id, action, by.id, at),
    )


async def _site(conn: AsyncConnection, org_id: UUID, site_id: UUID) -> Site:
    cur = await conn.execute(
        f"select {_COLS} from sites where id = %s and org_id = %s and removed_at is null",
        (site_id, org_id),
    )
    row = await cur.fetchone()
    if not row:
        raise SiteError("No such site.")
    return Site(*row)


async def _locked(conn: AsyncConnection, slot_id: UUID, at: datetime) -> None:
    """SiteError if the slot has sales to come or a day waiting to settle."""
    cur = await conn.execute(
        "select timezone from slots where id = %s for update", (slot_id,)
    )
    row = await cur.fetchone()
    assert row
    reason = await dayparts.placement_locked(conn, slot_id, bookings.today_in(row[0], at))
    if reason:
        raise SiteError(
            "This site is locked while a day of a slot's sales waits to settle."
            if "waits" in reason
            else "This site is locked while a slot on it has sales still to come."
        )


async def add(conn: AsyncConnection, org_id: UUID, text: str, by: User, at: datetime) -> Site:
    """Adds a site to the organization; one already live is returned unchanged."""
    host = parse_host(text)
    cur = await conn.execute(
        f"insert into sites (org_id, host, token, added_at) values (%s, %s, %s, %s)"
        f" on conflict (org_id, host) where removed_at is null do nothing returning {_COLS}",
        (org_id, host, secrets.token_urlsafe(24), at),
    )
    row = await cur.fetchone()
    if row:  # new: log it
        site = Site(*row)
        await _log(conn, site, None, "add", by, at)
        return site
    cur = await conn.execute(  # a racing add won: return its site
        f"select {_COLS} from sites where org_id = %s and host = %s and removed_at is null",
        (org_id, host),
    )
    row = await cur.fetchone()
    assert row
    return Site(*row)


async def org_sites(conn: AsyncConnection, org_id: UUID) -> list[Site]:
    cur = await conn.execute(
        f"select {_COLS} from sites where org_id = %s and removed_at is null order by host",
        (org_id,),
    )
    return [Site(*r) for r in await cur.fetchall()]


async def mark_verified(
    conn: AsyncConnection, org_id: UUID, site_id: UUID, by: User, at: datetime
) -> None:
    cur = await conn.execute(
        f"update sites set verified_at = %s where id = %s and org_id = %s and removed_at is null"
        f" returning {_COLS}",
        (at, site_id, org_id),
    )
    row = await cur.fetchone()
    if row:
        await _log(conn, Site(*row), None, "verify", by, at)


async def slot_site_ids(conn: AsyncConnection, slot_id: UUID) -> set[UUID]:
    cur = await conn.execute(
        "select ss.site_id from slot_sites ss join sites s on s.id = ss.site_id"
        " where ss.slot_id = %s and s.removed_at is null",
        (slot_id,),
    )
    return {r[0] for r in await cur.fetchall()}


async def delete(
    conn: AsyncConnection, org_id: UUID, site_id: UUID, by: User, at: datetime
) -> list[UUID]:
    """Removes the site; returns the slots it came off. A non-test site is locked while one of
    its slots has sales to come."""
    site = await _site(conn, org_id, site_id)
    cur = await conn.execute(
        "select slot_id from slot_sites where site_id = %s order by slot_id", (site_id,)
    )
    slots = [r[0] for r in await cur.fetchall()]
    if not is_test(site.host):
        for slot_id in slots:
            await _locked(conn, slot_id, at)
    await conn.execute("delete from slot_sites where site_id = %s", (site_id,))
    await conn.execute("update sites set removed_at = %s where id = %s", (at, site_id))
    await _log(conn, site, None, "delete", by, at)
    return slots


async def set_slot_sites(
    conn: AsyncConnection,
    org_id: UUID,
    slot_id: UUID,
    site_ids: set[UUID],
    by: User,
    at: datetime,
) -> None:
    """The org's sites the slot plays on. Unticking a non-test site is locked while the slot
    has sales to come."""
    cur = await conn.execute(
        "select 1 from slots where id = %s and org_id = %s for update", (slot_id, org_id)
    )
    if not await cur.fetchone():
        raise SiteError("No such site.")
    sites = {s.id: s for s in await org_sites(conn, org_id)}
    if not site_ids <= sites.keys():
        raise SiteError("No such site.")
    have = await slot_site_ids(conn, slot_id)
    off = have - site_ids
    if any(not is_test(sites[i].host) for i in off):
        await _locked(conn, slot_id, at)
    on = sorted(site_ids - have)
    for i in sorted(off):
        await conn.execute(
            "delete from slot_sites where slot_id = %s and site_id = %s", (slot_id, i)
        )
    for i in on:
        await conn.execute(
            "insert into slot_sites (slot_id, site_id, added_at) values (%s, %s, %s)",
            (slot_id, i, at),
        )
    # all row writes first: _log holds an advisory lock to commit, and a row write after it can
    # deadlock with a delete that holds the row and waits for that lock
    for i in sorted(off):
        await _log(conn, sites[i], slot_id, "untick", by, at)
    for i in on:
        await _log(conn, sites[i], slot_id, "tick", by, at)


async def hosts_at(
    conn: AsyncConnection, slot_ids: Collection[UUID] | None
) -> tuple[int, dict[UUID, frozenset[str]]]:
    """The hosts each slot plays on (None: every web slot; an empty one too), with the version of
    the site changes they reflect, read in one snapshot."""
    cur = await conn.execute(
        "select (select coalesce(max(id), 0) from site_changes), l.id, s.host,"
        " s.verified_at is not null from slots l"
        " left join slot_sites ss on ss.slot_id = l.id"
        " left join sites s on s.id = ss.site_id and s.removed_at is null"
        " where case when %(ids)s::uuid[] is null then l.placement = 'page'"
        " else l.id = any(%(ids)s) end",
        {"ids": None if slot_ids is None else list(slot_ids)},
    )
    rows = await cur.fetchall()
    out: dict[UUID, set[str]] = {}
    for _, sid, host, verified in rows:
        hosts = out.setdefault(sid, set())
        if host is not None and (verified or is_test(host)):
            hosts.add(host)
    return (rows[0][0] if rows else 0), {k: frozenset(v) for k, v in out.items()}


async def slot_hosts(conn: AsyncConnection, slot_id: UUID) -> frozenset[str]:
    return (await hosts_at(conn, [slot_id]))[1].get(slot_id, frozenset())


async def shown_hosts(conn: AsyncConnection, slot_ids: Collection[UUID]) -> dict[UUID, list[str]]:
    """The verified, non-test sites each slot plays on, by host: what advertisers see."""
    cur = await conn.execute(
        "select ss.slot_id, s.host from slot_sites ss join sites s on s.id = ss.site_id"
        " where ss.slot_id = any(%s) and s.removed_at is null and s.verified_at is not null"
        " order by s.host",
        (list(slot_ids),),
    )
    out: dict[UUID, list[str]] = {}
    for slot_id, host in await cur.fetchall():
        if not is_test(host):
            out.setdefault(slot_id, []).append(host)
    return out


REFUSED_KEPT = 20  # refused sites kept per slot


async def record_refused(conn: AsyncConnection, refused: list[tuple[UUID, str, datetime]]) -> None:
    """Notes refused origins, a batch at a time: each (slot, origin) once, `tries` up by its count
    and `last_at` the latest; then each slot touched keeps only its most recent REFUSED_KEPT."""
    seen: dict[tuple[UUID, str], tuple[int, datetime]] = {}
    for slot, origin, at in refused:
        n, last = seen.get((slot, origin), (0, at))
        seen[slot, origin] = (n + 1, max(last, at))
    for (slot, origin), (n, last) in sorted(seen.items()):
        await conn.execute(
            "insert into slot_site_refused (slot_id, origin, last_at, tries)"
            " values (%s, %s, %s, %s)"
            " on conflict (slot_id, origin) do update"
            " set tries = slot_site_refused.tries + excluded.tries,"
            " last_at = greatest(slot_site_refused.last_at, excluded.last_at)",
            (slot, origin, last, n),
        )
    if seen:
        await conn.execute(
            "delete from slot_site_refused r where r.slot_id = any(%s)"
            " and (r.slot_id, r.origin) not in"
            " (select slot_id, origin from (select slot_id, origin, row_number() over"
            " (partition by slot_id order by last_at desc, origin) n from slot_site_refused"
            " where slot_id = any(%s)) k where n <= %s)",
            ([s for s, _ in seen], [s for s, _ in seen], REFUSED_KEPT),
        )


async def refused(conn: AsyncConnection, slot_id: UUID) -> list[tuple[str, datetime, int]]:
    """The most recent refused sites (in the slot's local time) that `slot_hosts` still refuses."""
    hosts = await slot_hosts(conn, slot_id)
    cur = await conn.execute(
        "select r.origin, r.last_at at time zone l.timezone, r.tries"
        " from slot_site_refused r join slots l on l.id = r.slot_id"
        " where r.slot_id = %s order by r.last_at desc",
        (slot_id,),
    )
    rows = [r for r in await cur.fetchall() if origin_host(r[0]) not in hosts]
    return rows[:REFUSED_SHOWN]


async def changes(conn: AsyncConnection, limit: int = 50) -> list[Change]:
    """The latest changes to any site or slot's sites, newest first; `at` is an instant."""
    cur = await conn.execute(
        "select c.at, o.name, l.name, c.action, s.host,"
        " coalesce(nullif(u.display_name, ''), u.email, c.by_user::text)"
        " from site_changes c join sites s on s.id = c.site_id join orgs o on o.id = c.org_id"
        " left join slots l on l.id = c.slot_id left join users u on u.id = c.by_user"
        " order by c.at desc, c.id desc limit %s",
        (limit,),
    )
    return [Change(*r) for r in await cur.fetchall()]
