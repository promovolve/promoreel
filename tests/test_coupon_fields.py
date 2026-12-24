"""The coupon fields an owner defines: the advertiser fills them in, the owner's server gets them."""

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import coupon_fields, integrations
from promoreel.bookings import BookingError, Offer
from promoreel.coupon_fields import Field, fit
from promoreel.integrations import IntegrationError
from promoreel.ios import IoError, accept, get_io, io_lines, send, set_extras
from owner_spec import check
from test_account_routes import login
from test_io_routes import _draft  # pyright: ignore[reportPrivateUsage]
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import AT, MON, PAY, Market, add_line, market

JAN = Field("jan_code", "JANコード", "digits", 13, True)
OFF = Field("discount_yen", "Discount", "whole", None, True)
MEMO = Field("memo", "Memo", "text", None, False)
GIVEN = {"jan_code": "4901234567894", "discount_yen": "30"}
FILLED = [
    {"key": "jan_code", "name": "JANコード", "value": "4901234567894"},
    {"key": "discount_yen", "name": "Discount", "value": 30},
]


def test_fit_keeps_the_kinds_and_leaves_out_a_blank() -> None:
    fields = [JAN, OFF, MEMO]
    assert fit(fields, GIVEN | {"memo": "  ", "other": "x"}) == FILLED
    wide = {"jan_code": "０００１２３４５６７８９４", "discount_yen": " ３０ "}  # full width
    assert [f["value"] for f in fit(fields, wide)] == ["0001234567894", 30]
    assert fit([], GIVEN) == []
    assert fit([MEMO], {"memo": "緑茶　500ml"})[0]["value"] == "緑茶　500ml"  # a full-width space


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("jan_code", ""), ("jan_code", "123"), ("jan_code", "49012345678x4"),
        ("discount_yen", "-1"), ("discount_yen", "1.5"), ("discount_yen", "²"),
        ("discount_yen", "1" + "0" * 13), ("memo", "x" * 201), ("memo", "a\x00b"),
    ],
)  # fmt: skip
def test_fit_refuses_and_names_the_field(key: str, value: str) -> None:
    with pytest.raises(BookingError) as e:
        fit([JAN, OFF, MEMO], GIVEN | {key: value})
    names = {f.key: f.name for f in (JAN, OFF, MEMO)}
    assert names[key] in str(e.value)


async def _define(conn: AsyncConnection, m: Market, *fields: Field) -> Any:
    on = await integrations.org_integration(conn, m.owner.id)
    assert on
    for f in fields:
        await coupon_fields.add(conn, on.id, f)
    return on.id


