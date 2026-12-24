import hashlib
from html import unescape
from pathlib import Path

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


PNG = b"\x89PNG\r\n\x1a\n\r\n\x00\r\rbody\n"  # CRLFs inside, as in every real PNG
NONE = ("", b"", "application/octet-stream")  # what a browser sends with no file chosen


async def _save(
    http: httpx.AsyncClient, name: str = "Promoreel", **extra: object
) -> httpx.Response:
    files = {"logo": extra.pop("logo", NONE)}
    return await http.post("/op/site", data={"name": name, **extra}, files=files)  # pyright: ignore[reportArgumentType]


def _brand(page: str) -> str:
    return page.split('<a class="brand"', 1)[1].split("</a>", 1)[0]


async def test_the_operator_renames_the_site(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient):
    await _op(pool, ui_at)
    r = await _save(ui_at, " 渋谷スクリーンズ ")
    assert (r.status_code, r.headers["location"]) == (303, "/op/site")
    page = (await ui_at.get("/op/site")).text
    assert _brand(page).endswith(">渋谷スクリーンズ") and "· 渋谷スクリーンズ</title>" in page
    assert 'href="/op/site"' in page  # in the operator's account menu
    r = await _save(ui_at, "")
    assert r.status_code == 400 and "Enter a name." in r.text


async def test_a_logo_is_kept_byte_for_byte_and_shown_in_the_corner(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, tmp_path: Path
):
    await _op(pool, ui_at)
    r = await _save(ui_at, logo=("Logo.PNG", PNG, "image/png"))
    assert r.status_code == 303, r.text
    sha = hashlib.sha256(PNG).hexdigest()
    assert (tmp_path / "media" / "assets" / f"{sha}.png").read_bytes() == PNG
    brand = _brand((await ui_at.get("/op/site")).text)
    assert f'/media/assets/{sha}.png" alt="Promoreel">' in brand and "<img" in brand


async def test_a_bad_logo_is_refused_and_the_old_one_stays(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
):
    await _op(pool, ui_at)
    await _save(ui_at, logo=("logo.png", PNG, "image/png"))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    for bad in (("logo.svg", svg, "image/svg+xml"), ("logo.gif", b"GIF89a", "image/gif")):
        r = await _save(ui_at, logo=bad)
        assert r.status_code == 400, bad
    assert "A logo is a PNG, JPEG, WebP or SVG file." in r.text
    assert hashlib.sha256(PNG).hexdigest() in _brand((await ui_at.get("/op/site")).text)


async def test_the_logo_can_be_removed(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient):
    await _op(pool, ui_at)
    await _save(ui_at, logo=("logo.png", PNG, "image/png"))
    assert "<img" in _brand((await ui_at.get("/op/site")).text)
    await _save(ui_at, remove="on")
    assert _brand((await ui_at.get("/op/site")).text).endswith(">Promoreel")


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
