from datetime import UTC, date, datetime

import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, bookings, sites
from promoreel.sites import SiteError, is_test, origin_host, parse_host
from test_ios import _sha, by_the_month, market

NOW = datetime(2026, 12, 1, 3, tzinfo=UTC)


@pytest.mark.parametrize("typed, host", [
    ("example.com", "example.com"), ("https://www.Example.com/page?x=1", "example.com"),
    ("ｅｘａｍｐｌｅ．ｃｏｍ", "example.com"), ("shop.example.jp", "shop.example.jp"),
    ("例え.jp", "xn--r8jz45g.jp"), ("http://localhost:8799/test.html", "localhost:8799"),
    ("127.0.0.1:8000", "127.0.0.1:8000"),
])
def test_a_typed_site_is_its_host(typed, host):
    assert parse_host(typed) == host


@pytest.mark.parametrize("typed", ["", "http://example.com", "https://example.com:8443",
                                   "ftp://example.com", "exa mple.com", "10.0.0.1"])
def test_not_a_site(typed):
    with pytest.raises(SiteError):
        parse_host(typed)


def test_test_sites():
    assert is_test("localhost:8799") and is_test("app.localhost") and is_test("127.0.0.1:80")
    assert is_test("[::1]:3000") and not is_test("example.com")


@pytest.mark.parametrize("origin, host", [
    ("https://WWW.Example.com", "example.com"), ("https://example.com:443", "example.com"),
    ("https://example.com:8443", None), ("http://example.com", None), ("null", None),
    ("http://localhost:8799", "localhost:8799"), ("garbage", None),
    ("example.com", None), ("garbage.txt", None),
])
def test_origin_host(origin, host):
    assert origin_host(origin) == host


async def _setup(pool):
    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
    return m, by


async def test_add_lists_and_deletes_a_site(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        s = await sites.add(conn, m.owner.id, "https://www.example.com", by, NOW)
        assert s.host == "example.com" and len(s.token) >= 32
        assert (await sites.add(conn, m.owner.id, "example.com", by, NOW)).id == s.id
        assert [x.id for x in await sites.org_sites(conn, m.owner.id)] == [s.id]
        assert await sites.delete(conn, m.owner.id, s.id, by, NOW) == []
        assert await sites.org_sites(conn, m.owner.id) == []
        assert [c.action for c in await sites.changes(conn)] == ["delete", "add"]


async def test_only_verified_or_test_sites_play(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        a = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        b = await sites.add(conn, m.owner.id, "http://localhost:8799", by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {a.id, b.id}, by, NOW)
        assert await sites.slot_hosts(conn, m.slot.id) == {"localhost:8799"}
        await sites.mark_verified(conn, m.owner.id, a.id, by, NOW)
        assert await sites.slot_hosts(conn, m.slot.id) == {"example.com", "localhost:8799"}
        _, hosts = await sites.hosts_at(conn, None)
        assert hosts[m.slot.id] == {"example.com", "localhost:8799"}
        assert await sites.shown_hosts(conn, [m.slot.id]) == {m.slot.id: ["example.com"]}


async def test_unticking_or_deleting_waits_for_sales(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        a = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        b = await sites.add(conn, m.owner.id, "localhost:8799", by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {a.id, b.id}, by, NOW)
        await by_the_month(conn, m.slot.id)
        await bookings.book(conn, m.slot.id, await _sha(conn, m), date(2027, 1, 1),
                            date(2027, 1, 31))
        with pytest.raises(SiteError, match="locked"):
            await sites.set_slot_sites(conn, m.owner.id, m.slot.id, set(), by, NOW)
        with pytest.raises(SiteError, match="locked"):
            await sites.delete(conn, m.owner.id, a.id, by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {a.id}, by, NOW)
        assert await sites.slot_site_ids(conn, m.slot.id) == {a.id}


async def test_another_orgs_site_cannot_be_ticked(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        other = await sites.add(conn, m.kiosk.id, "example.com", by, NOW)
        with pytest.raises(SiteError, match="No such site."):
            await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {other.id}, by, NOW)


async def test_another_orgs_site_cannot_be_verified(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        s = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        await sites.mark_verified(conn, m.kiosk.id, s.id, by, NOW)
        assert (await sites.org_sites(conn, m.owner.id))[0].verified_at is None


async def test_adding_twice_returns_one_site(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        a = await sites.add(conn, m.owner.id, "dup.example", by, NOW)
        b = await sites.add(conn, m.owner.id, "dup.example", by, NOW)
        assert a.id == b.id
        cur = await conn.execute("select count(*) from site_changes where site_id = %s", (a.id,))
        assert (await cur.fetchone()) == (1,)


async def test_refused_shows_what_is_still_refused(pool: AsyncConnectionPool) -> None:
    m, by = await _setup(pool)
    async with pool.connection() as conn:
        a = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        await sites.mark_verified(conn, m.owner.id, a.id, by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {a.id}, by, NOW)
        for o in ("https://blog.example.com", "https://example.com"):
            await conn.execute(
                "insert into slot_site_refused values (%s, %s, %s, 2)", (m.slot.id, o, NOW)
            )
        assert [r[0] for r in await sites.refused(conn, m.slot.id)] == ["https://blog.example.com"]
