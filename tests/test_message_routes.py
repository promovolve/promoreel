import html
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import messages
from helpers import house_hand, pair_screen
from test_account_routes import advertiser_admin, login, ui
from test_op_routes import operator, org_of
from test_org_routes import member
from test_playlist import _slot  # pyright: ignore[reportPrivateUsage]
from test_slot_routes import owner_admin

FIRE = {"kind": "danger", "text": "Fire on floor 2", "show": "full", "minutes": "60"}
PHONE = {"User-Agent": "iPhone Mobile/15E148"}


async def up(pool: AsyncConnectionPool, org: UUID | None = None) -> list[messages.Message]:
    async with pool.connection() as conn:
        return await messages.active(conn, org, datetime.now(UTC))


async def place(pool: AsyncConnectionPool, org: UUID, name: str) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "insert into venues (org_id, name) values (%s, %s) returning id", (org, name)
        )
        row = await cur.fetchone()
        assert row
        return str(row[0])


async def text_of(r: httpx.Response) -> str:
    return html.unescape(r.text)


async def test_the_operator_confirms_then_sends(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    owner, op = await owner_admin(pool), await operator(pool)
    async with pool.connection() as conn:
        slot = await _slot(conn, await org_of(pool, owner), "Front", "screen")
        await pair_screen(conn, slot)
        await conn.execute("update screens set last_seen = now()")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        page = await text_of(await http.get("/op/messages"))
        assert 'name="where"' not in page and '#messages"' in page  # ヘルプ opens at its chapter
        r = await http.post("/op/messages", data=FIRE)
        page = await text_of(r)
        assert r.status_code == 200 and "Show on 1 connected screens?" in page
        assert "Ads stop on every owner's screens." in page and await up(pool) == []
        back = await text_of(await http.post("/op/messages", data={**FIRE, "edit": "1"}))
        assert ">Fire on floor 2</textarea>" in back and "connected screens?" not in back
        r = await http.post("/op/messages", data={**FIRE, "sure": "1"})
        assert (r.status_code, r.headers["location"]) == (303, "/op/messages")
        page = await text_of(await http.get("/op/messages"))
        assert "Fire on floor 2" in page and "Received by 0 of 1 screens" in page
        assert "Test · " in page  # the one it hasn't reached
        (m,) = await up(pool)
        r = await http.post(f"/op/messages/{m.id}/stop")
        assert (r.status_code, await up(pool)) == (303, [])


async def test_a_plain_member_can_send(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    owner = await owner_admin(pool)
    org, hanako = await org_of(pool, owner), await member(pool, owner)
    shibuya = await place(pool, org.id, "Shibuya")
    await place(pool, org.id, "Ueno")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, hanako)
        data = {**FIRE, "where": shibuya}
        page = await text_of(await http.post("/messages", data=data))
        assert "Ads stop." in page and "Shibuya" in page
        assert (await http.post("/messages", data={**data, "sure": "1"})).status_code == 303
        (m,) = await up(pool, org.id)
        assert (m.venue, m.full, m.sent_by) == ("Shibuya", True, "hanako@example.com")
        assert (await http.post(f"/messages/{m.id}/stop")).status_code == 303
        assert await up(pool, org.id) == []


async def test_an_owner_sees_but_cannot_stop_the_operators(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    owner, op = await owner_admin(pool), await operator(pool)
    async with pool.connection() as conn:
        m = await messages.send(
            conn, None, None, "danger", "Quake", True, 60, op.id, datetime.now(UTC)
        )
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, owner)
        page = await text_of(await http.get("/messages"))
        assert "Quake" in page and "Received by" not in page and "/stop" not in page
        assert "op@example.com" not in page
        assert (await http.post(f"/messages/{m}/stop")).status_code == 404
        assert (await http.get("/op/messages")).status_code == 403
        assert (await http.post("/op/messages", data={**FIRE, "sure": "1"})).status_code == 403
    assert [x.text for x in await up(pool)] == ["Quake"]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"text": " "}, "Enter the message."),
        ({"text": "x" * 201}, "At most 200 characters."),
        ({"text": "a\nb\nc\nd\ne\nf"}, "At most 5 lines."),
        ({"minutes": "45"}, "Choose how long."),
        ({"minutes": "x"}, "Choose how long."),
        ({"show": ""}, "Choose how it shows."),
        ({"kind": ""}, "Choose the type of message."),
        ({"kind": "x"}, "Choose the type of message."),
        ({"where": ""}, "Choose where."),
        ({"where": "x"}, "No such venue."),
        ({"where": str(uuid4())}, "No such venue."),
    ],
)
async def test_a_refused_message_keeps_what_was_typed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path,
    change: dict[str, str], error: str,
) -> None:  # fmt: skip
    owner = await owner_admin(pool)
    org = await org_of(pool, owner)
    for name in ("Shibuya", "Ueno"):
        await place(pool, org.id, name)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, owner)
        for sure in ("", "1"):
            data = {**FIRE, "where": "all", **change, "sure": sure}
            r = await http.post("/messages", data=data)
            page = await text_of(r)
            assert r.status_code == 400 and error in page
            assert f">{data['text']}</textarea>" in page
    assert await up(pool, org.id) == []


