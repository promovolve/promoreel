from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from promoreel.sessions import COOKIE
from test_account_routes import advertiser_admin, login, ui


async def test_passkeys_page_lists_them_and_keeps_the_last(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        page = (await http.get("/account/passkeys")).text
        assert page.count('<tr><td data-label="Device">') == 1
        assert "/remove" not in page  # the only one can't go
        r = await http.post(f"/account/passkeys/{u.id.bytes.hex()}/remove")
        assert r.status_code == 400 and "You can&#39;t remove your only passkey." in r.text


async def test_removing_a_passkey_signs_out_other_sessions(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        phone = (await login(pool, http, u, cid=b"phone")).cookies[COOKIE]
        http.cookies.clear()
        desk = (await login(pool, http, u, cid=b"desk")).cookies[COOKIE]
        assert (await http.get("/account/passkeys")).text.count("/remove") == 2
        r = await http.post(f"/account/passkeys/{b'phone'.hex()}/remove")
        assert (r.status_code, r.headers["location"]) == (303, "/account/passkeys")
        assert (await http.get("/")).status_code == 200  # this one stays signed in
        http.cookies.clear()
        http.cookies.set(COOKIE, phone)
        assert (await http.get("/")).headers["location"] == "/login"
        http.cookies.set(COOKIE, desk)
        assert "/remove" not in (await http.get("/account/passkeys")).text  # one left


async def test_a_link_adds_a_passkey_on_another_device(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        r = await http.post("/account/passkeys/link")
        assert r.status_code == 200 and "https://promoreel.test/link/" in r.text
        token = r.text.split("https://promoreel.test/link/")[1].split('"')[0]
        assert (await http.get(f"/link/{token}")).status_code == 200


async def test_removing_a_passkey_voids_links_not_yet_used(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u, cid=b"phone")
        r = await http.post("/account/passkeys/link")  # made from the lost phone's session
        token = r.text.split("https://promoreel.test/link/")[1].split('"')[0]
        http.cookies.clear()
        await login(pool, http, u, cid=b"desk")
        await http.post(f"/account/passkeys/{b'phone'.hex()}/remove")
        assert (await http.get(f"/link/{token}")).status_code != 200
