"""Does an owner control a site? Its well-known file or a DNS TXT record says so.

Runs from inside the cluster on a host an owner typed, so the fetch connects only to the public
address it resolved itself (no redirect, no second lookup): never Promoreel's own network.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from typing import Literal

import dns.asyncresolver
import dns.exception
import httpx

type State = Literal["present", "foreign", "missing", "unreachable"]

PREFIX = "promoreel-site-verification="
TIMEOUT = 5
MAX_BYTES = 4096
# NAT64 and 6to4 wrap an IPv4 address, private ones included; is_global calls them global
TUNNELS = tuple(
    ipaddress.ip_network(n)
    for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "fec0::/10")  # fec0: site-local
)


async def _resolve(host: str) -> list[str]:
    async with asyncio.timeout(TIMEOUT):
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def _get(ip: str, host: str) -> tuple[int, str]:
    """GET https://<host>/.well-known/promoreel.txt from `ip`; the certificate is checked
    against `host`, sent as SNI (httpcore's `sni_hostname`) and as the `Host` header."""
    url = httpx.URL(scheme="https", host=ip, path="/.well-known/promoreel.txt")
    async with asyncio.timeout(TIMEOUT), httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
        async with c.stream("GET", url, headers={"Host": host, "Accept-Encoding": "identity"},
                            follow_redirects=False, extensions={"sni_hostname": host}) as r:
            body = b""
            async for chunk in r.aiter_raw():  # bytes on the wire: no decompression bomb
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return r.status_code, body[:MAX_BYTES].decode("utf-8-sig", "replace")


async def _txt(name: str) -> list[str]:
    try:
        answer = await dns.asyncresolver.resolve(name, "TXT", lifetime=TIMEOUT)
    except dns.exception.DNSException:  # NXDOMAIN, no answer, timeout: no records
        return []
    return [b"".join(r.strings).decode("utf-8", "replace") for r in answer]


def _public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    # is_global already excludes 100.64.0.0/10
    return ip.is_global and not ip.is_multicast and not any(ip in n for n in TUNNELS)


async def _file(
    host: str,
    resolve: Callable[[str], Awaitable[list[str]]],
    get: Callable[[str, str], Awaitable[tuple[int, str]]],
) -> str | None:
    """The file's trimmed body, "" if it isn't a 200 (a 3xx is not followed), None if it
    couldn't be fetched (no lookup, a non-public address, timeout, TLS, refused)."""
    try:
        addrs = await resolve(host)
        if not addrs or not all(_public(a) for a in addrs):
            return None
        # ponytail: first address only; try the rest if IPv6-first hosts fail from the pods
        status, body = await get(addrs[0], host)
    except (OSError, ValueError, httpx.HTTPError):
        return None
    return body.strip() if status == 200 else ""


async def check(
    host: str,
    token: str,
    *,
    resolve: Callable[[str], Awaitable[list[str]]] = _resolve,
    get: Callable[[str, str], Awaitable[tuple[int, str]]] = _get,
    txt: Callable[[str], Awaitable[list[str]]] = _txt,
) -> State:
    want = PREFIX + token
    seen: list[str] = []  # what the files and the TXT records say
    for name in (host, f"www.{host}"):  # a site drops www., but many answer only at www.
        body = await _file(name, resolve, get)
        if body == want:
            return "present"
        if body is not None:
            seen.append(body)
    fetched = bool(seen)
    seen += [r.strip().strip('"') for r in await txt(f"_promoreel.{host}")]
    if want in seen:
        return "present"
    if any(v.startswith(PREFIX) for v in seen):
        return "foreign"
    return "missing" if fetched else "unreachable"
