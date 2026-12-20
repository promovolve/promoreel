"""News for the ニュース widget: the latest headlines of the slot's RSS or Atom feed from the
last day (never the description: a feed often cuts it mid-sentence). The address is the owner's,
so it is fetched only from public addresses (the connection goes to the address that was checked,
not to a second lookup), with no redirects, a time limit and a size cap; screens never ask the
feed."""

import asyncio
import http.client
import ipaddress
import socket
import ssl
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from typing import Any
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit


HEADLINES = 5
FRESH = timedelta(hours=24)  # older news is left out: a feed that stopped shows none
Fetch = Callable[[str], Awaitable[bytes]]


class NewsError(Exception):
    pass


BAD = "This address can't be used."


async def _public(url: str) -> tuple[str, list[str]]:
    """The address and the addresses its host resolves to, if it is http(s) and all are public."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise NewsError(BAD)
    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )  # fmt: skip
    except (OSError, ValueError):
        raise NewsError(BAD) from None
    ips = [f[4][0] for f in found]
    if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
        raise NewsError(BAD)
    return url.strip(), ips


async def check_url(url: str) -> str:
    """The address, if it is http(s) and every address its host resolves to is public."""
    return (await _public(url))[0]


def _child(e: ET.Element, *names: str) -> str:
    """The text of e's first child named one of `names` (any namespace), spaces collapsed."""
    for child in e:
        if child.tag.rsplit("}", 1)[-1] in names:
            return " ".join((child.text or "").split())
    return ""


def _when(e: ET.Element) -> datetime | None:
    """When an RSS item (pubDate) or Atom entry (updated, published) came out; None unreadable."""
    try:
        if rfc822 := _child(e, "pubDate"):
            return parsedate_to_datetime(rfc822)
        return datetime.fromisoformat(_child(e, "updated", "published"))
    except (ValueError, TypeError):
        return None


def parse(body: bytes, now: datetime) -> dict[str, Any] | None:
    """The feed's title and its first HEADLINES items (RSS `item`, Atom `entry`) out within FRESH
    of `now` (an undated one can't show it is): {source, items: [{title, at}]}. None when
    unreadable or nothing is fresh."""
    head = body[:2000].lower()
    if b"<!doctype" in head or b"<!entity" in body.lower():  # no entities: no expansion attacks
        return None
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError, LookupError):  # Shift_JIS, EUC-JP: expat reads neither
        return None
    def named(*names: str) -> list[ET.Element]:
        return [e for e in root.iter() if e.tag.rsplit("}", 1)[-1] in names]

    out = [
        {"title": t, "at": when.isoformat()}
        for e in named("item", "entry")
        if (when := _when(e)) and when.tzinfo and now - when <= FRESH
        and (t := _child(e, "title"))
    ][:HEADLINES]
    source = _child((named("channel", "feed") or [root])[0], "title")
    return {"source": source, "items": out} if out else None


_tls = ssl.create_default_context()


def _connect(ips: list[str], port: int, timeout: float) -> socket.socket:
    """A connection to the first of `ips` that answers: no name is looked up here."""
    for ip in ips[:-1]:
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError:
            pass
    return socket.create_connection((ips[-1], port), timeout)


class _Pinned(http.client.HTTPConnection):
    """Connects to the given addresses; `host` is only the Host header."""

    ips: list[str]

    def connect(self) -> None:
        self.sock = _connect(self.ips, self.port, self.timeout)


class _PinnedTLS(http.client.HTTPSConnection):
    """As _Pinned, with the certificate verified against `host`."""

    ips: list[str]

    def connect(self) -> None:
        sock = _connect(self.ips, self.port, self.timeout)
        self.sock = _tls.wrap_socket(sock, server_hostname=self.host)


async def download(
    url: str, limit: int, seconds: float = 5.0, ips: list[str] | None = None
) -> bytes:
    """GET with no redirects, at most `limit` + 1 bytes (so a larger body shows as larger), all
    within `seconds`: a feed that drips a byte at a time doesn't keep the thread. Connects to
    `ips` (the host's own name when none are given). Checks nothing about the address: `fetch`
    does."""
    parts = urlsplit(url)
    host = parts.hostname or ""

    def get() -> bytes:
        until = time.monotonic() + seconds
        pinned = _PinnedTLS if parts.scheme == "https" else _Pinned
        # the port always: without one http.client reads an IPv6 address's last part as it
        port = parts.port or (443 if parts.scheme == "https" else 80)
        conn = pinned(host, port, timeout=seconds)
        conn.ips = ips or [host]
        try:
            conn.request(
                "GET",
                (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                headers={"User-Agent": "Promoreel", "Connection": "close"},
            )
            r = conn.getresponse()
            if r.status != 200:  # a redirect too: none is followed
                raise HTTPError(url, r.status, "not 200", r.headers, None)
            body = b""
            while len(body) <= limit and (chunk := r.read1(65536)):
                body += chunk
                if time.monotonic() > until:
                    raise TimeoutError("too slow")
            return body[: limit + 1]
        finally:
            conn.close()

    return await asyncio.to_thread(get)


LIMIT = 1_000_000


async def fetch(url: str) -> bytes:
    checked, ips = await _public(url)
    return await download(checked, LIMIT, ips=ips)
