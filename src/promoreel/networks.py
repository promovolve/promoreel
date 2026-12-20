"""The addresses each venue screen may connect from: optional, per screen, off by default (no
rows allows all). An owner admin changes a list, every change is logged for the operator, and
`screens.authenticate` checks it. Functions take `conn` and never commit."""

import ipaddress
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from ipaddress import IPv4Network, IPv6Network
from uuid import UUID

from psycopg import AsyncConnection

from promoreel.accounts import User
from promoreel.i18n import TemplateError

REFUSED_SHOWN = 5  # most recent refused addresses shown per screen


class NetworkError(TemplateError):
    pass


class NoScreenError(NetworkError):
    pass


@dataclass(frozen=True)
class ScreenNetworks:
    last_ip: str | None
    networks: list[str]
    refused: list[tuple[str, datetime, int]]  # ip, last, tries


@dataclass(frozen=True)
class Change:
    at: datetime
    slot: str
    screen: str
    action: str
    network: str
    by: str


def normal_ip(host: str) -> str:
    """An address as stored and matched: an IPv4-mapped IPv6 address is its IPv4 one, and an
    IPv6 zone is dropped. ValueError if `host` is not an address."""
    ip = ipaddress.ip_address(host.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ip)


def parse_network(text: str) -> str:
    """An address or a range, IPv4 or IPv6, as typed (full-width too) -> its cidr text. Host bits
    of a range are cleared: 203.0.113.5/24 is 203.0.113.0/24."""
    text = unicodedata.normalize("NFKC", text).strip()
    try:
        if "%" in text:  # an IPv6 zone: local to one machine, and not a cidr
            raise ValueError(text)
        net = ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise NetworkError(
            "Enter an address or a range, like 203.0.113.24 or 203.0.113.0/24."
        ) from None
    if isinstance(net, IPv6Network) and net.prefixlen >= 96 and net.network_address.ipv4_mapped:
        net = IPv4Network((net.network_address.ipv4_mapped, net.prefixlen - 96))
    return str(net)


def _shown(net: IPv4Network | IPv6Network) -> str:
    """A single address without its /32 or /128."""
    return str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)


async def _check_screen(conn: AsyncConnection, slot_id: UUID, screen_id: UUID) -> None:
    cur = await conn.execute(
        "select 1 from screens where id = %s and slot_id = %s and removed_at is null",
        (screen_id, slot_id),
    )
    if not await cur.fetchone():
        raise NoScreenError("No such screen.")


async def _log(
    conn: AsyncConnection, screen_id: UUID, action: str, network: str, by: User, at: datetime
) -> None:
    await conn.execute(
        "insert into screen_network_changes (screen_id, action, network, by_user, at)"
        " values (%s, %s, %s, %s, %s)",
        (screen_id, action, network, by.id, at),
    )


async def add(
    conn: AsyncConnection, slot_id: UUID, screen_id: UUID, text: str, by: User, at: datetime
) -> None:
    """Allows an address or range for a screen of the slot; one already listed changes nothing."""
    network = parse_network(text)
    await _check_screen(conn, slot_id, screen_id)
    cur = await conn.execute(
        "insert into screen_networks (screen_id, network, added_at) values (%s, %s, %s)"
        " on conflict do nothing",
        (screen_id, network, at),
    )
    if cur.rowcount:
        await _log(conn, screen_id, "add", network, by, at)


async def remove(
    conn: AsyncConnection, slot_id: UUID, screen_id: UUID, network: str, by: User, at: datetime
) -> None:
    """Takes an address or range off a screen's list; with none left, every address may connect."""
    network = parse_network(network)
    await _check_screen(conn, slot_id, screen_id)
    cur = await conn.execute(
        "delete from screen_networks where screen_id = %s and network = %s", (screen_id, network)
    )
    if cur.rowcount:
        await _log(conn, screen_id, "remove", network, by, at)


async def of_slot(conn: AsyncConnection, slot_id: UUID) -> dict[UUID, ScreenNetworks]:
    """Each screen's last address, list, and most recent refused addresses (in the slot's local
    time) that its list still refuses."""
    cur = await conn.execute(
        "select s.id, host(s.last_ip),"
        " array(select n.network from screen_networks n where n.screen_id = s.id"
        "  order by n.network)"
        " from screens s where s.slot_id = %s and s.removed_at is null",
        (slot_id,),
    )
    out = {
        sid: ScreenNetworks(ip, [_shown(n) for n in nets], [])
        for sid, ip, nets in await cur.fetchall()
    }
    cur = await conn.execute(
        "select r.screen_id, host(r.ip), r.last_at at time zone l.timezone, r.tries"
        " from screen_refused r join screens s on s.id = r.screen_id"
        " join slots l on l.id = s.slot_id"
        " where s.slot_id = %s and s.removed_at is null"
        " and exists (select 1 from screen_networks n where n.screen_id = r.screen_id)"
        " and not exists (select 1 from screen_networks n"
        "  where n.screen_id = r.screen_id and r.ip <<= n.network)"
        " order by r.last_at desc",
        (slot_id,),
    )
    for sid, ip, last, tries in await cur.fetchall():
        if len(out[sid].refused) < REFUSED_SHOWN:
            out[sid].refused.append((ip, last, tries))
    return out


async def changes(conn: AsyncConnection, limit: int = 50) -> list[Change]:
    """The latest changes to any screen's list, newest first, in each slot's local time."""
    cur = await conn.execute(
        "select c.at at time zone l.timezone, l.name, s.name, c.action, c.network,"
        " coalesce(nullif(u.display_name, ''), u.email, c.by_user::text)"
        " from screen_network_changes c join screens s on s.id = c.screen_id"
        " join slots l on l.id = s.slot_id left join users u on u.id = c.by_user"
        " order by c.at desc, c.id desc limit %s",
        (limit,),
    )
    return [
        Change(at, slot, screen, action, _shown(net), by)
        for at, slot, screen, action, net, by in await cur.fetchall()
    ]
