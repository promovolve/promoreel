import asyncio
from typing import Any
import html
import re
import time
from datetime import timedelta
from uuid import UUID, uuid4
from pathlib import Path

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, dayparts, sites
from promoreel.accounts import User
from promoreel.integrations import RUNNING
from promoreel.push import CHANNEL
from promoreel.slots import reject_slot
from fake_stripe import PAY
from helpers import pair_screen, paired, set_up
from promoreel.screens import PAIRING_TTL
from test_integrations import _book_on  # pyright: ignore[reportPrivateUsage]
from test_account_routes import UI, advertiser_admin, login, ui
from test_inbox_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import MON, _sent, kinds, market  # pyright: ignore[reportPrivateUsage]
from promoreel.ios import accept
from test_ios import AT
from test_org_routes import member


async def owner_admin(pool: AsyncConnectionPool, email: str = "r@example.com") -> User:
    async with pool.connection() as conn:
        u = await accounts.sign_up(
            conn, email=email, display_name="R", org_name=f"Mart {email}", side="owner"
        )
        m = await accounts.membership(conn, u.id)
        assert m
        op = await accounts.make_operator(conn, "op@example.com")
        await accounts.approve_org(conn, m[0].id, by=op)
    return u


NEW = {"name": "Checkout", "capacity": "2", "price_day": "¥5,000", "placement": "screen"}


async def make_slot(http: httpx.AsyncClient, **over: str) -> str:
    """A slot made on the page; a screen slot's org gets a venue first when it has none."""
    r = await http.post("/slots", data={**NEW, **over})
    if r.status_code == 400:  # refused for want of a venue (a phone isn't shown why)
        assert (await http.post("/settings/venues", data={"name": "First"})).status_code == 303
        r = await http.post("/slots", data={**NEW, **over})
    assert r.status_code == 303
    return r.headers["location"]


async def no_venues(pool: AsyncConnectionPool) -> None:
    """The venue `make_slot` added is deleted: a slot whose venue went after it was made."""
    async with pool.connection() as conn:
        await conn.execute("delete from venues")


async def approve(pool: AsyncConnectionPool, slot_id: str | UUID) -> None:
    async with pool.connection() as conn:
        await conn.execute("update slots set status = 'active' where id = %s", (slot_id,))


async def place_of(pool: AsyncConnectionPool, where: str, name: str) -> UUID:
    """The id of the slot's org's place called `name`."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select t.id from venues t join slots s on s.org_id = t.org_id"
            " where s.id = %s and t.name = %s",
            (where.rsplit("/", 1)[1], name),
        )
        row = await cur.fetchone()
        assert row
        return row[0]


async def a_place(pool: AsyncConnectionPool, where: str, name: str = "Shop") -> str:
    """A place of the slot's org, made by SQL."""
    async with pool.connection() as conn:
        await conn.execute(
            "insert into venues (org_id, name) select org_id, %s from slots where id = %s",
            (name, where.rsplit("/", 1)[1]),
        )
    return str(await place_of(pool, where, name))


async def screen_place(pool: AsyncConnectionPool, screen: str) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select t.name from screens s join venues t on t.id = s.venue_id where s.id = %s",
            (screen,),
        )
        row = await cur.fetchone()
        assert row
        return row[0]


