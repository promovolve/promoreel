"""The setup wizard at /start: one step at a time, in order, for screens or web pages."""

import html
from pathlib import Path
from uuid import uuid4

import httpx
from psycopg_pool import AsyncConnectionPool

from helpers import paired
from promoreel import accounts, slots
from test_account_routes import login, ui
from test_slot_routes import NEW, approve, owner_admin

HX = 'hx-target="#start" hx-select="#start"'
NAMES = ("Venue", "Screen slot", "Operator's approval", "Pairing")


async def start(http: httpx.AsyncClient, query: str = "") -> str:
    r = await http.get(f"/start{query}")
    assert r.status_code == 200
    return html.unescape(r.text)


def polls(page: str, step: str) -> bool:
    return (
        f'hx-get="/start?step={step}" hx-trigger="every 3s" hx-select="#start" hx-swap="outerHTML"'
        in page
    )


async def test_the_screen_steps_go_in_order(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        page = await start(http)
        assert "Where will ads show?" in page and "<form" not in page.split('id="start"')[1]
        assert 'href="/start?kind=screen"' in page and 'href="/start?kind=web"' in page

        page = await start(http, "?kind=screen")
        assert 'action="/settings/venues"' in page and 'hx-post="/settings/venues"' in page
        assert HX in page and '<input type="hidden" name="next" value="/start">' in page
        assert 'class="map pin-map"' in page and "/static/design/map.js" in page
        chain = page.split('<ol class="chain"')[1].split("</ol>")[0]
        assert all(n in chain for n in NAMES) and "<a" not in chain
        assert '<li aria-current="step">Venue</li>' in chain
        assert 'href="/start?kind=web"' in page and "Use web pages instead" in page

        r = await http.post("/settings/venues", data={"name": "Shop", "next": "/start"})
        assert (r.status_code, r.headers["location"]) == (303, "/start")
        page = await start(http)
        assert 'action="/slots"' in page and 'hx-post="/slots"' in page and HX in page
        assert '<input type="hidden" name="placement" value="screen">' in page
        assert '<input type="hidden" name="next" value="/start">' in page
        assert 'type="radio" name="placement"' not in page and "Where will ads show?" not in page
        assert "<li>Venue ✓</li>" in page and '<li aria-current="step">Screen slot</li>' in page

        r = await http.post("/slots", data={**NEW, "next": "/start"})
        assert (r.status_code, r.headers["location"]) == (303, "/start")
        async with pool.connection() as conn:
            row = await (await conn.execute("select id from slots")).fetchone()
        assert row
        sid = row[0]
        page = await start(http)
        assert "Waiting for the operator to approve the slot." in page
        assert f'<a href="/slots/{sid}">Set up its content while you wait</a>' in page
        assert f"<br><strong>{http.base_url.host}/screen</strong><br>" in page  # the TV connects while it waits
        assert polls(page, "approval") and "<form" not in page.split('id="start"')[1]
        assert (await http.get("/start?step=approval")).status_code == 204

        await approve(pool, sid)
        page = await start(http, "?step=approval")
        address = http.base_url.host + "/screen"  # this install's own, without the scheme
        assert "open this address in a current browser such as Chrome:" in page
        assert f"<br><strong>{address}</strong><br>" in page
        assert "It shows a QR code and a code." in page
        assert "Scan the QR code with your phone, signed in to this account." in page
        assert f'<a href="/slots/{sid}/screens">No phone? Enter the TV\'s code here</a>' in page
        assert polls(page, "pairing") and "approve the slot" not in page
        assert (await http.get("/start?step=pairing")).status_code == 204

        async with pool.connection() as conn:
            await paired(conn, sid)
        page = await start(http, "?step=pairing")
        assert "Your screen is connected." in page and '<a href="/">Go to home</a>' in page
        assert f'<a href="/slots/{sid}/screens">See your screen</a>' in page
        assert "hx-trigger" not in page
        assert (await http.get("/start?step=done")).status_code == 204


async def test_a_rejected_slot_says_why(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        assert "Rejected" not in await start(http)
        assert (await http.post("/settings/venues", data={"name": "Shop"})).status_code == 303
        r = await http.post("/slots", data={**NEW, "next": "/start"})
        assert r.status_code == 303
        async with pool.connection() as conn:
            row = await (await conn.execute("select id from slots")).fetchone()
            assert row
            sid = row[0]
            await slots.reject_slot(conn, sid, "Too small.")
        # the poll of the step it waited on: back at the slot step, with why and where to fix it
        page = await start(http, "?step=approval")
        assert 'action="/slots"' in page
        assert f'<a href="/slots/{sid}">Rejected (reason: Too small.)</a>' in page
        assert f'<a href="/slots/{sid}">Rejected' in await start(http, "?kind=web")
        # a web-only org's rejected web slot: at "Where will ads show?"
        async with pool.connection() as conn:
            await conn.execute("update slots set placement = 'page'")
            await conn.execute("delete from venues")
        page = await start(http)
        assert "Where will ads show?" in page
        assert f'<a href="/slots/{sid}">Rejected (reason: Too small.)</a>' in page


async def test_a_signed_out_poll_reloads(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        for path in ("/start?step=approval", f"/pair?screen={uuid4()}&at=1&poll=1", "/slots?n=0"):
            r = await http.get(path, headers={"HX-Request": "true"})
            assert (r.status_code, r.headers.get("HX-Refresh")) == (200, "true"), path


async def test_web_pages_take_one_step(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        page = await start(http, "?kind=web")
        assert 'action="/slots"' in page and 'class="chain"' not in page
        assert '<input type="hidden" name="placement" value="page">' in page
        assert '<input type="hidden" name="next" value="/start">' in page
        # with a venue already added, the web step still shows
        assert (await http.post("/settings/venues", data={"name": "Shop"})).status_code == 303
        page = await start(http, "?kind=web")
        assert '<input type="hidden" name="placement" value="page">' in page
        r = await http.post("/slots", data={**NEW, "placement": "page", "next": "/start"})
        assert (r.status_code, r.headers["location"]) == (303, "/start")
        page = await start(http)
        assert "Your web slot is waiting for the operator's approval." in page
        assert '<a href="/">Go to home</a>' in page and "<form" not in page.split('id="start"')[1]
        http.headers["Accept-Language"] = "ja"
        assert "Webページの配信面は運営者の承認待ちです。" in await start(http)


async def test_a_slot_made_before_its_venue_skips_ahead(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, u.id)
        assert m
        await slots.create_org_slot(conn, m[0], slots.parse_terms(NEW), "All day")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        page = await start(http)
        assert 'action="/settings/venues"' in page and "Where will ads show?" not in page
        r = await http.post("/settings/venues", data={"name": "Shop", "next": "/start"})
        assert r.status_code == 303
        page = await start(http)
        assert "Waiting for the operator to approve the slot." in page
        assert 'action="/slots"' not in page


async def test_a_step_error_stays_in_the_step(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post("/settings/venues", data={"city": "Kashiwa", "next": "/start"})
        page = html.unescape(r.text)
        assert r.status_code == 400 and 'id="start"' in page
        assert "A venue needs a name." in page and 'value="Kashiwa"' in page
        assert 'action="/settings/venues"' in page
        # a web slot's error, before any venue or slot: the web step, not "Where will ads show?"
        bad = {**NEW, "name": "", "capacity": "7", "placement": "page", "next": "/start"}
        r = await http.post("/slots", data=bad)
        assert r.status_code == 400 and 'id="start"' in r.text and 'role="alert"' in r.text
        assert 'value="7"' in r.text and 'name="placement" value="page"' in r.text
        assert (await http.post("/settings/venues", data={"name": "Shop"})).status_code == 303
        r = await http.post("/slots", data={**bad, "placement": "screen"})
        assert r.status_code == 400 and 'id="start"' in r.text and 'role="alert"' in r.text
        assert 'value="7"' in r.text and 'name="placement" value="screen"' in r.text
        async with pool.connection() as conn:
            assert await (await conn.execute("select count(*) from slots")).fetchone() == (0,)


async def test_next_must_be_local(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        for bad in ("//evil.example", "https://evil.example", "/\\evil.example", "start"):
            r = await http.post("/settings/venues", data={"name": "X", "next": bad})
            assert (r.status_code, r.headers["location"]) == (303, "/settings/venues"), bad
            r = await http.post("/slots", data={**NEW, "next": bad})
            assert r.status_code == 303 and r.headers["location"].startswith("/slots/"), bad
            # an error with a `next` that isn't the wizard's stays on the endpoint's own page
            r = await http.post("/slots", data={**NEW, "name": "", "next": bad})
            assert r.status_code == 400 and 'id="start"' not in r.text, bad


async def test_a_member_at_the_venue_step(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with pool.connection() as conn:
        await conn.execute("update org_members set role = 'member'")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        page = await start(http, "?kind=screen")
        assert "An admin adds venues." in page and "<form" not in page.split('id="start"')[1]


async def test_step_of() -> None:
    from promoreel.screens import Setup, step_of  # noqa: PLC0415

    none = Setup(False, False, False, False, False)
    assert step_of(none) == "where" and step_of(none, "screen") == "venue"
    assert step_of(none, "web") == "web"
    assert step_of(Setup(True, False, False, False, False)) == "slot"
    assert step_of(Setup(True, False, False, False, False), "web") == "web"
    assert step_of(Setup(False, True, False, False, False)) == "venue"
    assert step_of(Setup(True, True, False, False, False)) == "approval"
    assert step_of(Setup(True, True, True, False, False)) == "pairing"
    assert step_of(Setup(False, False, False, True, False), "web") == "done"
    assert step_of(Setup(False, False, False, False, True), "screen") == "done"
