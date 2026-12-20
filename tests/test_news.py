import socket
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from promoreel import news

NOW = datetime(2026, 12, 17, 3, tzinfo=UTC)


def rss(at: datetime) -> bytes:
    """Six items, all published at `at`, each with a description."""
    date = format_datetime(at)
    return (
        b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>T</title>'
        + b"".join(
            f"<item><title>見出し{i}</title><description>説明{i}</description>"
            f"<pubDate>{date}</pubDate></item>".encode()
            for i in range(1, 7)
        )
        + b"</channel></rss>"
    )


ATOM = (
    '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>'
    "<entry><title>一</title><summary>&lt;p&gt;要約 &amp;  続き&lt;/p&gt;</summary>"
    "<updated>2026-12-17T11:00:00+09:00</updated></entry>"
    "<entry><title>二</title><published>2026-12-16T12:00:00Z</published></entry></feed>"
).encode()


def test_parse_rss_and_atom() -> None:
    got = news.parse(rss(NOW), NOW)
    assert got is not None and got["source"] == "T"
    assert got["items"][0] == {"title": "見出し1", "at": "2026-12-17T03:00:00+00:00"}
    assert [i["title"] for i in got["items"]] == [f"見出し{n}" for n in range(1, 6)]
    atom = news.parse(ATOM, NOW)
    assert atom is not None and atom["source"] == "A"
    assert [i["title"] for i in atom["items"]] == ["一", "二"]
    assert news.parse(b"not xml", NOW) is None and news.parse(b"<html><body/></html>", NOW) is None


def test_news_older_than_a_day_or_undated_is_dropped() -> None:
    old = rss(NOW - timedelta(hours=24, seconds=1))
    assert news.parse(old, NOW) is None  # a feed that stopped: no news, not old news
    later = news.parse(ATOM, NOW + timedelta(hours=12))
    assert later is not None and [i["title"] for i in later["items"]] == ["一"]  # 二: over a day
    undated = b"<rss><channel><item><title>x</title></item></channel></rss>"
    assert news.parse(undated, NOW) is None
    bad = b"<rss><channel><item><title>x</title><pubDate>soon</pubDate></item></channel></rss>"
    assert news.parse(bad, NOW) is None


def test_doctype_is_refused() -> None:
    body = (
        b'<!DOCTYPE x [<!ENTITY a "b">]>'
        b"<rss><channel><item><title>&a;</title></item></channel></rss>"
    )
    assert news.parse(body, NOW) is None


async def test_private_addresses_are_refused() -> None:
    for u in (
        "file:///etc/passwd", "http://127.0.0.1/f", "http://10.0.0.1/f", "http://[::1]/f",
        "http://169.254.169.254/f", "http://localhost/f", "ftp://93.184.216.34/f", "https:///f",
    ):  # fmt: skip
        with pytest.raises(news.NewsError):
            await news.check_url(u)
    assert await news.check_url("https://93.184.216.34/feed") == "https://93.184.216.34/feed"


async def test_redirects_are_not_followed() -> None:
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            asked.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(OSError):  # urllib's HTTPError is one
            await news.download(f"http://127.0.0.1:{server.server_port}/feed", 1000)
    finally:
        server.shutdown()
    assert asked == ["/feed"]


def test_a_shift_jis_feed_reads_empty() -> None:
    body = '<?xml version="1.0" encoding="Shift_JIS"?><rss><channel><item><title>見出し</title>'
    body += "</item></channel></rss>"
    assert news.parse(body.encode("shift_jis"), NOW) is None


async def test_a_dripping_feed_is_cut_off() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            for _ in range(50):  # a byte every 0.1 s: no single read waits long
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            await news.download(f"http://127.0.0.1:{server.server_port}/feed", 1000, seconds=0.5)
    finally:
        server.shutdown()
    assert time.monotonic() - started < 2


async def test_fetch_connects_to_the_checked_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host that answers a public address when checked and a private one afterwards (DNS
    rebinding) is still reached at the public one, as itself: Host and the TLS name are its."""
    answers = ["93.184.216.34"]
    lookups: list[str] = []
    connected: list[tuple[str, int]] = []
    requests: list[bytes] = []
    tls_names: list[str] = []

    def getaddrinfo(host: str, port: int, *args: object, **kwargs: object) -> list[tuple]:
        lookups.append(host)
        ip = answers.pop(0) if answers else "10.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    def create_connection(address: tuple[str, int], *args: object, **kwargs: object):
        connected.append(address)
        ours, theirs = socket.socketpair()

        def serve() -> None:
            got = b""
            while b"\r\n\r\n" not in got:
                got += theirs.recv(65536)
            requests.append(got)
            theirs.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nfeed")
            theirs.close()

        threading.Thread(target=serve, daemon=True).start()
        return ours

    class Tls:
        def wrap_socket(self, sock: socket.socket, server_hostname: str) -> socket.socket:
            tls_names.append(server_hostname)
            return sock

    assert news._tls.check_hostname and news._tls.verify_mode == ssl.CERT_REQUIRED
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(news, "_tls", Tls(), raising=False)

    assert await news.fetch("https://feed.example/rss?a=1") == b"feed"
    assert connected == [("93.184.216.34", 443)] and tls_names == ["feed.example"]
    assert requests[0].startswith(b"GET /rss?a=1 HTTP/1.1\r\n")
    assert b"\r\nHost: feed.example\r\n" in requests[0]

    answers.append("93.184.216.34")
    assert await news.fetch("http://feed.example:8080/rss") == b"feed"
    assert connected[1:] == [("93.184.216.34", 8080)] and tls_names == ["feed.example"]
    assert b"\r\nHost: feed.example:8080\r\n" in requests[1]
    assert lookups == ["feed.example"] * 2  # one lookup a fetch: the check's

    answers.append("2606:4700::1111")  # an IPv6 address with no port: its last part isn't one
    assert await news.fetch("https://[2606:4700::1111]/rss") == b"feed"
    assert connected[2:] == [("2606:4700::1111", 443)] and tls_names[1:] == ["2606:4700::1111"]
    assert b"\r\nHost: [2606:4700::1111]\r\n" in requests[2]

    with pytest.raises(news.NewsError):  # private when checked: refused, nothing connects
        await news.fetch("http://feed.example/rss")
    assert len(connected) == 3
