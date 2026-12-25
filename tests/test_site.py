from html import unescape

import httpx
from psycopg_pool import AsyncConnectionPool

from uuid import UUID

from promoreel import accounts
from promoreel.playlist import sample_ads
from test_playlist import _ad, _org  # pyright: ignore[reportPrivateUsage]
from test_account_routes import login


async def _op(pool: AsyncConnectionPool, http: httpx.AsyncClient) -> None:
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
        op = await accounts.get_user_by_email(conn, "op@example.com")
    assert op
    await login(pool, http, op)


async def _save(http: httpx.AsyncClient, name: str = "Promoreel") -> httpx.Response:
    return await http.post("/op/site", data={"name": name})


def _brand(page: str) -> str:
    return page.split('<a class="brand"', 1)[1].split("</a>", 1)[0]


async def test_the_operator_renames_the_site(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient):
    await _op(pool, ui_at)
    r = await _save(ui_at, " 渋谷スクリーンズ ")
    assert (r.status_code, r.headers["location"]) == (303, "/op/site")
    page = (await ui_at.get("/op/site")).text
    assert _brand(page).endswith(">渋谷スクリーンズ") and "· 渋谷スクリーンズ</title>" in page
    assert 'href="/op/site"' in page  # in the operator's account menu
    assert 'type="file"' not in page  # a site has a name, no logo
    r = await _save(ui_at, "")
    assert r.status_code == 400 and "Enter a name." in r.text


async def test_only_the_operator_changes_the_site(ui_at: httpx.AsyncClient):
    assert (await ui_at.get("/op/site")).status_code != 200
    r = await _save(ui_at, "Mine")
    assert r.headers.get("location") != "/op/site"
    assert "Mine" not in (await ui_at.get("/login")).text


async def _house_ads(pool: AsyncConnectionPool, *names: str) -> list[UUID]:
    """Ads with a current version of the house org, and one of another org."""
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        assert house
        return [await _ad(conn, house, 5, n) for n in names]


async def test_the_operator_picks_the_sample(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient):
    await _op(pool, ui_at)
    b, a = await _house_ads(pool, "Bravo", "Alpha")
    other = await _org(pool, "o@example.com")
    async with pool.connection() as conn:
        theirs = await _ad(conn, other, 5, "Theirs")
    page = (await ui_at.get("/op/site")).text
    assert "Sample for empty screens" in page and "Theirs" not in page
    assert "Plays on owners' screens" in unescape(page)
    assert page.count('<video class="poster"') == 2  # two ads of one name can be told apart
    assert page.index("Alpha") < page.index("Bravo")
    r = await ui_at.post("/op/site/sample", data={"ad": [str(b), str(theirs), "junk"]})
    assert (r.status_code, r.headers["location"]) == (303, "/op/site")
    page = (await ui_at.get("/op/site")).text
    assert f'value="{b}" checked' in page and f'value="{a}" checked' not in page
    async with pool.connection() as conn:
        assert [x[0] for x in await sample_ads(conn) if x[2]] == [b]


async def test_a_non_operator_cannot_set_the_sample(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
):
    r = await ui_at.post("/op/site/sample", data={"ad": []})
    assert r.headers.get("location") != "/op/site"