async def test_a_new_screen_pairs_at_a_venue_added_first(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await no_venues(pool)
        await approve(pool, where.rsplit("/", 1)[1])
        page = (await http.get(f"{where}/screens")).text
        # none now: no form to fill, a pointer to where venues are added
        assert f'<form method="post" action="{where}/screens">' not in page
        assert "Not done yet: a venue" in html.unescape(page) and 'href="/settings/venues' in page
        kashiwa = await a_place(pool, where, "柏店")
        page = (await http.get(f"{where}/screens")).text
        assert f'<option value="{kashiwa}">柏店</option>' in page
        assert "New venue" not in page and 'name="venue_name"' not in page  # added only there
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        r = await http.post(f"{where}/screens", data={"code": wait["code"], "name": "Door"})
        assert r.status_code == 400 and "No such venue." in r.text
        data = {"code": wait["code"], "name": "Door", "venue_id": kashiwa}
        assert (await http.post(f"{where}/screens", data=data)).status_code == 303
        paired = (await http.post("/screen/pair/wait", json=wait)).json()
        assert await screen_place(pool, paired["screen"]) == "柏店"
        page = (await http.get(f"{where}/screens")).text
        assert f'<option value="{kashiwa}" selected>柏店</option>' in page  # the last one used


async def test_a_member_is_told_an_admin_adds_venues(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await no_venues(pool)
        async with pool.connection() as conn:
            await conn.execute("update org_members set role = 'member'")
        page = (await http.get(f"{where}/screens")).text
        assert "Not done yet: a venue" in html.unescape(page) and "An admin adds venues." in page
        assert 'href="/settings/venues' not in page


async def test_a_place_deleted_before_the_screen_pairs_expires_the_claim(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await approve(pool, where.rsplit("/", 1)[1])
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        data = {
            "code": wait["code"],
            "name": "Door",
            "venue_id": await a_place(pool, where, "流山店"),
        }
        assert (await http.post(f"{where}/screens", data=data)).status_code == 303
        async with pool.connection() as conn:
            await conn.execute("delete from venues where name = '流山店'")
        assert (await http.post("/screen/pair/wait", json=wait)).status_code == 410


async def test_a_screen_with_no_place_shows_none_chosen(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await a_place(pool, where)
        async with pool.connection() as conn:
            await paired(conn, UUID(where.rsplit("/", 1)[1]), "Door")  # with no place
        page = (await http.get(f"{where}/screens")).text
        row = re.search(r'<tr id="screen-.*?</tr>', page, re.S)
        assert row and '<option value="" selected></option>' in row.group(0)


async def test_a_screens_place_changes_on_the_screens_tab(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await approve(pool, where.rsplit("/", 1)[1])
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        data = {
            "code": wait["code"],
            "name": "Door",
            "venue_id": await a_place(pool, where, "流山店"),
        }
        assert (await http.post(f"{where}/screens", data=data)).status_code == 303
        sid = (await http.post("/screen/pair/wait", json=wait)).json()["screen"]
        kashiwa = await a_place(pool, where, "柏店")
        r = await http.post(f"{where}/screens/{sid}/venue", data={"venue_id": kashiwa})
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/screens#screen-{sid}")
        assert await screen_place(pool, sid) == "柏店"
        async with pool.connection() as conn:
            cur = await conn.execute(
                "insert into venues (org_id, name) select id, 'theirs' from orgs"
                " where id <> (select org_id from slots where id = %s) limit 1 returning id",
                (where.rsplit("/", 1)[1],),
            )
            row = await cur.fetchone()
        assert row
        r = await http.post(f"{where}/screens/{sid}/venue", data={"venue_id": str(row[0])})
        assert r.status_code == 400 and "No such venue." in r.text
        assert await screen_place(pool, sid) == "柏店"


async def test_an_owner_creates_a_slot(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http, placement="page")
        assert re.fullmatch(r"/slots/[\w-]+", where)
        page = await http.get(where)
        settings = await http.get(f"{where}/settings")
        listing = await http.get("/slots")
    sid = where.rsplit("/", 1)[1]
    for text in (page.text, listing.text):
        assert "Checkout" in text and "¥5,000" in text and "Waiting for approval" in text
    kind = 'All day · Up to 2 advertisers · <span class="nowrap">¥5,000/day</span>'
    assert kind in listing.text  # a page has no loop: no plays an hour
    assert f"&lt;cuelay-video slot=&#34;{UI}/slot/{sid}&#34;&gt;" in settings.text


def loop_of(page: str) -> list[str]:
    """The first loop drawn, in words."""
    box = page.split('class="loop"')[1].split("</div>")[0]
    return re.findall(r"<span[^>]*>([^<]+)</span>", box)


async def test_setting_up_a_screen_draws_its_sold_out_loop(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        web = await make_slot(http, placement="page", own_every="1", capacity="12")
        assert 'class="loop"' not in (await http.get(web)).text  # a web page has no loop
        where = await make_slot(http)
        page = (await http.get("/slots")).text
        ads = [f"Ad {n}" for n in range(1, 9)]
        assert loop_of(page) == [*ads[:4], "Yours", *ads[4:], "Yours"]  # names no content
        assert 'name="capacity"' in page and 'value="8"' in page
        assert "At least every 2 min 30 s" in page and "At least 12 plays an hour" in page

        async def loop(**q: str) -> str:
            r = await http.get("/slots/loop", params=q)
            assert r.status_code == 200 and "<html" not in r.text
            return html.unescape(r.text)

        got = await loop(positions="3", own_every="1")
        assert loop_of(got) == ["Ad 1", "Yours", "Ad 2", "Yours", "Ad 3", "Yours"]
        assert 'name="positions"' in got and "At least every 1 min" in got
        got = await loop(capacity="16", own_every="1")  # more than fit with every ad: the most
        assert 'value="10"' in got and "At most 10 advertisers" in got
        assert 'value="16"' in await loop(capacity="16", own_every="1", placement="page")
        for junk in ({}, {"capacity": ""}, {"capacity": "x"}, {"capacity": "0"},
                     {"capacity": "9" * 5000}, {"capacity": "8", "own_every": "x"}):  # fmt: skip
            await loop(**junk)
        assert 'class="loop"' not in await loop(capacity="")  # held: nothing sells

        r = await http.post(
            f"{where}/dayparts", data={**RUSH, "positions": "8", "own_every": "2"}
        )
        assert r.status_code == 303
        sell = (await http.get(where)).text
        assert "At least 10 plays an hour" in sell
        assert re.search(r'name="own_every" value="2" checked', sell)


async def test_bad_terms_keep_the_form(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post("/slots", data={"name": "Checkout", "capacity": "3"})
        assert r.status_code == 400 and "Set at least one price." in r.text
        assert 'value="Checkout"' in r.text and 'value="3"' in r.text
        sid = await make_slot(http)
        r = await http.post(sid, data={"name": "Till", "timezone": "Mars/Base"})
        assert r.status_code == 400 and "Not a timezone." in r.text
        assert 'value="Till"' in r.text and "<option selected>Mars/Base</option>" in r.text


async def test_another_orgs_slot_is_a_404(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a = await owner_admin(pool)
    b = await owner_admin(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        await login(pool, ha, a)
        await login(pool, hb, b)
        where = await make_slot(ha)
        assert (await hb.get(where)).status_code == 404
        r = await hb.post(where, data={**NEW, "name": "Hacked"})
        assert r.status_code == 404
        assert (await hb.post(f"{where}/screens", data={"name": "x"})).status_code == 404
        assert "Hacked" not in (await ha.get(f"{where}/settings")).text
        assert "Checkout" not in (await hb.get("/slots")).text


async def test_a_pending_slots_preview_is_its_own_organisations(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a = await owner_admin(pool)
    b = await owner_admin(pool, "b@example.com")
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    async with (
        ui(db_url, schema, tmp_path) as ha,
        ui(db_url, schema, tmp_path) as hb,
        ui(db_url, schema, tmp_path) as ho,
        ui(db_url, schema, tmp_path) as out,
    ):
        await login(pool, ha, a)
        await login(pool, hb, b)
        await login(pool, ho, op)
        preview = (await make_slot(ha)).replace("/slots/", "/slot/") + "?preview=1"  # pending
        assert (await ha.get(preview)).status_code == 200
        assert (await ho.get(preview)).status_code == 200
        assert (await hb.get(preview)).status_code == 404
        assert (await out.get(preview)).status_code == 404
        await approve(pool, preview.removeprefix("/slot/").removesuffix("?preview=1"))
        assert (await out.get(preview)).status_code == 200


async def test_an_advertiser_cannot_open_slots(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as anon:
        await login(pool, http, u)
        assert (await http.get("/slots")).status_code == 403
        assert (await http.post("/slots", data=NEW)).status_code == 403
        assert (await http.post(f"/slots/{uuid4()}", data=NEW)).status_code == 403
        r = await anon.get("/slots")
        assert (r.status_code, r.headers["location"]) == (303, "/login?next=%2Fslots")


async def test_pairing_a_screen_from_the_slot_page(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http)
        await approve(pool, where.rsplit("/", 1)[1])
        # the preview lives on the own tab, by day and hour (once there are two playlists to
        # paint), and reads the loop fresh
        await http.post(f"{where}/reels", data={"name": "ランチ", "color": "#ff8800"})
        own = (await http.get(f"{where}/own")).text
        assert 'cache: "no-store"' in own and 'id="preview-what"' in own  # what plays, in words
        assert "aria-live" not in own  # moving across a day isn't 24 announcements
        assert "The preview failed to load. Press the hour again." in own
        assert 'id="loop"' in own and "Repeats every {t}." in own  # the loop, drawn in order
        assert "preview-day" not in own  # an hour on the timetable is the preview's pick
        assert "data-preview" not in (await http.get(where)).text
        # the screen shows a code; typed here with a name, it pairs as that screen
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        r = await http.post(f"{where}/screens", data={"code": wait["code"], "name": " "})
        assert r.status_code == 400 and "Give the screen a name." in r.text
        shop = await a_place(pool, where, "Shop")
        r = await http.post(
            f"{where}/screens", data={"code": "AAAA-AAAA", "name": "Till 1", "venue_id": shop}
        )
        assert r.status_code == 400 and "That code is not valid." in r.text
        assert 'value="Till 1"' in r.text  # kept, to fix the code
        r = await http.post(
            f"{where}/screens",
            data={"code": wait["code"].lower(), "name": "Till 1", "venue_id": str(shop)},
        )
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/screens?waiting=1")
        page = await http.get(r.headers["location"])
        assert page.text.index("Waiting for the screen to connect.") > page.text.index('id="screens"')
        paired = await http.post("/screen/pair/wait", json=wait)
        assert paired.status_code == 200 and paired.json()["token"]
        page = (await http.get(f"{where}/screens")).text
        assert "Till 1" in page and "Never" in page
        assert f'<a href="{UI}/screen" target="_blank">{UI}/screen</a>' in page
        bearer = {"Authorization": f"Bearer {paired.json()['token']}"}
        assert (await http.get("/screen/state", headers=bearer)).status_code == 200
        assert "Never" not in (await http.get(f"{where}/screens")).text  # seen
        sid = paired.json()["screen"]
        # a new device for the same screen: its code, typed in the screen's row
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        r = await http.post(f"{where}/screens/{uuid4()}/device", data={"code": wait["code"]})
        assert r.status_code == 404
        r = await http.post(f"{where}/screens/{sid}/device", data={"code": wait["code"]})
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/screens?waiting=1")
        again = await http.post("/screen/pair/wait", json=wait)
        assert again.json()["screen"] == sid
        assert (await http.get("/screen/state", headers=bearer)).status_code == 401
        bearer = {"Authorization": f"Bearer {again.json()['token']}"}
        assert (await http.post(f"{where}/screens/{uuid4()}/remove")).status_code == 404
        r = await http.post(f"{where}/screens/{sid}/remove")
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/screens")
        assert (await http.get("/screen/state", headers=bearer)).status_code == 401
        assert "Till 1" not in (await http.get(f"{where}/screens")).text


async def test_wrong_codes_are_400_then_429(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await approve(pool, where.rsplit("/", 1)[1])
        shop = await a_place(pool, where)
        for _ in range(5):
            r = await http.post(
                f"{where}/screens", data={"code": "AAAA-AAAA", "name": "Till", "venue_id": shop}
            )
            assert r.status_code == 400 and "not valid" in r.text
        r = await http.post(
            f"{where}/screens", data={"code": "AAAA-AAAA", "name": "Till", "venue_id": shop}
        )
        assert r.status_code == 429 and "Too many wrong codes." in r.text


async def test_the_code_in_the_address_fills_the_forms(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await approve(pool, where.rsplit("/", 1)[1])
        shown = (await http.post("/screen/pair")).json()
        r = await http.post(
            f"{where}/screens",
            data={
                "code": shown["code"],
                "name": "Till 1",
                "venue_id": await a_place(pool, where, "S"),
            },
        )
        assert r.status_code == 303
        await http.post(
            "/screen/pair/wait", json={"code": shown["code"], "secret": shown["secret"]}
        )
        page = (await http.get(f"{where}/screens?code=ABCD-EFGH")).text
        assert page.count('value="ABCD-EFGH"') == 2  # a new screen's, and a screen's new device


async def test_a_rejected_slot_gets_no_code(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http)
        async with pool.connection() as conn:
            await reject_slot(conn, re.search(r"[\w-]+$", where).group(0), "Too small.")  # type: ignore
        r = await http.post(f"{where}/screens", data={"code": "AAAA-AAAA", "name": "x"})
        assert r.status_code == 400 and "This slot was not approved." in r.text
        await set_up(pool, u)
        assert "Rejected (reason: Too small.)" in (await http.get("/slots")).text


async def test_slot_posts_from_another_origin_are_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        r = await http.post("/slots", data=NEW, headers={"Origin": "https://evil.test"})
        assert r.status_code == 403
        assert "Checkout" not in (await http.get("/slots")).text


ON = {"scan_page": "https://mart.example/scan"}


def key_of(text: str) -> str:
    found = re.search(r"<pre>([\w-]+)</pre>", text)
    assert found
    return found.group(1)


async def test_turn_the_integration_on(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http)
        off = await http.get("/settings/integration")
        assert "Connect your member app" in off.text and "<pre>" not in off.text
        assert "sell the advertiser&#39;s products" in off.text and "/developers" in off.text
        r = await http.post("/settings/integration", data=ON)
        assert r.status_code == 200 and "Copy it now: it isn&#39;t shown again." in r.text
        assert r.headers["Cache-Control"] == "no-store"
        key = key_of(r.text)
        again = await http.get("/settings/integration")
        assert key not in again.text and "https://mart.example/scan" in again.text
        assert f"{UI}/owner/v1/" in again.text and "Rotate key" in again.text
        assert (
            await http.get("/owner/v1/scans/x", headers={"Authorization": f"Bearer {key}"})
        ).status_code != 401
        r = await http.post(
            "/settings/integration/scan-page", data={"scan_page": "https://mart.example/new"}
        )
        assert r.status_code == 303
        assert "https://mart.example/new" in (await http.get("/settings/integration")).text
        r = await http.post("/settings/integration/scan-page", data={"scan_page": "ftp://x"})
        assert r.status_code == 400
        r = await http.post("/settings/integration", data=ON)
        assert r.status_code == 400 and "The integration is already on." in r.text
        assert 'action="/settings/integration/off"' in again.text
    sid = where.rsplit("/", 1)[1]
    async with pool.connection() as conn:
        cur = await conn.execute("select integration_id from slots where id = %s", (sid,))
        row = await cur.fetchone()
        assert row and row[0]


async def test_bad_turn_on_keeps_the_form(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post("/settings/integration", data={"scan_page": "javascript:x"})
        assert r.status_code == 400 and "The scan page must be an https URL" in r.text
        assert 'value="javascript:x"' in r.text


async def test_refused_while_a_booking_runs_shows_why(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http)
        async with pool.connection() as conn:
            await _book_on(conn, tmp_path, where.rsplit("/", 1)[1], 0)  # type: ignore
        r = await http.post("/settings/integration", data=ON)
        assert r.status_code == 400 and RUNNING in r.text and "<pre>" not in r.text


async def test_rotate_key_shows_the_new_key_once(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        old = key_of((await http.post("/settings/integration", data=ON)).text)
        r = await http.post("/settings/integration/key")
        new = key_of(r.text)
        assert r.headers["Cache-Control"] == "no-store"
        assert new != old and "Copy it now" in r.text
        assert new not in (await http.get("/settings/integration")).text
        probe = "/owner/v1/scans/x"
        bearer = {"Authorization": f"Bearer {old}"}
        assert (await http.get(probe, headers=bearer)).status_code == 404  # good for a day
        page = await http.get("/settings/integration")
        assert "The old key works until" in page.text
        r = await http.post("/settings/integration/old-key/stop")
        assert r.status_code == 303
        assert (await http.get(probe, headers=bearer)).status_code == 401
        assert "The old key works until" not in (await http.get("/settings/integration")).text
        assert (
            await http.get(probe, headers={"Authorization": f"Bearer {new}"})
        ).status_code != 401


async def test_a_member_or_advertiser_cannot_open_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, u.id)
        assert m
        invite = await accounts.create_invite(conn, m[0].id, by=u)
        member = await accounts.accept_invite(
            conn, invite, email="m@example.com", display_name="M"
        )
    advertiser = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as a, ui(db_url, schema, tmp_path) as b:
        await login(pool, a, member)
        await login(pool, b, advertiser)
        for http in (a, b):
            assert (await http.get("/settings/integration")).status_code == 403
            assert (await http.post("/settings/integration", data=ON)).status_code == 403
            assert (await http.post("/settings/integration/key")).status_code == 403
            assert (await http.post("/settings/integration/old-key/stop")).status_code == 403
            r = await http.post(
                "/settings/integration/scan-page", data={"scan_page": ON["scan_page"]}
            )
            assert r.status_code == 403
        assert "/settings/integration" not in (await a.get("/slots")).text


async def test_integration_errors_are_japanese(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "ja"
        await login(pool, http, u)
        r = await http.post("/settings/integration", data={**ON, "scan_page": "ftp://x"})
        assert r.status_code == 400
        assert "スキャンページは#フラグメントのないhttpsのURLにしてください。" in r.text
        assert "must be an http" not in r.text


async def test_integration_posts_from_another_origin_are_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    evil = {"Origin": "https://evil.test"}
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        assert (await http.post("/settings/integration", data=ON, headers=evil)).status_code == 403
        assert (await http.get("/settings/integration")).text.count("<pre>") == 0
        assert (await http.post("/settings/integration", data=ON)).status_code == 200
        for path, data in (
            ("/settings/integration/scan-page", {"scan_page": "https://evil.test/x"}),
            ("/settings/integration/key", {}),
        ):
            assert (await http.post(path, data=data, headers=evil)).status_code == 403
        assert "evil.test/x" not in (await http.get("/settings/integration")).text
    async with pool.connection() as conn:
        cur = await conn.execute("select scan_page from integrations")
        assert await cur.fetchall() == [(ON["scan_page"],)]


async def test_the_price_ceiling(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        await make_slot(http, price_day="999,999,999,999")
        r = await http.post("/slots", data={**NEW, "price_day": "1,000,000,000,000"})
        assert r.status_code == 400


async def test_a_dollar_installation_prices_in_cents(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        await conn.execute("update install set currency = 'USD'")
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        where = await make_slot(http, price_day="$12.50")
        async with pool.connection() as conn:
            cur = await conn.execute("select price_day from dayparts")
            assert await cur.fetchall() == [(1250,)]
        await set_up(pool, u)
        assert "$12.50" in (await http.get("/slots")).text
        page = (await http.get(where)).text  # a kind's form shows dollars, so saving keeps them
        assert '<input name="price_day" inputmode="decimal" value="12.50">' in page
        r = await http.post("/slots", data={**NEW, "price_day": "¥5,000"})
        assert r.status_code == 400 and "0より大きい金額を入力してください。" in r.text
        assert where


async def test_the_screen_page_is_open_to_anyone(db_url: str, schema: str, tmp_path: Path) -> None:
    async with ui(db_url, schema, tmp_path) as anon:
        r = await anon.get("/screen", headers={"Accept-Language": "ja"})
        assert r.status_code == 200
        assert '<script type="module" src="/static/design/screen.js">' in r.text
        assert "<cuelay-video" in r.text
        # a code to claim, its QR, and where to claim it; nothing to type on the screen
        assert '<p id="code"></p>' in r.text and '<div id="qr"></div>' in r.text
        assert (
            "スマートフォンで読み取るか、配信面の「スクリーン」タブでこのコードを入力してください。"
            in r.text
        )
        assert "<input" not in r.text


async def playlist_setup(pool: AsyncConnectionPool, http: httpx.AsyncClient, u: User):
    from test_playlist import _ad  # pyright: ignore[reportPrivateUsage]

    await login(pool, http, u)
    where = await make_slot(http)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, u.id)
        assert m
        a = await _ad(conn, m[0], seconds=15, name="Sale")
        b = await _ad(conn, m[0], seconds=8, name="Soup")
        await _ad(conn, m[0], seconds=None, name="Draftad")
    return where, a, b


async def test_the_playlist_is_edited_on_the_slot_page(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, a, b = await playlist_setup(pool, http, u)
        page = await http.get(f"{where}/own")
        assert "Sale" in page.text and "Soup" in page.text and "Draftad" not in page.text
        assert f'name="ad_id" value="{a}"' in page.text
        for ad in (a, b):
            r = await http.post(f"{where}/playlist", data={"ad_id": str(ad)})
            assert r.status_code == 303 and r.headers["location"] == f"{where}/own"
        # in a playlist: its Delete is off on 広告, and the route refuses it all the same
        videos = (await http.get("/ads")).text
        assert f'action="/ads/{a}/delete' not in videos
        assert "In the playlist of" in videos and f'href="{where}/own' in videos
        assert "Usual playlist</a>" in videos  # which playlist, not only which slot
        r = await http.post(f"/ads/{a}/delete")
        assert r.status_code == 409 and "in a playlist. Take it out there first." in r.text
        page = await http.get(f"{where}/own")
        assert page.text.index("Sale") < page.text.index("Soup", page.text.index("Programme"))
        assert "left first" in page.text and 'href="#timetable"' not in page.text
        # one playlist: nothing to paint, so no timetable; the preview plays what's on now
        assert "The usual playlist plays at every hour." in page.text
        assert 'class="grid"' not in page.text and 'id="preview"' in page.text
        assert "+ New playlist" in page.text
        assert f'name="ad_id" value="{a}"' not in page.text  # in the playlist: not offered again
        # no Move earlier on the first, no Move later on the last
        assert page.text.count("Move earlier") == 1 and page.text.count("Move later") == 1
        assert "15 s" in page.text and "8 s" in page.text
        # the drawing names a preview's entries by the playlist's tiles
        tiles = dict(re.findall(r'data-plays="([^"]+)" data-name="([^"]+)"', page.text))
        ads = (await http.get(where.replace("/slots/", "/slot/") + "?preview=1")).json()["ads"]
        assert [tiles[x["item"]] for x in ads] == ["Sale", "Soup"]
        async with pool.connection() as conn:
            from promoreel.playlist import items

            sid = UUID(where.rsplit("/", 1)[1])
            first, second = await items(conn, sid)
        base = f"{where}/playlist/{first.id}"
        assert 'draggable="true"' in page.text  # the tiles drag; the arrows post the same move
        assert (await http.post(f"{base}/move", data={"by": "1"})).status_code == 303
        async with pool.connection() as conn:
            assert [i.id for i in await items(conn, sid)] == [second.id, first.id]
        r = await http.post(f"{base}/move", data={"by": "left"})
        assert r.status_code == 400 and "Move it by a number of places." in r.text
        assert (await http.post(f"{base}/move", data={"by": "-1"})).status_code == 303
        assert (await http.post(f"{base}/remove")).status_code == 303
        async with pool.connection() as conn:
            assert [i.id for i in await items(conn, sid)] == [second.id]


async def test_add_to_all_slots_and_another_orgs_item(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    v = await owner_admin(pool, "v@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        where, a, _ = await playlist_setup(pool, http, u)
        other = await make_slot(http, name="Aisle")
        r = await http.post(f"{where}/playlist", data={"ad_id": str(a), "everywhere": "1"})
        assert r.status_code == 303
        from promoreel.playlist import items

        async with pool.connection() as conn:
            assert len(await items(conn, UUID(other.rsplit("/", 1)[1]))) == 1
            mine = (await items(conn, UUID(where.rsplit("/", 1)[1])))[0]
    async with ui(db_url, schema, tmp_path) as http2:
        await login(pool, http2, v)
        theirs = await make_slot(http2)
        for act in ("remove", "up", "down"):
            r = await http2.post(f"{theirs}/playlist/{mine.id}/{act}")
            assert r.status_code == 404


async def test_with_nothing_addable_the_slot_page_says_how(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    hint = "Make a video under Videos and press Put on screens in its editor"
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http)
        page = await http.get(f"{where}/own")
        assert hint in page.text and 'name="ad_id"' not in page.text
        from test_playlist import _ad  # pyright: ignore[reportPrivateUsage]

        async with pool.connection() as conn:
            m = await accounts.membership(conn, u.id)
            assert m
            await _ad(conn, m[0], name="Sale")
        assert hint not in (await http.get(f"{where}/own")).text


async def test_another_orgs_ad_or_slot_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from promoreel.playlist import items

    u = await owner_admin(pool)
    v = await owner_admin(pool, "v@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        where, a, _ = await playlist_setup(pool, http, u)
    async with ui(db_url, schema, tmp_path) as http2:
        http2.headers["Accept-Language"] = "en"
        await login(pool, http2, v)
        theirs = await make_slot(http2)
        for extra in ({}, {"everywhere": "1"}):
            r = await http2.post(f"{theirs}/playlist", data={"ad_id": str(a), **extra})
            assert r.status_code == 400 and "Choose one of your videos." in r.text
        r = await http2.post(f"{where}/playlist", data={"ad_id": str(a)})
        assert r.status_code == 404
    async with pool.connection() as conn:
        for w in (where, theirs):
            assert await items(conn, UUID(w.rsplit("/", 1)[1])) == []


RUSH = {"name": "Rush", "color": "#f2994a", "positions": "2", "price_day": "¥5,000"}


def sid_of(where: str) -> UUID:
    return UUID(where.rsplit("/", 1)[1])


async def kinds_of(pool: AsyncConnectionPool, where: str) -> dict[str, UUID]:
    async with pool.connection() as conn:
        return {d.name: d.id for d in await dayparts.live(conn, sid_of(where))}


async def rush_slot(pool: AsyncConnectionPool, http: httpx.AsyncClient, **over: str) -> str:
    """A slot whose only kind is Rush (its All day, renamed)."""
    where = await make_slot(http, **over)
    [all_day] = (await kinds_of(pool, where)).values()
    r = await http.post(f"{where}/dayparts/{all_day}", data=RUSH)
    assert (r.status_code, r.headers["location"]) == (303, where)
    return where


async def test_timetable_section(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await rush_slot(pool, http)
        async with pool.connection() as conn:
            await _book_on(conn, tmp_path, sid_of(where), 0)  # Rush is sold
        r = await http.post(f"{where}/dayparts", data={**RUSH, "name": "Day", "color": "#6fa8dc"})
        assert r.status_code == 303
        k = await kinds_of(pool, where)
        page = html.unescape((await http.get(where)).text)
    for name in ("Rush", "Day"):
        assert len(re.findall(f'data-kind="{k[name]}"', page)) == 1 and name in page
    assert page.count("Sold until") == 1  # what saving fixes, in Rush's own form
    assert "For sale · ¥5,000/day · Up to 2 advertisers · At least 40 plays an hour" in page
    cells = re.findall(r'<button type="button"[^>]*data-cell="(\d)-(\d+)"', page)
    assert sorted((int(d), int(h)) for d, h in cells) == [
        (d, h) for d in range(7) for h in range(24)
    ]
    assert all(f'name="c-{d}-{h}" value="{k["Rush"]}"' in page for d, h in cells)
    assert "data-locked" not in page and 'aria-label="Mon 7:00, Rush"' in page
    assert '<script src="/static/timetable.js"' in page


async def test_save_the_week_by_form(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await rush_slot(pool, http)
        rush = (await kinds_of(pool, where))["Rush"]
        # only c-{0..6}-{0..23} count: other keys are ignored
        data = {"c-0-7": str(rush), "c-7-24": str(rush), "c-0-99": "x", "junk": "y"}
        r = await http.post(f"{where}/timetable", data=data)
        assert (r.status_code, r.headers["location"]) == (303, where)
        async with pool.connection() as conn:
            assert await dayparts.week(conn, sid_of(where)) == {(0, 7): rush}
        for bad in ("not-a-uuid", str(uuid4())):
            r = await http.post(f"{where}/timetable", data={"c-1-8": bad})
            assert r.status_code == 400 and "No such kind." in r.text
        async with pool.connection() as conn:
            assert await dayparts.week(conn, sid_of(where)) == {(0, 7): rush}


async def test_a_sold_kind_can_be_repainted(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await rush_slot(pool, http)
        async with pool.connection() as conn:
            await _book_on(conn, tmp_path, sid_of(where), 0)
        r = await http.post(f"{where}/timetable", data={})
    assert r.status_code == 303


async def test_create_edit_close_remove_copy(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await rush_slot(pool, http)
        night = {**RUSH, "name": "Night", "color": "#674ea7", "positions": "6"}
        r = await http.post(f"{where}/dayparts", data=night)
        assert (r.status_code, r.headers["location"]) == (303, where)
        r = await http.post(f"{where}/dayparts", data=night)
        assert r.status_code == 400 and "There is already a kind called Night." in r.text
        assert 'value="#674ea7"' in r.text  # the new kind's form keeps what was typed
        k = await kinds_of(pool, where)
        assert "Night" in (await http.get(where)).text
        r = await http.post(f"{where}/dayparts/{k['Night']}", data={**night, "name": "Late"})
        assert r.status_code == 303 and "Late" in (await http.get(where)).text
        r = await http.post(f"{where}/dayparts/{k['Night']}/close")
        assert r.status_code == 303 and "Reopen" in (await http.get(where)).text
        r = await http.post(f"{where}/dayparts/{k['Night']}/reopen")
        assert r.status_code == 303 and "Reopen" not in (await http.get(where)).text
        r = await http.post(f"{where}/dayparts/{k['Night']}/remove")
        assert r.status_code == 303 and "Late" not in (await http.get(where)).text
        r = await http.post(f"{where}/dayparts/{uuid4()}/close")
        assert r.status_code == 400 and "No such kind." in r.text
        till = await make_slot(http, name="Till")
        register = await make_slot(http, name="Register")
        async with pool.connection() as conn:
            await _book_on(conn, tmp_path, sid_of(register), 0)
        r = await http.post(f"{where}/timetable/copy")
        assert r.status_code == 303
        page = (await http.get(r.headers["location"])).text
    assert "Copied to 1 slots." in page and "1 slots were not copied" in page
    assert list(await kinds_of(pool, till)) == ["Rush"]
    assert list(await kinds_of(pool, register)) == ["All day"]


async def test_a_new_slots_kind_is_named_in_the_shops_language(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "ja"
        await login(pool, http, u)
        where = await make_slot(http)
    assert list(await kinds_of(pool, where)) == ["終日"]


async def test_another_orgs_or_slots_kind_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a = await owner_admin(pool)
    b = await owner_admin(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        ha.headers["Accept-Language"] = "en"
        await login(pool, ha, a)
        await login(pool, hb, b)
        where = await rush_slot(pool, ha)
        rush = (await kinds_of(pool, where))["Rush"]
        before = await kinds_of(pool, where)
        async with pool.connection() as conn:
            week = await dayparts.week(conn, sid_of(where))
        for path, data in (
            (f"{where}/dayparts", {**RUSH, "name": "Hacked"}),
            (f"{where}/dayparts/{rush}", {**RUSH, "name": "Hacked"}),
            (f"{where}/dayparts/{rush}/close", {}),
            (f"{where}/dayparts/{rush}/remove", {}),
            (f"{where}/timetable", {}),
            (f"{where}/timetable/copy", {}),
        ):
            assert (await hb.post(path, data=data)).status_code == 404, path
        other = await make_slot(ha, name="Till")
        [all_day] = (await kinds_of(pool, other)).values()
        for action in ("", "/close", "/remove"):  # a's own kind, named under a's other slot
            r = await ha.post(f"{where}/dayparts/{all_day}{action}", data={**RUSH, "name": "X"})
            assert r.status_code == 400 and "No such kind." in r.text
        assert await kinds_of(pool, where) == before
        assert list(await kinds_of(pool, other)) == ["All day"]
        async with pool.connection() as conn:
            assert [d.closed for d in await dayparts.live(conn, sid_of(other))] == [False]
            assert [d.closed for d in await dayparts.live(conn, sid_of(where))] == [False]
            assert await dayparts.week(conn, sid_of(where)) == week


async def test_op_slots_lists_kinds(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        await rush_slot(pool, http)
        await login(pool, http, op)
        page = (await http.get("/op/slots")).text
    kind = "Rush · Up to 2 advertisers · At least 40 plays an hour · "
    kind += '<span class="nowrap">¥5,000/day</span>'
    assert kind in page


async def test_a_slot_declares_and_changes_its_type(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await login(pool, ui_at, await owner_admin(pool))
    bad = await ui_at.post("/slots", data={k: v for k, v in NEW.items() if k != "placement"})
    assert bad.status_code == 400 and "Choose Screen or Web page." in bad.text
    path = await make_slot(ui_at, placement="page")
    page = (await ui_at.get(f"{path}/settings")).text
    assert "Page snippet" in page and f'href="{path}/screens"' not in page
    r = await ui_at.post(f"{path}/screens", data={"name": "Till 1"})
    assert r.status_code == 400 and "Only a screen slot can pair screens." in r.text
    assert (await ui_at.post(f"{path}/placement", data={"placement": "screen"})).status_code == 303
    page = (await ui_at.get(f"{path}/settings")).text
    assert f'href="{path}/screens"' in page and "Page snippet" not in page


async def test_only_an_admin_changes_the_type(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, u.id)
        assert m
        invite = await accounts.create_invite(conn, m[0].id, by=u)
        member = await accounts.accept_invite(
            conn, invite, email="m@example.com", display_name="M"
        )
    async with ui(db_url, schema, tmp_path) as a, ui(db_url, schema, tmp_path) as b:
        await login(pool, a, u)
        path = await make_slot(a, placement="page")
        await login(pool, b, member)
        r = await b.post(f"{path}/placement", data={"placement": "screen"})
        assert r.status_code == 403
        assert "Change type" not in (await b.get(f"{path}/settings")).text
        assert f'href="{path}/screens"' not in (await a.get(path)).text


async def test_slot_tabs(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await make_slot(http)
        page_slot = await make_slot(http, placement="page", name="Banner")
        for tab in ("", "/own", "/screens", "/settings"):
            r = await http.get(where + tab)
            assert r.status_code == 200
            current = re.findall(r'<a href="([^"]+)" aria-current="page"', r.text)
            assert current == [where + tab]
        for tab in ("", "/own", "/settings"):
            r = await http.get(page_slot + tab)
            assert r.status_code == 200 and f'href="{page_slot}/screens"' not in r.text
        assert (await http.get(f"{page_slot}/screens")).status_code == 404


async def sold_and_pending(pool: AsyncConnectionPool, positions: int = 2, extra: int = 0):
    """Mart's Home with Rush: one accepted IO on MON..MON+2, one pending on MON+1..MON+3
    (and, if `extra`, one pending IO of that many lines on MON)."""
    m = await market(pool)
    async with pool.connection() as conn:
        rush, _, _ = await kinds(conn, m, positions)
        a = await _sent(conn, m, [("day", MON, 3)], daypart=rush.id)
        await accept(conn, m.owner.id, a.id, {}, AT, stripe=PAY)
        b = await _sent(conn, m, [("day", MON + timedelta(1), 3)], daypart=rush.id)
        if extra:
            await _sent(conn, m, [("day", MON, 1)] * extra, daypart=rush.id)
    return m, a, b


async def test_sell_tab_shows_the_grid_runs_and_template(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, a, b = await sold_and_pending(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get(f"/slots/{m.slot.id}")).text
    assert len(re.findall(r'<th scope="col" class="d[ "]', page)) == 14
    assert "2広告主中1広告主販売済み、1広告主承認待ち" in page  # Tue
    assert "2広告主中1広告主販売済み、0広告主承認待ち" in page  # Mon
    assert "販売なし" in page and "販売停止" in page  # the weekend; closed Night
    assert f'href="/inbox/{a.id}"' in page and f'href="/inbox/{b.id}"' in page
    assert "承認待ち · あと" in page and "承認済み" in page
    assert re.search(r"3 / \d+（広告主×日）", page)
    assert "変更は販売済みの日には反映されません。" in page
    settings = (await ui_at.get(f"/slots/{m.slot.id}/settings")).text
    assert (
        "販売が残っている間は" in settings and 'name="placement"' not in settings
    )  # locked: no select
    assert "data-locked" not in page and "disabled" not in page


async def test_contested_cell_says_so(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    m, _, _ = await sold_and_pending(pool, extra=2)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get(f"/slots/{m.slot.id}")).text
    assert "競合1件" in page


async def test_copy_confirm_lists_replaced_and_skipped_slots(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        where = await rush_slot(pool, http)
        await make_slot(http, name="Till")
        register = await make_slot(http, name="Register")
        async with pool.connection() as conn:
            await _book_on(conn, tmp_path, sid_of(register), 0)
        r = await http.get(where)
        assert r.status_code == 200
        page = html.unescape(r.text).split('<h3 id="copy-h">Copy these kinds', 1)[1]
        assert f'action="{where}/timetable/copy"' in page
        replaced, skipped = page.split("Left as they are", 1)
        assert "Till" in replaced and "Register" not in replaced
        assert "Register" in skipped and "Till" not in skipped
        r = await http.post(f"{where}/timetable/copy")
        assert r.status_code == 303 and r.headers["location"].startswith(f"{where}?")
        page = (await http.get(r.headers["location"])).text
        assert "Copied to 1 slots." in page and "1 slots were not copied" in page


async def test_the_slot_list_leads_with_what_is_sold(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await sold_and_pending(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get("/slots")).text
    heads = re.findall(r'<th scope="col"[^>]*>(.+?)</th>', page)
    assert heads == ["名前", "掲載先", "スクリーン数", "今後30日", "承認待ち"]
    price = '<span class="nowrap">{}</span>'.format
    assert f"Rush · 最大2広告主 · {price('¥1,000/日')} · {price('¥6,000/週')}" in page  # a page
    assert "Night · 1広告主のみ" in page
    assert re.search(r"3 / \d+（広告主×日）", page) and 'data-label="承認待ち">1件<' in page
    nav = re.findall(r'<a href="(/inbox|/slots|/payable|/ads\?side=owner)"', page)
    assert nav == ["/inbox", "/slots", "/ads?side=owner", "/payable"]
    assert re.search(r'<a href="/inbox"[^>]*><span>掲載申込</span>', page)
    assert ">売上・入金<" in page
    ui_at.headers["Accept-Language"] = "en"
    page = (await ui_at.get("/slots")).text
    assert f"Noon · 1 advertiser · {price('¥1,000/day')}" in page


async def test_a_member_sees_io_numbers_without_inbox_links(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, a, _ = await sold_and_pending(pool)
    await login(pool, ui_at, await member(pool, await _user(pool, "r@example.com")))
    page = (await ui_at.get(f"/slots/{m.slot.id}")).text
    assert a.number and a.number in page and 'href="/inbox' not in page


async def _cells(pool: AsyncConnectionPool, sid: UUID) -> dict[str, str]:
    """The kinds' timetable form as drawn: every cell's kind id, or empty."""
    async with pool.connection() as conn:
        w = await dayparts.week(conn, sid)
    return {
        f"c-{wd}-{h}": str(w[wd, h]) if (wd, h) in w else "" for wd in range(7) for h in range(24)
    }


async def test_a_reel_is_made_painted_and_filled_on_the_own_tab(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from promoreel.playlist import items, reel_week, reels

    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, a, _ = await playlist_setup(pool, http, u)
        sid = UUID(where.rsplit("/", 1)[1])
        r = await http.post(f"{where}/reels", data={"name": "ランチ", "color": "#ff8800"})
        assert r.status_code == 303 and r.headers["location"] == f"{where}/own"
        async with pool.connection() as conn:
            [lunch] = await reels(conn, sid)
        own = (await http.get(f"{where}/own")).text
        assert f'data-kind="{lunch.id}"' in own and 'name="c-5-12" value=""' in own
        assert (
            "Playlists by day and hour" in own and "<span>3:00</span>" in own
        )  # what the grid is
        assert "The usual playlist plays at every hour." not in own
        assert (
            "Plays in every hour no other playlist is assigned to." in own
        )  # assigned, not "painted"
        # the usual playlist heads the palette; nothing is picked on either grid, so touching
        # an hour only previews it (on 番組表)
        assert own.index('data-kind=""') < own.index(f'data-kind="{lunch.id}"')
        sell = (await http.get(where)).text
        assert 'aria-pressed="true"' not in own and 'aria-pressed="true"' not in sell
        assert f'data-kind="{lunch.id}"' in own
        assert ' class="kind"' not in own  # no stripes: the preview says what a kind's hour holds
        assert "Remove this playlist" in own  # its delete waits behind a disclosure
        assert 'class="unsaved"' in own and 'class="unsaved"' in (await http.get(where)).text
        assert f'data-kind="{lunch.id}"' not in (await http.get(where)).text  # 販売 has no reels
        r = await http.post(f"{where}/own/timetable", data={"c-5-12": str(lunch.id)})
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/own")
        empty = "Nothing in it yet, so the usual playlist plays in its hours."
        assert empty in (await http.get(f"{where}/own")).text  # painted, but nothing to play
        r = await http.post(f"{where}/playlist", data={"ad_id": str(a), "reel_id": str(lunch.id)})
        assert r.status_code == 303
        async with pool.connection() as conn:
            assert await reel_week(conn, sid) == {(5, 12): lunch.id}
            assert [i.ad_id for i in await items(conn, sid, lunch.id)] == [a]
        page = (await http.get(f"{where}/own")).text
        assert f'name="c-5-12" value="{lunch.id}"' in page  # the grid draws what it saves
        assert "Sat 12–13" in page[page.index("ランチ") :] and empty not in page


async def test_reel_routes_refuse_other_orgs_and_bad_cells(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from promoreel.playlist import create_reel, reel_week

    u = await owner_admin(pool)
    v = await owner_admin(pool, "v@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, a, _ = await playlist_setup(pool, http, u)
        sid = UUID(where.rsplit("/", 1)[1])
        async with pool.connection() as conn:
            m = await accounts.membership(conn, u.id)
            assert m
            lunch = await create_reel(conn, m[0].id, sid, "ランチ", "#ff8800")
        bad = {"c-0-0": "not-a-uuid", "c-0-1": str(lunch.id)}
        r = await http.post(f"{where}/own/timetable", data=bad)
        assert r.status_code == 400 and "No such reel." in r.text
        async with pool.connection() as conn:
            assert await reel_week(conn, sid) == {}
    async with ui(db_url, schema, tmp_path) as http2:
        http2.headers["Accept-Language"] = "en"
        await login(pool, http2, v)
        theirs = await make_slot(http2)
        r = await http2.post(f"{theirs}/reels/{lunch.id}/remove")
        assert r.status_code == 400 and "No such reel." in r.text
        r = await http2.post(
            f"{theirs}/playlist", data={"ad_id": str(a), "reel_id": str(lunch.id)}
        )
        assert r.status_code == 400
        r = await http2.post(f"{theirs}/own/timetable", data={"c-0-0": str(lunch.id)})
        assert r.status_code == 400 and "No such reel." in r.text  # another slot's reel


async def test_saving_the_kinds_timetable_keeps_reel_hours(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from promoreel.playlist import create_reel, reel_week, save_reel_week

    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        sid = UUID(where.rsplit("/", 1)[1])
        async with pool.connection() as conn:
            [kind] = await dayparts.live(conn, sid)
            m = await accounts.membership(conn, u.id)
            assert m
            lunch = await create_reel(conn, m[0].id, sid, "ランチ", "#ff8800")
            await save_reel_week(conn, m[0].id, sid, {(5, 12): lunch.id})
        cells = await _cells(pool, sid) | {"c-5-12": str(kind.id)}
        assert (await http.post(f"{where}/timetable", data=cells)).status_code == 303
        async with pool.connection() as conn:
            assert await reel_week(conn, sid) == {(5, 12): lunch.id}


async def test_removing_a_reel_returns_its_hours_to_the_default(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from promoreel.playlist import create_reel, reel_week, save_reel_week

    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        sid = UUID(where.rsplit("/", 1)[1])
        async with pool.connection() as conn:
            m = await accounts.membership(conn, u.id)
            assert m
            lunch = await create_reel(conn, m[0].id, sid, "ランチ", "#ff8800")
            await save_reel_week(conn, m[0].id, sid, {(5, 12): lunch.id})
        page = (await http.get(f"{where}/own")).text
        assert "Mon–Fri All day; Sat 0–12, 13–24; Sun All day" in page
        r = await http.post(f"{where}/reels/{lunch.id}/remove")
        assert r.status_code == 303 and r.headers["location"] == f"{where}/own"
        page = (await http.get(f"{where}/own")).text
        assert (
            "ランチ" not in page and 'class="grid"' not in page
        )  # one playlist again: no timetable
        assert "Mon–Sun All day" in page  # the default's hours
        async with pool.connection() as conn:
            assert await reel_week(conn, sid) == {}


async def test_the_phone_page_has_no_header(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        for ua in (PHONE, IPAD):  # bare for everyone, phone or computer
            http.headers["User-Agent"] = ua
            r = await http.get("/pair?code=ABCD-EFGH")
            assert r.status_code == 200 and '<main id="main">' in r.text
            for gone in ("<header", "popover", 'action="/logout"', "/lang/", 'class="skip"'):
                assert gone not in r.text, gone


async def test_the_phone_page_asks_only_name_venue_slot(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        await login(pool, http, await owner_admin(pool))
        one = await make_slot(http)
        await approve(pool, one.rsplit("/", 1)[1])
        await a_place(pool, one, "Shop")
        r = await http.get("/pair?code=ABCD-EFGH")  # one: the form here, not the Screens tab
        assert r.status_code == 200 and PHONE_BODY.search(r.text)
        page = r.text
        assert '<form method="post" action="/pair">' in page
        assert '<input type="hidden" name="code" value="ABCD-EFGH">' in page  # from the QR
        assert "XXXX-XXXX" not in page and "<h1" not in page
        one_id = one.rsplit("/", 1)[1]
        assert f'<input type="hidden" name="slot_id" value="{one_id}">' in page
        assert '<select name="slot_id"' not in page
        assert ">Name<input" in page and '<select name="venue_id">' in page
        assert ">Shop</option>" in page
        two = await make_slot(http, name="Door")
        await approve(pool, two.rsplit("/", 1)[1])
        await make_slot(http, name="Shop page", placement="page")
        page = (await http.get("/pair?code=ABCD-EFGH")).text
        assert '<select name="slot_id" required>' in page
        assert 'type="hidden" name="slot_id"' not in page
        for where in (one, two):
            assert f'<option value="{where.rsplit("/", 1)[1]}">' in page
        assert page.count('<option value="') == 5  # Choose…, two slots, two venues: no page slot
        page = (await http.get("/pair")).text  # no code in the link: typed
        assert 'placeholder="XXXX-XXXX" value=""' in page and 'name="code" required' in page


async def test_sign_in_returns_to_the_page_that_sent_you(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        r = await http.get("/pair?code=ABCD-EFGH")
        assert r.headers["location"] == "/login?next=%2Fpair%3Fcode%3DABCD-EFGH"
        page = (await http.get(r.headers["location"])).text
        assert 'data-next="/pair?code=ABCD-EFGH"' in page
        u = await owner_admin(pool)
        r = await login(pool, http, u, next="/pair?code=ABCD-EFGH")
        assert r.json()["redirect"] == "/pair?code=ABCD-EFGH"
        for n, away in enumerate(("//evil.example/x", "https://evil.example")):  # never off site
            other = await owner_admin(pool, f"r{n}@example.com")
            assert (await login(pool, http, other, next=away)).json()["redirect"] == "/"


async def test_a_wrong_code_is_said_in_japanese(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "ja"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        r = await http.post(
            f"{where}/screens",
            data={
                "code": "AAAA-AAAA",
                "name": "Till",
                "venue_id": await a_place(pool, where, "S"),
            },
        )
        assert r.status_code == 400 and "That code is not valid." not in r.text


async def test_a_claim_with_no_answer_in_time_says_so_on_the_tab(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from promoreel import pairing  # noqa: PLC0415
    from ohra import AskTimeoutError  # noqa: PLC0415

    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        await approve(pool, where.rsplit("/", 1)[1])

        async def too_slow(*_: object, **__: object) -> object:
            raise AskTimeoutError("no reply in time")

        monkeypatch.setattr(pairing, "ask", too_slow)
        r = await http.post(
            f"{where}/screens",
            data={
                "code": "AAAA-AAAA",
                "name": "Till",
                "venue_id": await a_place(pool, where, "S"),
            },
        )
        assert r.status_code == 503 and "Something went wrong. Please try again." in r.text
        assert 'value="Till"' in r.text


async def test_an_owner_ends_a_slot(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    await login(pool, ui_at, await owner_admin(pool))
    path = await make_slot(ui_at)
    assert f'action="{path}/end"' in (await ui_at.get(f"{path}/settings")).text
    r = await ui_at.post(f"{path}/end")
    assert (r.status_code, r.headers["location"]) == (303, "/slots")
    assert path not in (await ui_at.get("/slots")).text


async def test_turn_the_integration_off(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        await make_slot(http)
        key = key_of((await http.post("/settings/integration", data=ON)).text)
        r = await http.post("/settings/integration/off")
        assert (r.status_code, r.headers["location"]) == (303, "/settings/integration")
        assert "Connect your member app" in (await http.get("/settings/integration")).text
        bearer = {"Authorization": f"Bearer {key}"}
        assert (await http.get("/owner/v1/scans/x", headers=bearer)).status_code == 401


async def test_an_admin_sets_the_news_feed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from promoreel.slots import news_url  # noqa: PLC0415

    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "ja"
        await login(pool, http, u)
        where = await make_slot(http)
        sid = UUID(where.rsplit("/", 1)[1])
        page = (await http.get(f"{where}/settings")).text
        assert f'action="{where}/news"' in page
        r = await http.post(f"{where}/news", data={"url": "https://93.184.216.34/feed"})
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/settings")
        async with pool.connection() as conn:
            assert await news_url(conn, sid) == "https://93.184.216.34/feed"
        r = await http.post(f"{where}/news", data={"url": "http://127.0.0.1/feed"})
        assert r.status_code == 400 and "このアドレスは使えません。" in r.text
        assert "http://127.0.0.1/feed" in r.text  # what was typed stays
        r = await http.post(f"{where}/news", data={})  # empty clears
        async with pool.connection() as conn:
            assert await news_url(conn, sid) is None
        async with pool.connection() as conn:  # a member may not set it
            m = await accounts.membership(conn, u.id)
            assert m
            staff = await accounts._insert_user(conn, "staff@example.com", "S")  # pyright: ignore[reportPrivateUsage]
            await conn.execute(
                "insert into org_members (org_id, user_id, role) values (%s, %s, 'member')",
                (m[0].id, staff.id),
            )
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, staff)
        r = await http.post(f"{where}/news", data={"url": "https://93.184.216.34/feed"})
        assert r.status_code == 403


async def test_add_widget_from_the_own_tab(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        before = (await http.get(f"{where}/own")).text
        assert "Nothing in the playlist yet." in before
        r = await http.post(f"{where}/playlist", data={"widget": "weather"})
        assert r.status_code == 303
        page = (await http.get(f"{where}/own")).text
        assert "Nothing in the playlist yet." not in page
        assert '<span class="name">Weather</span> <span class="quiet">30 s</span>' in page
        r = await http.post(f"{where}/playlist", data={"widget": "clock"})
        assert r.status_code == 400


async def test_add_list_offers_widgets_first(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        page = (await http.get(f"{where}/own")).text
        w = 'name="widget" value="'
        keys = (w + 'weather"', w + 'news"', 'name="ad_id"')
        i = [page.index(x) for x in keys]
        assert i == sorted(i)
        await http.post(f"{where}/playlist", data={"widget": "weather"})
        page = (await http.get(f"{where}/own")).text
        assert 'name="widget" value="weather"' not in page
        assert 'name="widget" value="news"' in page


async def test_own_tab_loads_the_widget_player(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        where = await make_slot(http)
        own = (await http.get(f"{where}/own")).text
        assert '<script type="module" src="/static/design/widgets.js">' in own


async def test_a_page_slot_is_offered_no_widgets(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_playlist import _ad  # pyright: ignore[reportPrivateUsage]

    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        where = await make_slot(http, placement="page")
        async with pool.connection() as conn:
            m = await accounts.membership(conn, u.id)
            assert m
            await _ad(conn, m[0], name="Sale")
        page = (await http.get(f"{where}/own")).text
        assert 'name="ad_id"' in page and 'name="widget"' not in page


async def test_a_widget_tile_says_it_needs_a_screens_prefecture(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    need = "Needs a screen whose venue has a prefecture."
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        await http.post(f"{where}/playlist", data={"widget": "weather"})
        assert need in (await http.get(f"{where}/own")).text  # no screen
        slot = where.rsplit("/", 1)[1]
        async with pool.connection() as conn:  # a paired screen at a venue in Tokyo
            await conn.execute(
                "insert into venues (org_id, name, prefecture)"
                " select org_id, 'Tokyo', 13 from slots where id = %s",
                (slot,),
            )
            await conn.execute(
                "insert into screens (slot_id, name, token_hash, paired_at, venue_id)"
                " select %s, 'T', gen_random_uuid()::text, now(), id from venues"
                " where name = 'Tokyo'",
                (slot,),
            )
        assert need not in (await http.get(f"{where}/own")).text


async def test_a_news_tile_says_it_needs_a_feed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    need = "Needs a news feed in Settings."
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        await http.post(f"{where}/playlist", data={"widget": "news"})
        page = (await http.get(f"{where}/own")).text
        assert need in page and "Needs a screen whose venue" not in page  # news needs no place
        assert f'<a href="{where}/settings#news">{need}</a>' in page  # straight to where it's set
        async with pool.connection() as conn:
            await conn.execute(
                "update slots set news_url = 'https://93.184.216.34/feed' where id = %s",
                (where.rsplit("/", 1)[1],),
            )
        assert need not in (await http.get(f"{where}/own")).text


async def test_weather_is_offered_only_in_japan(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        await conn.execute("update install set timezone = 'America/New_York'")
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        where, _, _ = await playlist_setup(pool, http, u)
        page = (await http.get(f"{where}/own")).text
        assert 'value="news"' in page and 'value="weather"' not in page
        r = await http.post(f"{where}/playlist", data={"widget": "weather"})
        assert r.status_code == 400


async def test_a_new_slot_starts_in_the_installations_zone(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        await conn.execute("update install set timezone = 'America/New_York'")
    u = await owner_admin(pool)
    await set_up(pool, u)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        form = (await http.get("/slots")).text
        assert '<option selected>America/New_York</option>' in form
        where = await make_slot(http, timezone="")
        async with pool.connection() as conn:
            cur = await conn.execute(
                "select timezone from slots where id = %s", (where.rsplit("/", 1)[1],)
            )
            assert await cur.fetchone() == ("America/New_York",)


async def test_a_slot_keeps_a_zone_off_the_list(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        where = await make_slot(http)
        async with pool.connection() as conn:
            await conn.execute(
                "update slots set timezone = 'Asia/Bangkok' where id = %s",
                (where.rsplit("/", 1)[1],),
            )
        page = (await http.get(f"{where}/settings")).text
        assert "<option selected>Asia/Bangkok</option>" in page


PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
IPAD = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0 Safari"
IPAD_MOBILE = "Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"
ANDROID_TAB = "Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
NOT_SUPPORTED = "Phones are not supported. Please use a computer or a tablet."
PHONE_BODY = re.compile(r'<body[^>]*class="[^"]*\bphone\b')


async def test_only_sign_in_and_pair_work_on_phones(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        page = await http.get("/login")
        assert NOT_SUPPORTED not in page.text and PHONE_BODY.search(page.text)
        assert "user-agent" in page.headers["vary"].lower()
        u = await owner_admin(pool)
        await login(pool, http, u)
        r = await http.get("/slots")  # not set up yet: the wizard, which a phone isn't sent either
        assert r.status_code == 303 and r.headers["location"] == "/start"
        assert NOT_SUPPORTED in (await http.get("/start")).text
        await set_up(pool, u)
        slots = (await http.get("/slots")).text
        assert NOT_SUPPORTED in slots and 'href="/slots/' not in slots  # nothing else is sent
        pair = (await http.get("/pair")).text
        assert "<header" not in pair and "<main" in pair  # only the page's own
        assert (await http.get("/screen")).status_code == 200
        assert NOT_SUPPORTED not in (await http.get("/screen")).text
        for ua in (IPAD, IPAD_MOBILE, ANDROID_TAB):
            http.headers["User-Agent"] = ua
            page = await http.get("/slots")
            assert NOT_SUPPORTED not in page.text and not PHONE_BODY.search(page.text)
    css = (Path(__file__).parent.parent / "src/promoreel/static/app.css").read_text()
    assert "body:not(.phone-ok)" not in css and "@media (max-width: 40rem)" not in css


async def test_a_phone_pairs_from_the_pair_form(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a = await owner_admin(pool)
    b = await owner_admin(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as hb:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        await login(pool, http, a)
        await login(pool, hb, b)
        one = await make_slot(http)
        await approve(pool, one.rsplit("/", 1)[1])
        page_slot = (await make_slot(http, name="Shop page", placement="page")).rsplit("/", 1)[1]
        theirs = (await make_slot(hb)).rsplit("/", 1)[1]
        shop = await a_place(pool, one, "Shop")
        one = one.rsplit("/", 1)[1]
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        data = {"code": "AAAA-AAAA", "slot_id": one, "name": "Till 1", "venue_id": shop}
        r = await http.post("/pair", data=data)
        assert r.status_code == 400 and "That code is not valid." in r.text
        assert 'value="Till 1"' in r.text and PHONE_BODY.search(r.text)
        r = await http.post("/pair", data={**data, "code": wait["code"], "name": " "})
        assert r.status_code == 400 and "Give the screen a name." in r.text
        for other in (theirs, page_slot, "not-a-uuid"):  # never a claim for these
            r = await http.post("/pair", data={**data, "code": wait["code"], "slot_id": other})
            assert r.status_code == 404 and PHONE_BODY.search(r.text)  # said, on a phone
        r = await http.post("/pair", data={**data, "code": wait["code"]})
        assert r.status_code == 303 and r.headers["location"].startswith("/pair?screen=")
        waiting = (await http.get(r.headers["location"])).text  # a reload asks again, not posts
        assert "Waiting for the screen" in waiting and 'action="/pair"' not in waiting
        paired = await http.post("/screen/pair/wait", json=wait)
        assert paired.status_code == 200 and paired.json()["token"]
        assert await screen_place(pool, paired.json()["screen"]) == "Shop"
        other = await http.post("/pair", data=data, headers={"Origin": "https://evil.example"})
        assert other.status_code == 403  # same-origin, as the Screens tab's form
        assert PHONE_BODY.search(other.text)  # why, not "phones are not supported"


async def test_the_phone_page_offers_a_waiting_slot(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        await login(pool, http, await owner_admin(pool))
        only = "<p>Finish setup on a computer first.</p>"

        async def main() -> str:
            page = (await http.get("/pair?code=ABCD-EFGH")).text
            assert "<header" not in page
            return page.split('<main id="main">', 1)[1].split("</main>", 1)[0].strip()

        assert await main() == only  # nothing yet
        where = await make_slot(http)  # pending, at a venue
        await no_venues(pool)
        assert await main() == only  # no venue
        shop = await a_place(pool, where, "Shop")
        page = html.unescape(await main())  # the one slot, still waiting: offered
        assert 'action="/pair"' in page and "<select name=\"slot_id\"" not in page
        active = await make_slot(http, name="Door")
        await approve(pool, active.rsplit("/", 1)[1])
        page = html.unescape(await main())
        assert ">Checkout (waiting for approval)</option>" in page and ">Door</option>" in page
        shown = (await http.post("/screen/pair")).json()
        slot_id = where.rsplit("/", 1)[1]
        data = {"code": shown["code"], "slot_id": slot_id, "name": "T", "venue_id": shop}
        r = await http.post("/pair", data=data)  # the waiting slot takes the screen
        assert r.status_code == 303
        wait = {"code": shown["code"], "secret": shown["secret"]}
        assert (await http.post("/screen/pair/wait", json=wait)).status_code == 200
        done = html.unescape((await http.get(r.headers["location"])).text)
        assert "<p>Connected to Checkout.</p>" in done


async def test_the_phone_makes_you_choose_among_slots(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)  # pending
        active = (await make_slot(http, name="Door")).rsplit("/", 1)[1]
        await approve(pool, active)
        shop = await a_place(pool, where, "Shop")
        page = html.unescape((await http.get("/pair?code=ABCD-EFGH")).text)
        assert '<select name="slot_id" required><option value="">Choose…</option>' in page
        assert "selected" not in page.split('name="slot_id"', 1)[1]  # no slot chosen for you
        shown = (await http.post("/screen/pair")).json()
        data = {"code": shown["code"], "name": "T", "venue_id": shop}
        r = await http.post("/pair", data={**data, "slot_id": ""})  # a hand-made empty choice
        assert r.status_code == 400 and 'action="/pair"' in r.text and PHONE_BODY.search(r.text)
        r = await http.post("/pair", data={**data, "slot_id": active, "name": " "})
        assert r.status_code == 400  # refused for its name: the chosen slot stays chosen
        assert f'<option value="{active}" selected>Door</option>' in r.text
        r = await http.post("/pair", data={**data, "slot_id": active})  # the code was not spent
        assert r.status_code == 303


async def test_the_screens_tab_takes_a_screen_while_the_slot_waits(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)  # pending
        shop = await a_place(pool, where, "Shop")
        page = html.unescape((await http.get(f"{where}/screens")).text)
        assert f'action="{where}/screens"' in page
        assert "the operator's approval" not in page
        shown = (await http.post("/screen/pair")).json()
        data = {"code": shown["code"], "name": "Door", "venue_id": shop}
        assert (await http.post(f"{where}/screens", data=data)).status_code == 303
        await no_venues(pool)
        page = html.unescape((await http.get(f"{where}/screens")).text)
        assert f'action="{where}/screens"' not in page and "Not done yet: a venue" in page
        await a_place(pool, where, "Shop")
        for status, says in (
            ("rejected", "<p>This slot was not approved.</p>"),
            ("ended", "<p>This slot has ended.</p>"),
        ):  # no form for a slot that takes no screen
            async with pool.connection() as conn:
                await conn.execute("update slots set status = %s", (status,))
            page = (await http.get(f"{where}/screens")).text
            assert f'action="{where}/screens"' not in page and says in page


async def test_a_rejected_or_ended_slot_still_refuses_a_screen(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        slot_id = where.rsplit("/", 1)[1]
        shop = await a_place(pool, where, "Shop")
        shown = (await http.post("/screen/pair")).json()
        data = {"code": shown["code"], "slot_id": slot_id, "name": "T", "venue_id": shop}
        for status, says in (
            ("rejected", "This slot was not approved."),
            ("ended", "This slot has ended."),
        ):
            async with pool.connection() as conn:
                await conn.execute("update slots set status = %s", (status,))
            r = await http.post("/pair", data=data)
            assert r.status_code == 400 and says in r.text
            assert 'action="/pair"' not in r.text  # and it isn't offered
        await approve(pool, slot_id)
        assert (await http.post("/pair", data=data)).status_code == 303  # the code was not spent


async def test_a_new_device_for_a_listed_screen_is_not_gated(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        slot_id = UUID(where.rsplit("/", 1)[1])
        async with pool.connection() as conn:
            screen, _ = await paired(conn, slot_id)
            await conn.execute("update slots set status = 'pending' where id = %s", (slot_id,))
        shown = (await http.post("/screen/pair")).json()
        r = await http.post(
            f"{where}/screens/{screen.id}/device", data={"code": shown["code"]}
        )
        assert "approved yet" not in r.text and r.status_code == 303


async def test_the_phone_says_paired_and_offers_close(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a = await owner_admin(pool)
    b = await owner_admin(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as hb:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = PHONE
        await login(pool, http, a)
        await login(pool, hb, b)
        one = await make_slot(http)
        await approve(pool, one.rsplit("/", 1)[1])
        shop = await a_place(pool, one, "Shop")
        shown = (await http.post("/screen/pair")).json()
        wait = {"code": shown["code"], "secret": shown["secret"]}
        data = {"code": wait["code"], "slot_id": one.rsplit("/", 1)[1], "name": "Till 1"}
        r = await http.post("/pair", data={**data, "venue_id": shop})
        url = r.headers["location"]
        page = html.unescape((await http.get(url)).text)
        assert "Waiting for the screen" in page
        assert f'id="pair" hx-get="{url}&poll=1"' in page
        assert 'hx-trigger="every 2s" hx-select="#pair" hx-swap="outerHTML"' in page
        assert (await http.get(url + "&poll=1")).status_code == 204  # not collected yet
        paired = await http.post("/screen/pair/wait", json=wait)
        sid = paired.json()["screen"]
        done = await http.get(url + "&poll=1")
        assert done.status_code == 200 and "<p>Connected to Checkout.</p>" in done.text
        assert "<p>You can close this page now.</p>" in done.text
        assert "<button" not in done.text  # a page opened from a QR can't close itself
        assert "Paired as" not in done.text and "<header" not in done.text
        assert "hx-trigger" not in done.text
        # the claim's time is long past and the screen never came
        old = int(time.time()) - int(PAIRING_TTL.total_seconds()) - 1
        late = f"/pair?screen={uuid4()}&at={old}"
        gone = await http.get(late + "&poll=1")
        assert "The screen didn&#39;t connect." in gone.text or "didn't connect" in gone.text
        assert "hx-trigger" not in gone.text
        # a screen of another org never shows its name
        other = await hb.get(f"/pair?screen={sid}&at={int(time.time())}&poll=1")
        assert other.status_code == 204 and "Till 1" not in other.text


async def test_the_screens_tab_shows_a_new_screen_in_place(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await owner_admin(pool))
        one = await make_slot(http)
        await approve(pool, one.rsplit("/", 1)[1])
        sid = one.rsplit("/", 1)[1]
        page = (await http.get(f"{one}/screens")).text
        assert 'id="screens"' in page and f'hx-get="/slots/{sid}/screens?n=0"' in page
        assert 'hx-trigger="every 5s" hx-select="#screens" hx-swap="outerHTML"' in page
        assert (await http.get(f"{one}/screens?n=0")).status_code == 204
        async with pool.connection() as conn:
            await paired(conn, UUID(sid))
        r = await http.get(f"{one}/screens?n=0")
        assert r.status_code == 200 and "Till" in r.text and "screens?n=1" in r.text
        assert (await http.get(f"{one}/screens?n=1")).status_code == 204


async def _plays_on(pool: AsyncConnectionPool, *hosts: str) -> UUID:
    """A page slot of the market's owner that plays on these (verified, ticked) sites."""
    from test_sites import NOW

    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        ids = set[UUID]()
        for h in hosts:
            site = await sites.add(conn, m.owner.id, h, by, NOW)
            await sites.mark_verified(conn, m.owner.id, site.id, by, NOW)
            ids.add(site.id)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, ids, by, NOW)
    return m.slot.id


async def _noted(pool: AsyncConnectionPool, slot: UUID) -> list[tuple[str, int]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select origin, tries from slot_site_refused where slot_id = %s order by origin",
            (slot,),
        )
        return await cur.fetchall()


async def test_a_page_slot_answers_only_its_sites(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot = await _plays_on(pool, "example.com")
    async with ui(db_url, schema, tmp_path) as http:
        got = lambda o: http.get(f"/slot/{slot}", headers={"Origin": o})  # noqa: E731
        ok = await got("https://www.example.com")
        assert ok.headers["access-control-allow-origin"] == "*"
        assert ok.status_code == 200 and "origin" in ok.headers["vary"].lower()
        no = await got("https://other.example")
        assert (no.status_code, no.json()) == (403, {"error": "site not allowed"})
        assert "origin" in no.headers["vary"].lower()
        assert (await got("https://example.com:8443")).status_code == 403
        for _ in range(100):
            if len(await _noted(pool, slot)) == 2:
                break
            await asyncio.sleep(0.05)
    assert await _noted(pool, slot) == [
        ("https://example.com:8443", 1),
        ("https://other.example", 1),
    ]


async def test_the_owners_own_pages_still_preview(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    page = await _plays_on(pool, "example.com")
    async with pool.connection() as conn:
        cur = await conn.execute(
            "update slots set placement = 'screen' where id <> %s returning id", (page,)
        )
        row = await cur.fetchone()
    assert row
    async with ui(db_url, schema, tmp_path) as http:
        for slot in (page, row[0]):
            url = f"/slot/{slot}?preview=1"
            assert (await http.get(url, headers={"Origin": UI})).status_code == 200
            bare = http.build_request("GET", url)
            del bare.headers["origin"]
            assert (await http.send(bare)).status_code == 200
            other = await http.get(url, headers={"Origin": "https://other.example"})
            assert other.status_code == 403
        null = await http.get(f"/slot/{page}", headers={"Origin": "null"})
        assert null.status_code == 403
        long = await http.get(f"/slot/{page}", headers={"Origin": "https://" + "x" * 3000})
        assert long.status_code == 403
        for o in ("https://other.example", "null"):  # a screen slot refuses too, notes nothing
            r = await http.get(f"/slot/{row[0]}", headers={"Origin": o})
            assert (r.status_code, r.json()) == (403, {"error": "site not allowed"})
        await asyncio.sleep(0.5)
    assert await _noted(pool, page) == [] and await _noted(pool, row[0]) == []


async def test_a_slot_with_no_site_plays_nowhere(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    m = await market(pool, sited=False)
    async with ui(db_url, schema, tmp_path) as http:
        r = await http.get(f"/slot/{m.slot.id}", headers={"Origin": "https://other.example"})
    assert (r.status_code, r.json()) == (403, {"error": "site not allowed"})


async def _sites_setup(pool: AsyncConnectionPool) -> tuple[UUID, UUID, UUID]:
    """The market's page slot, a verified example.com, and the signed-up owner's user id."""
    from test_sites import NOW

    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        site = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        await sites.mark_verified(conn, m.owner.id, site.id, by, NOW)
    return m.slot.id, site.id, by.id


async def _asks(http: httpx.AsyncClient, slot: UUID, origin: str = "https://example.com") -> int:
    return (await http.get(f"/slot/{slot}", headers={"Origin": origin})).status_code


async def test_a_web_slots_sites_are_ticked_and_take_effect(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    slot, site, _ = await _sites_setup(pool)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
    assert by
    await login(pool, ui_at, by)
    page = (await ui_at.get(f"/slots/{slot}/settings")).text
    assert "This slot plays nowhere until a site is ticked and verified." in page
    assert "example.com" in page and await _asks(ui_at, slot) == 403
    r = await ui_at.post(f"/slots/{slot}/sites", data={"site": str(site)})
    assert r.status_code == 303
    assert "plays nowhere" not in (await ui_at.get(f"/slots/{slot}/settings")).text
    assert await _asks(ui_at, slot) == 200
    r = await ui_at.post(f"/slots/{slot}/sites", data={})
    assert (r.status_code, r.headers["location"]) == (303, f"/slots/{slot}/settings")
    assert await _asks(ui_at, slot) == 403  # the very next request


async def test_add_and_verify_from_refused(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_sites import NOW

    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        await sites.record_refused(
            conn,
            [(m.slot.id, "https://shop.example.org", NOW)] * 3
            + [(m.slot.id, "http://localhost:8799", NOW)],
        )
    await login(pool, ui_at, by)
    page = (await ui_at.get(f"/slots/{m.slot.id}/settings")).text
    assert "Refused" in page and "shop.example.org" in page and "3 times" in page
    r = await ui_at.post(
        f"/slots/{m.slot.id}/sites/refused", data={"origin": "https://shop.example.org"}
    )
    assert (r.status_code, r.headers["location"]) == (303, "/settings/sites#shop.example.org")
    async with pool.connection() as conn:
        (site,) = [s for s in await sites.org_sites(conn, m.owner.id)]
        assert site.host == "shop.example.org" and site.verified_at is None
        assert await sites.slot_site_ids(conn, m.slot.id) == {site.id}
    page = (await ui_at.get(f"/slots/{m.slot.id}/settings")).text
    assert "not verified" in page and page.count("Add and verify") == 1  # localhost only
    r = await ui_at.post(
        f"/slots/{m.slot.id}/sites/refused", data={"origin": "http://localhost:8799"}
    )
    assert (r.status_code, r.headers["location"]) == (303, f"/slots/{m.slot.id}/settings")
    assert await _asks(ui_at, m.slot.id, "http://localhost:8799") == 200
    r = await ui_at.post(f"/slots/{m.slot.id}/sites/refused", data={"origin": "null"})
    assert r.status_code == 400


async def test_unticking_waits_for_sales(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from datetime import date

    from promoreel import bookings
    from test_ios import _sha, by_the_month  # pyright: ignore[reportPrivateUsage]
    from test_sites import NOW

    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        s = await sites.add(conn, m.owner.id, "example.com", by, NOW)
        await sites.mark_verified(conn, m.owner.id, s.id, by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {s.id}, by, NOW)
        await by_the_month(conn, m.slot.id)
        await bookings.book(
            conn, m.slot.id, await _sha(conn, m), date(2027, 1, 1), date(2027, 1, 31)
        )
    await login(pool, ui_at, by)
    r = await ui_at.post(f"/slots/{m.slot.id}/sites", data={})
    assert r.status_code == 400 and "locked while a slot on it has sales" in r.text
    async with pool.connection() as conn:
        assert await sites.slot_site_ids(conn, m.slot.id) == {s.id}


async def test_a_member_sees_but_cannot_change_sites(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_org_routes import member

    slot, site, uid = await _sites_setup(pool)
    async with pool.connection() as conn:
        admin = await accounts.get_user_by_email(conn, "r@example.com")
    assert admin
    hanako = await member(pool, admin)
    await login(pool, ui_at, hanako)
    page = (await ui_at.get(f"/slots/{slot}/settings")).text
    assert "example.com" in page and " disabled>" in page
    for path, data in (("sites", {"site": str(site)}), ("sites/refused", {"origin": "https://a.example"})):
        assert (await ui_at.post(f"/slots/{slot}/{path}", data=data)).status_code == 403
    assert await _asks(ui_at, slot) == 403


async def test_another_organizations_site_is_refused(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_sites import NOW

    slot, _, _ = await _sites_setup(pool)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        k = await accounts.get_user_by_email(conn, "k@example.com")
        assert by and k
        mine = await accounts.membership(conn, k.id)
        assert mine
        theirs = await sites.add(conn, mine[0].id, "other.example", k, NOW)
    await login(pool, ui_at, by)
    r = await ui_at.post(f"/slots/{slot}/sites", data={"site": str(theirs.id)})
    assert r.status_code == 400 and "No such site." in r.text
    async with pool.connection() as conn:
        assert await sites.slot_site_ids(conn, slot) == set()


async def test_a_junk_site_id_changes_nothing(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_sites import NOW

    slot, site, _ = await _sites_setup(pool)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        (mine,) = await sites.org_sites(conn, (await market_org(conn, slot)))
        await sites.set_slot_sites(conn, mine.org_id, slot, {site}, by, NOW)
    await login(pool, ui_at, by)
    r = await ui_at.post(f"/slots/{slot}/sites", data={"site": "junk"})
    assert r.status_code == 400 and "No such site." in r.text
    async with pool.connection() as conn:
        assert await sites.slot_site_ids(conn, slot) == {site}


async def market_org(conn: Any, slot: UUID) -> UUID:
    cur = await conn.execute("select org_id from slots where id = %s", (slot,))
    return (await cur.fetchone())[0]


async def test_add_and_verify_under_htmx_redirects_for_a_public_origin(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_sites import NOW

    m = await market(pool, sited=False)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        await sites.record_refused(conn, [(m.slot.id, "https://shop.example.org", NOW)])
    await login(pool, ui_at, by)
    r = await ui_at.post(
        f"/slots/{m.slot.id}/sites/refused",
        data={"origin": "https://shop.example.org"},
        headers={"HX-Request": "true"},
    )
    assert r.headers["hx-redirect"] == "/settings/sites#shop.example.org"
    page = (await ui_at.get(f"/slots/{m.slot.id}/settings")).text
    assert 'href="/settings/sites#shop.example.org"' in page


async def test_a_screen_slot_needs_a_venue_first(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post("/slots", data=NEW)
        assert r.status_code == 400 and "Add a venue first." in r.text
        assert 'value="Checkout"' in r.text  # the form keeps what was typed
        async with pool.connection() as conn:
            assert await (await conn.execute("select count(*) from slots")).fetchone() == (0,)
        http.headers["Accept-Language"] = "ja"
        assert "先に設置場所を追加してください。" in (await http.post("/slots", data=NEW)).text
        r = await http.post("/slots", data={**NEW, "placement": "page"})  # web slots can
        assert r.status_code == 303


async def test_the_slots_list_shows_a_new_screen_in_place(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        user = await owner_admin(pool)
        await login(pool, http, user)
        await set_up(pool, user)  # its removed screen isn't counted
        sid = (await make_slot(http)).rsplit("/", 1)[1]
        await approve(pool, sid)
        page = (await http.get("/slots")).text
        assert '<div id="slot-list" hx-get="/slots?n=0" hx-trigger="every 5s"' in page
        assert 'hx-trigger="every 5s" hx-select="#slot-list" hx-swap="outerHTML"' in page
        assert (await http.get("/slots?n=0")).status_code == 204
        async with pool.connection() as conn:
            await paired(conn, UUID(sid))
        r = await http.get("/slots?n=0")
        assert r.status_code == 200 and 'hx-get="/slots?n=1"' in r.text
        assert (await http.get("/slots?n=1")).status_code == 204
        found = (await http.get("/slots?find=zzzz")).text  # a search still polls the plain list
        assert 'hx-get="/slots?n=1"' in found and "No screen has that ID." in found
        bad = await http.post("/slots", data={**NEW, "capacity": "x"})
        assert bad.status_code == 400 and 'hx-get="/slots?n=1"' in bad.text


async def test_the_phone_shows_the_code_it_will_claim(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["User-Agent"] = PHONE
        await login(pool, http, await owner_admin(pool))
        one = await make_slot(http)
        await approve(pool, one.rsplit("/", 1)[1])
        shop = await a_place(pool, one, "Shop")
        shown = (await http.post("/screen/pair")).json()
        typed = shown["code"].replace("-", "").lower()  # however the link spells it
        for lang, line in (
            ("ja", "<strong>{}</strong> と表示されているスクリーンを接続しますか？"),
            ("en", "Connect the screen showing <strong>{}</strong>?"),
        ):
            http.headers["Accept-Language"] = lang
            page = (await http.get(f"/pair?code={typed}")).text
            assert f"<p>{line.format(shown['code'])}</p>" in page
        assert page.index("<strong>") < page.index(">Name<input")
        assert f'<input type="hidden" name="code" value="{typed}">' in page  # still what it posts
        assert "<strong>" not in (await http.get("/pair")).text  # typed here: nothing to confirm
        page = (await http.get("/pair?code=%3Cb%3Ex")).text
        assert "<strong>&lt;B&gt;X</strong>" in page and "<B>" not in page
        data = {"code": typed, "slot_id": one.rsplit("/", 1)[1], "name": "Till", "venue_id": shop}
        assert (await http.post("/pair", data=data)).status_code == 303
        wait = {"code": shown["code"], "secret": shown["secret"]}
        paired = (await http.post("/screen/pair/wait", json=wait)).json()
        # where it joined, for the TV to say
        assert (paired["org"], paired["slot_name"]) == ("Mart r@example.com", "Checkout")


async def test_wrong_codes_count_per_user_too(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, b = await owner_admin(pool), await owner_admin(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        app = http._transport.app  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue, reportUnknownMemberType]

        def at(ip: str, who: httpx.AsyncClient | None = None) -> httpx.AsyncClient:
            """The same app from another address, signed in as `who` is."""
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=(ip, 1)),
                base_url=UI,
                headers=http.headers,
                cookies=who.cookies if who else None,
            )

        async def wrong(c: httpx.AsyncClient, where: str) -> int:
            data = {"code": "AAAA-AAAA", "slot_id": where.rsplit("/", 1)[1], "name": "Till"}
            r = await c.post("/pair", data={**data, "venue_id": places[where]})
            assert ("Too many wrong codes." in r.text) == (r.status_code == 429)
            return r.status_code

        await login(pool, http, a)
        mine = await make_slot(http)
        await approve(pool, mine.rsplit("/", 1)[1])
        places = {mine: await a_place(pool, mine)}
        for n in range(5):
            async with at(f"198.51.100.{n}", http) as c:
                assert await wrong(c, mine) == 400
        async with at("198.51.100.9", http) as c:  # an address with no wrong code yet
            assert await wrong(c, mine) == 429
        async with at("198.51.100.0") as c:  # another user, where the first typed one
            await login(pool, c, b)
            theirs = await make_slot(c)
            await approve(pool, theirs.rsplit("/", 1)[1])
            places[theirs] = await a_place(pool, theirs)
            assert await wrong(c, theirs) == 400


async def test_a_moved_screen_is_told(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """It gets the messages of the place it is at now."""
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, await owner_admin(pool))
        where = await make_slot(http)
        slot, kashiwa = UUID(where.rsplit("/", 1)[1]), await a_place(pool, where, "柏店")
        async with pool.connection() as conn:
            await pair_screen(conn, slot)
            cur = await conn.execute("select id from screens where slot_id = %s", (slot,))
            row = await cur.fetchone()
            assert row
        async with await AsyncConnection.connect(db_url, autocommit=True) as lc:
            await lc.execute(f"listen {CHANNEL}")
            r = await http.post(f"{where}/screens/{row[0]}/venue", data={"venue_id": kashiwa})
            assert r.status_code == 303
            told = [n.payload async for n in lc.notifies(timeout=1)]
    assert told == [str(slot)]


async def test_the_developers_guide_opens_signed_in_and_on_a_phone(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        assert "scan_expired" in (await http.get("/developers")).text
        http.headers["User-Agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"
        assert "scan_expired" in (await http.get("/developers")).text