async def test_text_is_escaped(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        data = {**FIRE, "text": "<b>x</b>"}
        assert "<b>x</b>" not in (await http.post("/op/messages", data=data)).text
        await http.post("/op/messages", data={**data, "sure": "1"})
        page = (await http.get("/op/messages")).text
    assert "<b>x</b>" not in page and "&lt;b&gt;x&lt;/b&gt;" in page


async def test_staff_viewing_an_owner_cannot_send(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    owner, op = await owner_admin(pool), await operator(pool)
    org = await org_of(pool, owner)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        assert (await http.post(f"/op/orgs/{org.id}/view")).status_code == 303
        page = (await http.get("/messages")).text
        assert "<textarea" not in page
        assert (await http.post("/messages", data={**FIRE, "sure": "1"})).status_code == 403
    assert await up(pool, org.id) == []


async def test_a_phone_can_send(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """In an emergency a phone may be all there is; the pages it can't open link to this one."""
    owner, op, ad = await owner_admin(pool), await operator(pool), await advertiser_admin(pool)
    for user, home, path in ((owner, "/", "/messages"), (op, "/", "/op/messages")):
        async with ui(db_url, schema, tmp_path) as http:
            http.headers.update({**PHONE, "Accept-Language": "en"})
            await login(pool, http, user)
            page = (await http.get(home, follow_redirects=True)).text
            assert "Phones are not supported" in page and f'href="{path}"' in page
            page = (await http.get(path)).text
            assert '<body class="phone">' in page and "<textarea" in page
            assert (
                await http.post(path, data={**FIRE, "where": "all", "sure": "1"})
            ).status_code == 303
    async with ui(db_url, schema, tmp_path) as http:
        http.headers.update(PHONE)
        await login(pool, http, ad)
        assert "/messages" not in (await http.get("/", follow_redirects=True)).text


async def test_an_organisation_that_stops_has_no_message_left_up(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Suspended or leaving it changes nothing itself, so nobody could take its message down."""
    owner, op = await owner_admin(pool), await operator(pool)
    org = await org_of(pool, owner)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as shop:
        await login(pool, http, op)
        await login(pool, shop, owner)
        fire = {**FIRE, "where": "all", "sure": "1"}
        assert (await shop.post("/messages", data=fire)).status_code == 303
        r = await http.post(f"/op/orgs/{org.id}/suspend", data={"reason": "x"})
        assert (r.status_code, await up(pool, org.id)) == (303, [])
        assert (await http.post(f"/op/orgs/{org.id}/reinstate")).status_code == 303
        assert (await shop.post("/messages", data=fire)).status_code == 303
        assert (await shop.post("/org/leave")).status_code == 303
        assert await up(pool, org.id) == []


async def test_a_phone_on_the_advertiser_side_of_an_owner_has_the_link(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    await operator(pool)
    hand = await house_hand(pool)  # an account with both sides
    async with ui(db_url, schema, tmp_path) as http:
        http.headers.update(PHONE)
        await login(pool, http, hand)
        for side in ("owner", "advertiser"):
            assert (await http.post("/account/side", data={"side": side})).status_code == 303
            page = (await http.get("/", follow_redirects=True)).text
            assert 'href="/messages"' in page
        assert "<textarea" in (await http.get("/messages")).text


async def test_no_type_is_chosen_beforehand_and_the_confirm_step_previews_the_screen(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    owner = await owner_admin(pool)
    org = await org_of(pool, owner)
    shibuya = await place(pool, org.id, "Shibuya")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, owner)
        form = (await http.get("/messages")).text
        radios = re.findall(r'<input type="radio" name="kind"[^>]*>', form)
        assert len(radios) == 3 and not any("checked" in r for r in radios)
        data = {**FIRE, "kind": "caution", "text": 'Hot "today"', "show": "strip"}
        asked = await http.post("/messages", data={**data, "where": str(shibuya)})
        shown = re.search(r"<message-preview[^>]*>", asked.text)
        assert shown and 'kind="caution"' in shown[0] and 'by="Shibuya"' in shown[0]
        assert " full" not in shown[0] and "&#34;today&#34;</message-preview>" in asked.text
        assert '<input type="hidden" name="kind" value="caution">' in asked.text
        back = await http.post("/messages", data={**data, "where": "all", "edit": "1"})
        assert re.search(r'name="kind" value="caution"[^>]* checked', back.text)
