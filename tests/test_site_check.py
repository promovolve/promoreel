import socket
from types import SimpleNamespace

import httpx
import pytest

from promoreel.site_check import check

V = "promoreel-site-verification=T"


def fakes(answer=(404, ""), records=(), addrs=("93.184.216.34",)):
    calls = []

    def pick(value, host):  # one value for every host, or one per host
        return value[host] if isinstance(value, dict) else value

    async def resolve(host):
        found = pick(addrs, host)
        if isinstance(found, Exception):
            raise found
        return list(found)

    async def get(ip, host):
        calls.append(("get", ip, host))
        got = pick(answer, host)
        if isinstance(got, Exception):
            raise got
        return got

    async def txt(name):
        calls.append(("txt", name))
        return list(records)

    return {"resolve": resolve, "get": get, "txt": txt}, calls


@pytest.mark.parametrize("answer, records, state", [
    ((200, "  promoreel-site-verification=T \n"), (), "present"),
    ((200, "promoreel-site-verification=other"), (), "foreign"),
    ((404, ""), ("promoreel-site-verification=other",), "foreign"),
    ((404, ""), (), "missing"),
    ((200, "<html>Page not found</html>"), (), "missing"),  # a soft-404
    ((302, ""), (), "missing"),
    ((302, ""), (V,), "present"),
    ((404, ""), ("v=spf1 -all", V), "present"),
    ((200, "promoreel-site-verification=other"), (V,), "present"),
    (httpx.ConnectError("refused"), (), "unreachable"),
    (httpx.ReadTimeout("slow"), (), "unreachable"),
    (httpx.ConnectError("refused"), (V,), "present"),
    (httpx.ConnectError("refused"), ("promoreel-site-verification=other",), "foreign"),
])
async def test_the_state_a_site_is_in(answer, records, state):
    kw, calls = fakes(answer, records)
    assert await check("example.com", "T", **kw) == state
    assert calls[0] == ("get", "93.184.216.34", "example.com")


async def test_the_file_wins_without_asking_dns():
    kw, calls = fakes((200, V))
    assert await check("example.com", "T", **kw) == "present"
    assert calls == [("get", "93.184.216.34", "example.com")]


async def test_txt_is_asked_at_the_promoreel_name():
    kw, calls = fakes((404, ""), (V,))
    assert await check("shop.example.jp", "T", **kw) == "present"
    assert calls[-1] == ("txt", "_promoreel.shop.example.jp")


async def test_txt_chunks_and_quotes(monkeypatch):
    async def resolve(name, rdtype, **kw):
        assert (name, rdtype) == ("_promoreel.example.com", "TXT")
        return [SimpleNamespace(strings=(b'"promoreel-site-verif', b'ication=T"'))]

    monkeypatch.setattr("dns.asyncresolver.resolve", resolve)
    kw, _ = fakes((404, ""))
    del kw["txt"]  # the real TXT reader, over a fake resolver
    assert await check("example.com", "T", **kw) == "present"


async def test_no_txt_record_is_not_unreachable(monkeypatch):
    import dns.resolver

    async def resolve(name, rdtype, **kw):
        raise dns.resolver.NXDOMAIN

    monkeypatch.setattr("dns.asyncresolver.resolve", resolve)
    kw, _ = fakes((404, ""))
    del kw["txt"]
    assert await check("example.com", "T", **kw) == "missing"


async def test_a_byte_order_mark_does_not_hide_the_file(monkeypatch):
    real = httpx.AsyncClient
    body = b"\xef\xbb\xbf" + V.encode()

    def ok(request):
        return httpx.Response(200, stream=httpx.ByteStream(body))

    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(ok), **kw),
    )
    kw, _ = fakes()
    del kw["get"]
    assert await check("example.com", "T", **kw) == "present"


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "100.64.0.1",
    "192.168.0.1", "224.0.0.1", "0.0.0.0", "::ffff:127.0.0.1", "fe80::1",
    "64:ff9b::a00:1", "2002:a00:1::",  # NAT64 and 6to4 wrapping 10.0.0.1
    "64:ff9b:1::a00:1", "fec0::1",  # local-use NAT64, site-local
])
async def test_a_private_address_is_never_fetched(ip):
    async def get(ip, host):
        pytest.fail("fetched a private address")

    for addrs in ([ip], ["93.184.216.34", ip]):  # alone, or mixed with a public one
        kw, _ = fakes(addrs=addrs)
        kw["get"] = get
        assert await check("example.com", "T", **kw) == "unreachable"


async def test_a_host_that_does_not_resolve_is_unreachable():
    kw, calls = fakes(addrs=socket.gaierror("no such host"))
    assert await check("example.com", "T", **kw) == "unreachable"
    assert [c for c in calls if c[0] == "get"] == []


PUBLIC = "93.184.216.34"
WWW = "www.example.com"


@pytest.mark.parametrize("apex", [(301, ""), httpx.ConnectError("no apex certificate")])
async def test_a_www_site_is_found_at_www(apex):
    kw, calls = fakes({"example.com": apex, WWW: (200, V)})
    assert await check("example.com", "T", **kw) == "present"
    assert ("get", PUBLIC, WWW) in calls


async def test_the_apex_file_wins_without_asking_www():
    kw, calls = fakes({"example.com": (200, V), WWW: (200, V)})
    assert await check("example.com", "T", **kw) == "present"
    assert calls == [("get", PUBLIC, "example.com")]


async def test_a_private_www_is_never_fetched():
    kw, calls = fakes((404, ""), addrs={"example.com": [PUBLIC], WWW: ["10.0.0.1"]})
    assert await check("example.com", "T", **kw) == "missing"  # the apex answered
    assert [c for c in calls if c[0] == "get"] == [("get", PUBLIC, "example.com")]


async def test_unreachable_needs_both_to_fail():
    no_www = socket.gaierror("no www")
    kw, _ = fakes(httpx.ConnectError("refused"), addrs={"example.com": [PUBLIC], WWW: no_www})
    assert await check("example.com", "T", **kw) == "unreachable"
    kw, _ = fakes({"example.com": httpx.ConnectError("refused"), WWW: (404, "")})
    assert await check("example.com", "T", **kw) == "missing"
    kw, _ = fakes({"example.com": (404, ""), WWW: (200, "promoreel-site-verification=x")})
    assert await check("example.com", "T", **kw) == "foreign"
