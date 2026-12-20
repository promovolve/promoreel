import html
from datetime import date

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, site_map, sites
from test_account_routes import login
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import _sha, by_the_month, market  # pyright: ignore[reportPrivateUsage]
from test_sites import NOW

H = {"HX-Request": "true"}


async def _mine(pool: AsyncConnectionPool, org_id: object) -> list[sites.Site]:
    async with pool.connection() as conn:
        return await sites.org_sites(conn, org_id)  # type: ignore[arg-type]


async def test_an_owner_admin_adds_verifies_and_deletes_a_site(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = await market(pool, sited=False)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post("/settings/sites", data={"host": "https://www.Example.com/x"})
    assert (r.status_code, r.headers["location"]) == (303, "/settings/sites#example.com")
    (s,) = await _mine(pool, m.owner.id)
    page = (await ui_at.get("/settings/sites")).text
    assert "example.com" in page and "Not verified" in page
    assert f"promoreel-site-verification={s.token}" in page
    assert "/.well-known/promoreel.txt" in page and "_promoreel.example.com" in page
    r = await ui_at.post("/settings/sites", data={"host": "http://example.com"}, headers=H)
    assert r.status_code == 400 and "Enter a site, like example.com." in r.text

    async def present(host: str, token: str) -> str:
        assert (host, token) == ("example.com", s.token)
        return "present"

    monkeypatch.setattr("promoreel.routes_sites.check", present)
    r = await ui_at.post(f"/settings/sites/{s.id}/verify", headers=H)
    assert r.status_code == 303
    assert "Verified" in (await ui_at.get("/settings/sites")).text
    assert (await _mine(pool, m.owner.id))[0].verified_at is not None
    r = await ui_at.post(f"/settings/sites/{s.id}/delete", headers=H)
    assert r.status_code == 303 and await _mine(pool, m.owner.id) == []


@pytest.mark.parametrize(
    "state, said",
    [
        ("foreign", "That file or record holds another site's value."),
        (
            "missing",
            "Nothing found at https://example.com/.well-known/promoreel.txt or"
            " _promoreel.example.com.",
        ),
        ("unreachable", "Couldn't reach example.com. Try again in a while."),
    ],
)
async def test_each_failure_says_what_it_found(
    pool: AsyncConnectionPool,
    ui_at: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    said: str,
) -> None:
    m = await market(pool, sited=False)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    async with pool.connection() as conn:
        s = await sites.add(conn, m.owner.id, "example.com", (await _owner(pool)), NOW)

    async def found(host: str, token: str) -> str:
        return state

    monkeypatch.setattr("promoreel.routes_sites.check", found)
    r = await ui_at.post(f"/settings/sites/{s.id}/verify", headers=H)
    assert r.status_code == 400 and said in html.unescape(r.text)
    assert ("Nothing found" in r.text) == (state == "missing")
    assert (await _mine(pool, m.owner.id))[0].verified_at is None


async def _owner(pool: AsyncConnectionPool):  # type: ignore[no-untyped-def]
    from promoreel import accounts

    async with pool.connection() as conn:
        return await accounts.get_user_by_email(conn, "r@example.com")


async def test_a_member_sees_no_sites_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool, sited=False)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.get("/settings/sites")).status_code == 403
    assert (await ui_at.post("/settings/sites", data={"host": "example.com"})).status_code == 403


async def test_a_site_on_a_sold_slot_is_not_deleted(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool, sited=False)
    by = await _owner(pool)
    async with pool.connection() as conn:
        s = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {s.id}, by, NOW)
        await by_the_month(conn, m.slot.id)
        await bookings.book(
            conn, m.slot.id, await _sha(conn, m), date(2027, 1, 1), date(2027, 1, 31)
        )
    await login(pool, ui_at, by)
    r = await ui_at.post(f"/settings/sites/{s.id}/delete", headers=H)
    assert r.status_code == 400 and "locked while a slot on it has sales" in r.text
    assert len(await _mine(pool, m.owner.id)) == 1


async def test_another_organizations_admin_cannot_touch_the_site(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        s = await sites.add(conn, m.owner.id, "example.com", await _owner(pool), NOW)
    await login(pool, ui_at, await _user(pool, "k@example.com"))

    async def present(host: str, token: str) -> str:
        return "present"

    monkeypatch.setattr("promoreel.routes_sites.check", present)
    for path in ("verify", "delete"):
        r = await ui_at.post(f"/settings/sites/{s.id}/{path}", headers=H)
        assert r.status_code == 400 and "No such site." in r.text
    (kept,) = await _mine(pool, m.owner.id)
    assert kept.verified_at is None


async def test_verifying_puts_the_host_on_the_slots_that_tick_it(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = await market(pool, sited=False)
    by = await _owner(pool)
    async with pool.connection() as conn:
        s = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {s.id}, by, NOW)
    await login(pool, ui_at, by)

    async def present(host: str, token: str) -> str:
        return "present"

    monkeypatch.setattr("promoreel.routes_sites.check", present)
    await ui_at.post(f"/settings/sites/{s.id}/verify", headers=H)
    async with pool.connection() as conn:
        assert await site_map.hosts_now(ui_at._transport.app.state, conn, m.slot.id) == {  # type: ignore[attr-defined]  # pyright: ignore
            "example.com"
        }


async def test_a_test_site_is_not_called_unverified(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool, sited=False)
    by = await _owner(pool)
    async with pool.connection() as conn:
        await sites.add(conn, m.owner.id, "localhost:8799", by, NOW)
    await login(pool, ui_at, by)
    page = (await ui_at.get("/settings/sites")).text
    assert "localhost:8799" in page and "Not verified" not in page


async def test_a_punycode_host_is_shown_in_unicode(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool, sited=False)
    by = await _owner(pool)
    async with pool.connection() as conn:
        await sites.add(conn, m.owner.id, "例え.jp", by, NOW)
    await login(pool, ui_at, by)
    page = (await ui_at.get("/settings/sites")).text
    assert "<b>例え.jp</b>" in page and 'id="xn--r8jz45g.jp"' in page