async def test_defining_fields(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        iid = await _define(conn, m, JAN, OFF)
        assert await coupon_fields.of_owner(conn, m.owner.id) == [JAN, OFF]
        assert await coupon_fields.of_owner(conn, m.kiosk.id) == []
        for bad in (
            JAN,  # the key is taken
            Field("Jan", "J", "text", None, True), Field("9a", "J", "text", None, True),
            Field("a" * 33, "J", "text", None, True), Field("a", " ", "text", None, True),
            Field("a", "x" * 41, "text", None, True), Field("a", "J\x00", "text", None, True),
            Field("a", "J", "date", None, True), Field("a", "J", "digits", None, True),
            Field("a", "J", "digits", 33, True),
        ):  # fmt: skip
            with pytest.raises(IntegrationError):
                await coupon_fields.add(conn, iid, bad)
        await coupon_fields.add(conn, iid, Field("yen", "値引き額　円", "whole", None, True))
        await coupon_fields.remove(conn, iid, "yen")
        await coupon_fields.remove(conn, iid, "jan_code")
        assert await coupon_fields.of_owner(conn, m.owner.id) == [OFF]
        for n in range(9):
            await coupon_fields.add(conn, iid, Field(f"f{n}", "F", "text", None, False))
        with pytest.raises(IntegrationError):
            await coupon_fields.add(conn, iid, MEMO)


async def test_values_are_agreed_when_sent(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    offer = Offer("¥30 off", "TEA30", 14)
    async with pool.connection() as conn:
        iid = await _define(conn, m, JAN, OFF)
        line = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT
        )
        with pytest.raises(BookingError):
            await set_extras(conn, m.advertiser.id, line.io_id, offer, False, {})
        await set_extras(conn, m.advertiser.id, line.io_id, offer, False, GIVEN)
        await coupon_fields.add(conn, iid, Field("shelf", "Shelf", "text", None, True))

        async def go() -> None:
            await send(
                conn, m.advertiser.id, line.io_id, "Tea", "", "", {"price": "1"}, AT, stripe=PAY
            )

        with pytest.raises(IoError, match="Shelf"):  # the owner asks for more by now
            await go()
        await coupon_fields.remove(conn, iid, "shelf")
        await coupon_fields.remove(conn, iid, "discount_yen")  # and for less: it isn't sent
        await go()
        await coupon_fields.remove(conn, iid, "jan_code")  # after sending: agreed
        io = await get_io(conn, m.owner.id, line.io_id)
        assert io and io.offer_fields == FILLED[:1]
        await accept(conn, m.owner.id, io.id, {"price": "1"}, AT, stripe=PAY)
        (sold,) = await io_lines(conn, io.id)
        cur = await conn.execute(
            "select offer_fields from bookings where id = %s", (sold.booking_id,)
        )
        assert await cur.fetchone() == (FILLED[:1],)


async def test_no_coupon_asks_for_no_fields(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _define(conn, m, JAN)
        line = await add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, AT
        )
        await set_extras(conn, m.advertiser.id, line.io_id, None, False, {"jan_code": ""})
        values = {"price": "1"}
        await send(conn, m.advertiser.id, line.io_id, "Tea", "", "", values, AT, stripe=PAY)


async def test_from_the_owners_form_to_the_owners_server(
    pool: AsyncConnectionPool,
    ui_at: httpx.AsyncClient,
) -> None:
    m = await market(pool)
    ui_at.headers["Accept-Language"] = "en"
    await login(pool, ui_at, await _user(pool, "r@example.com"))  # the owner
    owner = httpx.Cookies(ui_at.cookies)
    url = "/settings/integration/fields"
    page = (await ui_at.get("/settings/integration")).text
    assert "Coupon fields" in page and "Example for your developers" not in page
    jan = {"name": "JAN <code>", "key": "jan_code", "kind": "digits", "digits": "13"}
    r = await ui_at.post(url, data=jan | {"required": "on"})
    assert r.status_code == 303
    await ui_at.post(url, data={"name": "Discount", "key": "discount_yen", "kind": "whole"})
    r = await ui_at.post(url, data=jan)
    assert r.status_code == 400 and "already" in r.text and 'value="JAN &lt;code&gt;"' in r.text
    page = (await ui_at.get("/settings/integration")).text
    assert "JAN &lt;code&gt;" in page and "<code>&gt;" not in page
    assert "Example for your developers" in page and "&#34;jan_code&#34;" in page

    await login(pool, ui_at, await _user(pool, "b@example.com"))  # the advertiser
    path = await _draft(ui_at, m)
    page = (await ui_at.get(path)).text
    assert 'name="field:jan_code"' in page and "JAN &lt;code&gt;" in page
    coupon = {"title": "¥30 off", "code": "TEA30", "days": "14"}
    r = await ui_at.post(f"{path}/extras", data=coupon | {"field:jan_code": "12"})
    assert r.status_code == 400 and "13 digits" in r.text and 'value="12"' in r.text
    r = await ui_at.post(f"{path}/extras", data={"field:jan_code": "4901234567894"})
    assert r.status_code == 400 and "needs a title" in r.text
    r = await ui_at.post(f"{path}/extras", data=coupon | {"field:jan_code": "4901234567894"})
    assert r.status_code == 303
    assert 'value="4901234567894"' in (await ui_at.get(path)).text
    r = await ui_at.post(f"{path}/send", data={"name": "Tea", "var:price": "1"})
    assert r.status_code == 303
    assert "4901234567894" in (await ui_at.get(path)).text

    ui_at.cookies = owner  # the owner reviews it
    io_id = path.rsplit("/", 1)[1]
    page = (await ui_at.get(f"/inbox/{io_id}")).text
    assert "4901234567894" in page and "JAN &lt;code&gt;" in page
    r = await ui_at.post(f"/inbox/{io_id}/accept", data={"var:price": "1"})
    assert r.status_code == 303

    async with pool.connection() as conn:  # a scan of it, and the owner's server
        on = await integrations.org_integration(conn, m.owner.id)
        assert on
        key = await integrations.rotate_key(conn, on.id)
        cur = await conn.execute(
            "insert into screens (slot_id, token_hash) values (%s, 'x') returning id", (m.slot.id,)
        )
        screen = (await cur.fetchone() or (None,))[0]
        await conn.execute(
            "insert into short_links (code, booking_id, screen_id, destination) "
            "select 'abc', id, %s, 'https://a.example/' from bookings where slot_id = %s",
            (screen, m.slot.id),
        )
        await conn.execute(
            "insert into scans (short_code, public_id, at) values ('abc', 'scan', now())"
        )
    ui_at.event_hooks["response"].append(check)
    bearer = {"Authorization": f"Bearer {key}"}
    r = await ui_at.post("/owner/v1/scans/scan/member", headers=bearer, json={"member": "m"})
    offer = {"title": "¥30 off", "code": "TEA30", "fields": {"jan_code": "4901234567894"}}
    assert r.json()["offer"] == offer
    code = {"code": r.json()["coupon"]["code"]}
    r = await ui_at.post("/owner/v1/coupons/check", headers=bearer, json=code)
    assert r.json()["offer"] == offer and r.json()["result"] == "usable"
    assert datetime.fromisoformat(r.json()["until"]) > datetime.now(UTC)


async def test_only_an_owner_admin_defines_them(
    pool: AsyncConnectionPool,
    ui_at: httpx.AsyncClient,
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    data = {"name": "A", "key": "a", "kind": "text"}
    assert (await ui_at.post("/settings/integration/fields", data=data)).status_code == 403
    assert (await ui_at.post("/settings/integration/fields/a/remove")).status_code == 403
