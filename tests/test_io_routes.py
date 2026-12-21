import html
import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from conftest import FIXED
from promoreel import accounts, bookings, dayparts, ios, schedule
from promoreel.accounts import User
from promoreel.ios import decline, get_io
from helpers import house_hand
from test_account_routes import login
from test_settlement import SIX, _in_review  # pyright: ignore[reportPrivateUsage]
from test_ios import FEB, MON, Market, bakery, by_the_month, give_ad, make_slot, market
from test_ios import MAR, month_line, site_on
from test_ios import _org, _sha  # pyright: ignore[reportPrivateUsage]
from fake_stripe import PAY, paying


async def test_withdrawing_a_held_io_without_stripe_says_so(
    pool: AsyncConnectionPool, ui_bare: httpx.AsyncClient
) -> None:
    from test_ios import _sent  # pyright: ignore  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
    await login(pool, ui_bare, await _user(pool, "b@example.com"))
    r = await ui_bare.post(f"/ios/{io.id}/withdraw")
    assert r.status_code == 400
    assert "Card payments aren't set up here." in html.unescape(r.text)
    async with pool.connection() as conn:
        got = await get_io(conn, m.advertiser.id, io.id)
    assert got and got.status == "pending"


async def _user(pool: AsyncConnectionPool, email: str) -> User:
    async with pool.connection() as conn:
        u = await accounts.get_user_by_email(conn, email)
    assert u
    return u


async def _io_of(http: httpx.AsyncClient, added: httpx.Response) -> str:
    """The draft IO a line went into: Add goes back to /book, whose draft list links it."""
    assert added.status_code == 303 and added.headers["location"].startswith("/book?")
    page = await http.get(added.headers["location"])
    found = re.search(r'href="(/ios/[0-9a-f-]+)"', page.text)
    assert found
    return found[1]


async def _draft(http: httpx.AsyncClient, m: Market, kiosk: bool = False) -> str:
    """One day, MON, on Home (or Door): the table's tap, then the market's ad chosen in the 申込書."""
    slot = m.kiosk_slot if kiosk else m.slot
    q = {"slot": str(slot.id), "by": "day", "from": str(MON)}
    page = (await http.get("/book", params=q)).text
    path = await _io_of(http, await http.post("/book/lines", data=_cell(page, MON)))
    assert (await http.post(f"{path}/ad", data={"version_id": str(m.version)})).status_code == 303
    return path


async def test_an_advertiser_books_and_sends_an_io(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    r = await ui_at.get("/book")
    assert r.status_code == 200 and "Home" in r.text and "Mart" in r.text
    path = await _draft(ui_at, m)
    assert re.fullmatch(r"/ios/[0-9a-f-]+", path)
    draft = await ui_at.get(path)
    assert (
        "¥1,000" in draft.text
        and 'name="var:price"' in draft.text
        and 'value="¥250"' in draft.text
        and "Untitled · " in draft.text
    )
    sent = await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥250"})
    assert (sent.status_code, sent.headers["location"]) == (303, path)
    page = await ui_at.get(path)
    assert "2026-0001" in page.text and "Waiting for an answer" in page.text
    assert "Withdraw</button>" in page.text
    assert "2026-0001" in (await ui_at.get("/ios")).text
    gone = await ui_at.post(path + "/withdraw")
    assert gone.status_code == 303 and "Withdrawn" in (await ui_at.get(path)).text


async def test_a_price_changed_since_adding_is_shown_before_sending(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    async with pool.connection() as conn:
        await conn.execute("update dayparts set price_day = price_day * 2")
    form = {"name": "Winter", "var:price": "¥250"}
    first = await ui_at.post(path + "/send", data=form)
    # not sent at the old price: the new total, and why
    assert first.status_code == 400 and "¥2,000" in first.text and "¥1,000" not in first.text
    assert "The owner changed a price" in first.text
    again = await ui_at.post(path + "/send", data=form)  # seen: sends at the new price
    assert (again.status_code, again.headers["location"]) == (303, path)


async def test_another_advertisers_io_is_404(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await accounts.get_user_by_email(conn, "op@example.com")
        assert op
        await _org(conn, "b2@example.com", "Other", "advertiser", op)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "b2@example.com"))
    assert (await ui_at.get(path)).status_code == 404
    assert (await ui_at.post(path + "/send", data={"name": "x"})).status_code == 404
    assert (await ui_at.post(path + "/withdraw")).status_code == 404


async def test_an_owner_cannot_book(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert (await ui_at.get("/book")).status_code == 403


async def test_send_errors_keep_the_form(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    r = await ui_at.post(path + "/send", data={"name": " ", "var:price": "¥999"})
    assert r.status_code == 400
    assert "Give the IO a name." in r.text and 'value="¥999"' in r.text
    ui_at.cookies.set("lang", "ja")
    ja = await ui_at.post(path + "/send", data={"name": " "})
    assert "広告掲載申込に名前をつけてください。" in ja.text


async def test_a_blank_value_can_be_sent(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    r = await ui_at.post(path + "/send", data={"name": "Winter", "var:price": ""})
    assert (r.status_code, r.headers["location"]) == (303, path)
    async with pool.connection() as conn:
        cur = await conn.execute("select status from ios")
        assert await cur.fetchall() == [("pending",)]
        cur = await conn.execute("select suggested from io_vars")
        assert await cur.fetchall() == [("",)]


async def test_remove_refuses_a_line_of_another_io(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    first = await _draft(ui_at, m)
    await ui_at.post(first + "/send", data={"name": "One", "var:price": "¥1"})
    second = await _draft(ui_at, m)
    assert second != first
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select l.id from io_lines l join ios i on i.id = l.io_id where i.status = 'pending'"
        )
        row = await cur.fetchone()
    assert row
    assert (await ui_at.post(f"{second}/lines/{row[0]}/remove")).status_code == 404


async def test_the_advertiser_list_leaves_out_ios_where_the_org_is_the_owner(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from promoreel import accounts  # noqa: PLC0415
    from test_ios import _sent, make_slot  # pyright: ignore  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        slot = await make_slot(conn, h, "House")
        await paying(conn, h)
        await _sent(conn, m, [("day", MON, 3)], slot=slot)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})
    assert "2026-0001" not in (await ui_at.get("/ios")).text
    await ui_at.post("/account/side", data={"side": "owner"})
    assert "2026-0001" in (await ui_at.get("/inbox")).text


async def test_an_org_finds_its_own_slot_for_today_but_not_another_orgs(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        screen = await make_slot(conn, h, "House screen")
        await site_on(conn, screen)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})

    async def found(first: date) -> str:
        r = await ui_at.get("/book", params={"by": "day", "from": str(first)})
        assert r.status_code == 200
        return r.text

    today = await found(date(2026, 12, 1))
    assert _cell(today, "2026-12-01")["slot_id"] == str(screen.id)  # only its own, today
    assert not _cell(await found(date(2026, 11, 30)), "2026-11-30")  # never a past day
    assert ">¥0</button>" in today and "own slot" not in today  # the price alone


async def test_the_day_table_starts_today_only_with_an_own_slot(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        screen = await make_slot(conn, h, "House screen")
        await site_on(conn, screen)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})

    async def first(slot: UUID) -> str:
        page = (await ui_at.get("/book", params={"slot": str(slot), "by": "day"})).text
        return page.split('name="from" value="', 1)[1][:10]

    assert await first(screen.id) == "2026-12-01"
    assert await first(m.slot.id) == "2026-12-02"  # another org's: from tomorrow
    clock[0] = datetime(2026, 12, 1, 23, tzinfo=UTC)  # 8:00 on the 2nd in Tokyo
    assert await first(screen.id) == "2026-12-02"
    assert await first(m.slot.id) == "2026-12-03"


async def test_an_own_draft_just_says_send(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from promoreel.ads import create_ad  # noqa: PLC0415
    from promoreel.ios import add_line  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        screen = await make_slot(conn, h, "House screen")
        await site_on(conn, screen)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, h.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await add_line(conn, h.id, screen.id, row[0], "day", MON, 1, None, False, FIXED)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})
    page = (await ui_at.get(f"/ios/{line.io_id}")).text
    assert re.search(r"<button>Send</button>", page)
    box = page.split("<button>Send", 1)[0].rsplit("</label>", 1)[1]  # after the last field
    assert "¥" not in box and "wallet" not in box
    page = (await ui_at.get("/ios")).text  # nor does the list total what costs nothing
    assert "House screen 12/7</a>" in page and "¥" not in page


async def test_an_org_withdraws_its_own_accepted_booking_before_it_starts(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """Nobody else agreed to it, nothing was paid; the booking gone, the integration turns on."""
    from promoreel.ads import create_ad  # noqa: PLC0415
    from promoreel.integrations import turn_on_integration  # noqa: PLC0415
    from promoreel.ios import accept, add_line, send  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        screen = await make_slot(conn, h, "House screen")
        await site_on(conn, screen)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, h.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await add_line(conn, h.id, screen.id, row[0], "day", MON, 1, None, False, FIXED)
        io = await send(
            conn, h.id, line.io_id, "Test", "", "", {"price": "¥1"}, FIXED, stripe=None
        )
        io = await accept(conn, h.id, io.id, {}, FIXED, stripe=None)
    assert io.starts_at
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})
    path = f"/ios/{io.id}"
    assert f'action="{path}/withdraw"' in (await ui_at.get(path)).text
    assert (await ui_at.post(path + "/withdraw")).status_code == 303
    page = (await ui_at.get(path)).text
    assert "Withdrawn" in page and "¥0" not in page and "refund" not in page.lower()
    async with pool.connection() as conn:
        cur = await conn.execute("select status from bookings")
        assert await cur.fetchall() == [("cancelled",)]
        await turn_on_integration(conn, h, "https://mart.example/scan")


async def test_an_org_ends_its_own_booking_on_air_and_keeps_what_played(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from promoreel.settlement import pay_passed_days  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415

    io = await _own_screen(pool, 5, FIXED)
    async with pool.connection() as conn:
        await pay_passed_days(conn, local(MON + timedelta(2), 7), stripe=PAY)
        h = await accounts.house(conn)
        [ad] = await (await conn.execute(
            "select v.ad_id from io_lines l join ad_versions v on v.id = l.version_id"
        )).fetchone() or [None]  # fmt: skip
    assert h
    clock[0] = local(MON + timedelta(2), 12)  # Wed, its third day
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})
    path = f"/ios/{io}"
    ads = (await ui_at.get("/ads")).text  # booked: Delete is off, and says by what and until when
    assert f'action="/ads/{ad}/delete' not in ads
    assert re.search(rf'Booked: <a href="{path}[^>]*>2026-\d+ \(until 12/11\)</a>', ads)
    assert (await ui_at.post(f"/ads/{ad}/delete")).status_code == 409
    page = (await ui_at.get(path)).text
    assert f'action="{path}/withdraw"' in page and "End this booking" in page
    assert (await ui_at.post(path + "/withdraw")).status_code == 303
    page = (await ui_at.get(path)).text
    assert "Ended early, from 12/9." in page and "by the operator" not in page
    assert 'id="results"' in page and f'action="{path}/withdraw"' not in page
    assert (await ui_at.post(path + "/withdraw")).status_code == 400  # once
    async with pool.connection() as conn:
        cur = await conn.execute("select status, last_day from bookings")
        assert await cur.fetchall() == [("active", MON + timedelta(1))]
    assert f'action="/ads/{ad}/delete' in (await ui_at.get("/ads")).text
    assert (await ui_at.post(f"/ads/{ad}/delete")).status_code == 303


async def test_ending_an_own_booking_leaves_a_finished_line_alone(
    pool: AsyncConnectionPool,
) -> None:
    from promoreel.ios import withdraw  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415

    io = await _own_screen(pool, 1, FIXED)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        # a second line, still running: the first ended on Monday
        await conn.execute(
            "with b as (insert into bookings select (jsonb_populate_record(b, jsonb_build_object("
            "'id', gen_random_uuid(), 'last_day', %s::date))).* from bookings b returning id)"
            " insert into io_lines select (jsonb_populate_record(l, jsonb_build_object("
            "'id', gen_random_uuid(), 'last_day', %s::date, 'booking_id', b.id))).*"
            " from io_lines l, b",
            (MON + timedelta(4), MON + timedelta(4)),
        )
        done = await withdraw(conn, h.id, UUID(io), local(MON + timedelta(2), 12), stripe=None)
        assert done.status == "accepted"
        cur = await conn.execute(
            "select b.last_day, l.cancelled_from from io_lines l join bookings b"
            " on b.id = l.booking_id order by b.last_day, l.cancelled_from nulls first"
        )
        assert await cur.fetchall() == [
            (MON, None), (MON + timedelta(1), MON + timedelta(2))
        ]  # fmt: skip


async def test_the_draft_says_what_send_holds(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    page = (await ui_at.get(path)).text
    assert "Send and hold ¥1,000" in page and "on your card VISA ••••4242 until Mart" in page
    assert 'href="/venues">Book another slot' in page
    async with pool.connection() as conn:
        await conn.execute("delete from advertiser_cards")
    short = (await ui_at.get(path)).text
    assert "Add a card on Wallet first." in short and 'href="/wallet"' in short
    assert re.search(r"<button[^>]*disabled[^>]*>Send and hold", short)


# --- the deal page: one page for an IO once it is sent -------------------------------------------


async def _io_of_line(pool: AsyncConnectionPool, line: UUID) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute("select io_id from io_lines where id = %s", (line,))
        row = await cur.fetchone()
    assert row
    return str(row[0])


async def test_a_run_io_leads_with_its_verdict(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """MON aired at 2 % and went to review: the verdict says so before what was bought."""
    _, line = await _in_review(pool, pct=2)
    io = await _io_of_line(pool, line)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{io}")).text
    verdict = "12/7（月）に放映しました。配信率が2%のため、運営者が確認しています。"
    assert verdict in page and "返金予定 ¥98" in page, page
    assert page.index(verdict) < page.index("返金予定 ¥98") < page.index("購入内容")
    assert "承認済み" in page and "放映済み" in page and "精算：確認中" in page
    money = page[page.index(">金額<") :]
    assert "確保額" in money and "¥100" in money and "返金予定" in money
    assert "支払済み" not in money and "支払額" not in money and "返金額" not in money
    assert "（確認後に確定）" in money and "精算待ち" not in money
    assert "/ios/" + io + "/report/lines.csv" in page and "<details" in page[page.index("<main") :]
    assert "審査待ち" not in page


async def test_the_advertiser_io_page_shows_held_spent_and_refunds(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    _, line = await _in_review(pool, pct=2)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{await _io_of_line(pool, line)}")).text
    assert "確保額" in page and "返金予定" in page and "支払額" not in page


async def test_a_withdrawn_io_says_what_came_back(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥250"})
    pending = (await ui_at.get(path)).text
    assert "Waiting for Mart to answer." in pending and "On hold" in pending
    assert "¥1,000" in pending and "Withdraw" in pending
    await ui_at.post(path + "/withdraw")
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(path)).text
    assert "12/1（火）に取り下げました。カードの¥1,000の確保を解除しました。" in page
    assert "確保の解除" in page and "取り下げる</button>" not in page
    money = page[page.index(">金額<") : page.index("</section>", page.index(">金額<"))]
    assert "<dt>確保の解除</dt><dd>¥1,000</dd>" in money and "支払額" not in money


async def test_a_withdrawn_accepted_io_says_what_was_refunded(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """Accepted, the card was charged: withdrawing refunds the days not yet decided, not a hold."""
    from promoreel.ios import accept  # noqa: PLC0415
    from test_ios import _sent  # pyright: ignore[reportPrivateUsage]  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])  # 2 days of ¥1,000
        # a changed value lets the advertiser withdraw it before it starts
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, FIXED, stripe=PAY)
        await conn.execute(  # one day already decided and paid: not refunded
            "update io_days set status = 'paid', decided_at = now() where day = %s", (MON,)
        )
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.post(f"/ios/{io.id}/withdraw")).status_code == 303
    page = (await ui_at.get(f"/ios/{io.id}")).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and "Refunded ¥1,000." in verdict[1] and "hold" not in verdict[1]


async def test_the_advertiser_never_sees_the_fee(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    m, line = await _in_review(pool, pct=2)
    reviewed = await _io_of_line(pool, line)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    sent = await _draft(ui_at, m, kiosk=True)  # Home is Evening on Mondays only now
    await ui_at.post(sent + "/send", data={"name": "Winter", "var:price": "¥250"})
    declined = await _draft(ui_at, m, kiosk=True)
    await ui_at.post(declined + "/send", data={"name": "Spring", "var:price": "¥250"})
    async with pool.connection() as conn:
        await decline(conn, m.kiosk.id, UUID(declined.rsplit("/", 1)[1]), "No room", FIXED, stripe=PAY)
    paths = [f"/ios/{reviewed}", sent, declined]
    for now in (FIXED, SIX + timedelta(hours=1)):  # before MON (scheduled), after it (review)
        clock[0] = now
        for lang in ("en", "ja"):
            ui_at.cookies.set("lang", lang)
            for p in paths:
                page = (await ui_at.get(p)).text
                assert "手数料" not in page and not re.search(r"\bfee\b", page, re.I), (p, lang)
    await ui_at.post(sent + "/withdraw")
    assert "手数料" not in (await ui_at.get(sent)).text


async def test_an_own_io_shows_no_money(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from promoreel.ads import create_ad  # noqa: PLC0415
    from promoreel.ios import accept, add_line, send  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        screen = await make_slot(conn, h, "House screen")
        await site_on(conn, screen)
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, h.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await add_line(conn, h.id, screen.id, row[0], "day", MON, 1, None, False, FIXED)
        await send(conn, h.id, line.io_id, "Own", "", "", {"price": "¥250"}, FIXED, stripe=PAY)
        await accept(conn, h.id, line.io_id, {"price": "¥250"}, FIXED, stripe=PAY)
        tue = MON + timedelta(days=1)
        late = await add_line(conn, h.id, screen.id, row[0], "day", tue, 1, None, False, FIXED)
        await send(
            conn, h.id, late.io_id, "Late", "", "", {"price": "¥250"}, local(tue, 20), stripe=PAY
        )
        await accept(conn, h.id, late.io_id, {"price": "¥250"}, local(tue, 21), stripe=PAY)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{line.io_id}")).text
    assert "12/7（月）から放映します。" in page and "承認済み" in page and "放映" in page
    assert ">金額<" not in page and "支払額" not in page and "精算" not in page
    assert "確保中" not in page and "料金" not in page
    clock[0] = local(tue + timedelta(days=1), 9)  # a page line accepted at 21:00 on its day
    page = (await ui_at.get(f"/ios/{late.io_id}")).text
    assert "12/8（火）に放映しました。表示 0回。スキャン0件。" in page and "放映済み" in page
    assert "計測は承認時刻（21:00）以降の3時間" in page and "精算" not in page


async def test_a_two_line_io_names_its_lines(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """Two lines Mon-Wed, the second cancelled from Tue: on Tue one of two is on air."""
    from promoreel.settlement import cancel_from  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415
    from test_settlement import _screen  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]

    _, [_, cut], _, _ = await _screen(pool, days=3, lines=2)
    async with pool.connection() as conn:
        op = await accounts.get_user_by_email(conn, "op@example.com")
        assert op
        tue = MON + timedelta(days=1)
        await cancel_from(
            conn, cut, first=tue, pct=100, reason="Oops", by=op, at=local(MON, 12), stripe=PAY
        )
    clock[0] = local(tue, 12)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{await _io_of_line(pool, cut)}")).text
    assert "2件の明細のうち1件が放映中です。" in page and "放映：放映中" in page
    assert "ウォレットに戻しました" not in page
    assert page.count("運営者が 12/8 から取り消しました（理由: Oops）") == 1
    assert "返金済み" in page and "確保額" in page
    ui_at.cookies.set("lang", "en")
    page = (await ui_at.get(f"/ios/{await _io_of_line(pool, cut)}")).text
    assert "1 of 2 lines is on air." in page


async def test_a_refused_withdraw_shows_on_the_deal_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    _, line = await _in_review(pool)
    io = await _io_of_line(pool, line)
    clock[0] = SIX + timedelta(hours=1)  # its day has passed: no withdrawing now
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    r = await ui_at.post(f"/ios/{io}/withdraw")
    assert r.status_code == 400
    assert "This IO can&#39;t be withdrawn now." in r.text and "Settlement: under review" in r.text


async def test_a_settled_io_says_its_refund_once(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from promoreel.settlement import decide_review  # noqa: PLC0415

    _, line = await _in_review(pool)
    async with pool.connection() as conn:
        op = await accounts.get_user_by_email(conn, "op@example.com")
        assert op
        await decide_review(conn, line, MON, refund_pct=28, by=op, at=SIX, stripe=PAY)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{await _io_of_line(pool, line)}")).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and verdict[1] == "精算しました。返金 ¥28。配信率 72%。スキャン0件。"
    assert "精算済み" in page and "返金済み" in page


async def test_an_expired_io_says_its_hold_came_back(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from promoreel.ios import expire_overdue  # noqa: PLC0415

    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥250"})
    async with pool.connection() as conn:
        assert await expire_overdue(conn, MON + timedelta(days=30), stripe=PAY) == 1
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(path)).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and verdict[1] == (
        "期限までに回答がなかったため取り消されました。カードの¥1,000の確保を解除しました。"
    )
    assert "期限切れ" in page


async def test_a_failed_send_on_a_sent_io_goes_back_to_its_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """send() itself returns early on a sent IO; a refusal there means another request sent it
    meanwhile, so the page to land on is the sent IO's, not the draft form."""
    from promoreel import ios  # noqa: PLC0415

    _, line = await _in_review(pool)
    io = await _io_of_line(pool, line)
    await login(pool, ui_at, await _user(pool, "b@example.com"))

    async def refused(*_: object, **__: object) -> None:
        raise ios.IoError("Give the IO a name.")

    monkeypatch.setattr(ios, "send", refused)
    r = await ui_at.post(f"/ios/{io}/send", data={"name": "Again"})
    assert (r.status_code, r.headers["location"]) == (303, f"/ios/{io}")


async def test_a_review_day_without_a_measure_shows_no_amount(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    _, line = await _in_review(pool)
    async with pool.connection() as conn:
        await conn.execute("delete from delivery_days where line_id = %s", (line,))
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{await _io_of_line(pool, line)}")).text
    money = page[page.index(">金額<") : page.index("</section>", page.index(">金額<"))]
    assert "<dt>返金予定</dt><dd>確認中</dd>" in money and "¥0" not in money
    assert "返金予定 ¥" not in page


async def _own_screen(pool: AsyncConnectionPool, days: int, accept_at: datetime) -> str:
    """The house books Evening (17-18) on its own Tokyo screen from MON for `days` days, one
    screen, accepted at `accept_at`; each day from acceptance on airs in full, uploaded at the
    next 00:00. Returns the IO's id."""
    from promoreel.ads import create_ad  # noqa: PLC0415
    from promoreel.ios import accept, add_line, io_lines, send  # noqa: PLC0415
    from promoreel.plays import record_upload  # noqa: PLC0415
    from helpers import paired  # noqa: PLC0415
    from helpers import as_screen, paint  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415
    from test_plays import IP  # noqa: PLC0415
    from test_settlement import _delivered  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]

    m = await market(pool)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        slot = await make_slot(conn, h, "House screen")
        await as_screen(conn, slot.id)
        screen, _ = await paired(conn, slot.id, "Till")
        evening = await paint(
            conn, slot.id, {(wd, hr): "Evening" for wd in range(7) for hr in (17, 18)}
        )
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, h.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await add_line(
            conn, h.id, slot.id, row[0], "day", MON, days, None, False, FIXED,
            daypart_id=evening["Evening"],
        )  # fmt: skip
        await send(conn, h.id, line.io_id, "Own", "", "", {"price": "¥250"}, FIXED, stripe=PAY)
        await conn.execute(  # answered later than any deadline allows
            "update ios set expires_at = %s where id = %s", (accept_at + timedelta(1), line.io_id)
        )
        await accept(conn, h.id, line.io_id, {"price": "¥250"}, accept_at, stripe=PAY)
        [ln] = await io_lines(conn, line.io_id)
        assert ln.booking_id and ln.screens == 1
        for i in range(days):
            day = MON + timedelta(days=i)
            if local(day, 17) >= accept_at:
                await record_upload(
                    conn,
                    screen,
                    IP,
                    local(day + timedelta(1), 0),
                    _delivered(ln.booking_id, 100, day),
                )
    return str(line.io_id)


async def test_an_own_screen_io_is_measured_on_both_sides(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """Own IOs have no io_days, yet the sweep measures their days and both pages show them."""
    from promoreel.settlement import pay_passed_days  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415

    io = await _own_screen(pool, 1, FIXED)
    async with pool.connection() as conn:
        for _ in range(2):  # a second sweep measures nothing new
            assert await pay_passed_days(conn, local(MON + timedelta(1), 7), stripe=PAY) == 0
        cur = await conn.execute(
            "select (select count(*) from delivery_days), (select count(*) from io_days)"
        )
        assert await cur.fetchone() == (1, 0)  # measured once, no settlement money
    clock[0] = local(MON + timedelta(1), 9)
    await login(pool, ui_at, await house_hand(pool))
    ui_at.cookies.set("lang", "ja")
    for side, path in (("advertiser", f"/ios/{io}"), ("owner", f"/inbox/{io}")):
        await ui_at.post("/account/side", data={"side": side})
        page = (await ui_at.get(path)).text
        verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
        assert verdict and "配信率 100%。" in verdict[1], (side, verdict)
        assert "日ごとの配信" in page and "12/7（月）" in page[page.index("日ごとの配信") :]
        assert "まだ計測なし" not in page and ">金額<" not in page


async def test_an_own_io_accepted_late_says_which_days_were_not_measured(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """Five days from MON, accepted on the third at noon: the first two measure nothing."""
    from promoreel.settlement import pay_passed_days  # noqa: PLC0415
    from test_delivery import local  # noqa: PLC0415

    io = await _own_screen(pool, 5, local(MON + timedelta(2), 12))
    async with pool.connection() as conn:
        await pay_passed_days(conn, local(MON + timedelta(5), 7), stripe=PAY)
        cur = await conn.execute("select day, bought_s from delivery_days order by day")
        assert [b for _, b in await cur.fetchall()] == [0, 0, 7200, 7200, 7200]
    clock[0] = local(MON + timedelta(5), 9)
    await login(pool, ui_at, await house_hand(pool))
    ui_at.cookies.set("lang", "ja")
    for side, path in (("advertiser", f"/ios/{io}"), ("owner", f"/inbox/{io}")):
        await ui_at.post("/account/side", data={"side": side})
        page = (await ui_at.get(path)).text
        verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
        assert verdict and "配信 3/3日。" in verdict[1], (side, verdict)
        by_day = page[page.index("日ごとの配信") :]
        assert by_day.count("承認前のため計測なし") == 2, side


async def test_the_advertisers_list_waits_for_an_answer(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥250"})
    page = (await ui_at.get("/ios")).text
    assert '<td data-label="Status">Waiting for an answer<small>Expires ' in page
    assert "Waiting for your answer" not in page


CHOOSE = "Choose your usual ad. The owner checks it, and it runs on any day you set nothing else."


async def _month_draft(pool: AsyncConnectionPool, m: Market) -> ios.Line:
    async with pool.connection() as conn:
        return await month_line(conn, m)


def _picks(page: str) -> list[str]:
    """The ad versions the draft offers for every line still without one."""
    return re.findall(
        r'action="/ios/[^/"]+/ad">\s*<button[^>]* name="version_id" value="([^"]+)"', page
    )


async def test_a_month_asks_for_its_usual_ad_then_sends(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    line = await _month_draft(pool, m)
    async with pool.connection() as conn:
        march = await ios.add_line(
            conn, m.advertiser.id, m.slot.id, None, "month", MAR, 1, None, False, at=FIXED
        )
    path = f"/ios/{line.io_id}"
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get(path)).text
    assert page.count(CHOOSE) == 1 and _picks(page) == [str(m.version)]  # once for both
    assert "/send" not in page and 'name="var:price"' not in page and 'href="/venues"' in page
    r = await ui_at.post(f"{path}/ad", data={"version_id": str(m.version)})
    assert (r.status_code, r.headers["location"]) == (303, path)
    async with pool.connection() as conn:
        assert await ios.remove_line(conn, m.advertiser.id, march.id)
    page = (await ui_at.get(path)).text
    assert CHOOSE not in page and "https://v.example/a.mp4" in page and "Untitled" in page
    assert 'name="var:price"' in page and 'name="name" value="Home 2/1–2/28"' in page
    sent = await ui_at.post(path + "/send", data={"name": "Home 2/1–2/28", "var:price": "¥250"})
    assert sent.status_code == 303
    assert "Waiting for an answer" in (await ui_at.get(path)).text
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ad = await ui_at.get(f"/inbox/{line.io_id}/lines/{line.id}/ad.json")
    assert ad.status_code == 200 and "https://v.example/a.mp4" in ad.text
    done = await ui_at.post(
        f"/inbox/{line.io_id}/accept", data={"schedule": "on", "var:price": "¥250"}
    )
    assert done.status_code == 303
    async with pool.connection() as conn:
        (sold,) = await ios.io_lines(conn, line.io_id)
        plan = await schedule.load(conn, sold, FIXED)
    assert plan and plan.allowed and plan.usual.version_id == m.version


async def test_the_ad_can_be_changed_before_sending(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    line = await _month_draft(pool, m)
    async with pool.connection() as conn:
        bread = await give_ad(conn, m.advertiser)
        await ios.set_ad(conn, m.advertiser.id, line.id, m.version)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    to = f"/ios/{line.io_id}"
    page = (await ui_at.get(to)).text
    assert "Change the ad" in page and f'<option value="{bread}"' in page
    await ui_at.post(f"{to}/lines/{line.id}/ad", data={"version_id": str(bread)})
    page = (await ui_at.get(to)).text
    assert "https://v.example/Bread.mp4" in page and 'name="var:price"' not in page
    for bad in ("x", str(uuid4()), ""):
        r = await ui_at.post(f"{to}/lines/{line.id}/ad", data={"version_id": bad})
        assert r.status_code == 400 and "Choose one of your ads." in r.text


async def test_with_no_ads_the_draft_leads_to_making_one(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
        org = await bakery(conn)
        line = await ios.add_line(
            conn, org.id, m.slot.id, None, "month", FEB, 1, None, False, at=FIXED
        )
    await login(pool, ui_at, await _user(pool, "b2@example.com"))
    page = (await ui_at.get(f"/ios/{line.io_id}")).text
    assert "Make an ad first, then come back: this month waits in your IOs." in page
    assert 'href="/ads"' in page.split("<main", 1)[1] and "/send" not in page


async def test_a_mixed_draft_asks_only_for_the_missing_ad(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    line = await _month_draft(pool, m)
    page = (await ui_at.get(path)).text
    assert path == f"/ios/{line.io_id}" and _picks(page) == [str(m.version)]
    assert "/send" not in page
    r = await ui_at.post(path + "/send", data={"name": "W", "var:price": "¥1"})
    assert r.status_code == 400 and "Choose an ad before sending." in r.text


def _rows(page: str) -> list[str]:
    """Each row of the IO list, as text; the heading over it first."""
    out: list[str] = []
    heading = ""
    for h, row in re.findall(r"<h2[^>]*>(.*?)</h2>|<tr>(\s*<td.*?)</tr>", page, re.S):
        heading = h or heading
        if row:
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)).strip()
            out.append(f"{heading}: {text}")
    return out


async def test_the_list_says_why_an_io_was_declined(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_ios import _sent  # pyright: ignore  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        await ios.decline(conn, m.owner.id, io.id, "No sweets here", at=FIXED, stripe=PAY)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert "Declined<small>No sweets here</small>" in (await ui_at.get("/ios")).text


async def test_the_list_says_which_is_which(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    declined, waiting = await _draft(ui_at, m), ""
    await ui_at.post(declined + "/send", data={"name": "Winter", "var:price": "¥250"})
    async with pool.connection() as conn:
        await decline(conn, m.owner.id, UUID(declined[5:]), "No", at=FIXED, stripe=PAY)
        for first in (FEB, date(2027, 3, 1)):
            line = await month_line(conn, m, first)
            waiting = f"/ios/{line.io_id}"
            await ios.set_ad(conn, m.advertiser.id, line.id, m.version)
    data = {"name": "Home 2/1–2/28", "var:price": "¥250"}
    assert (await ui_at.post(waiting + "/send", data=data)).status_code == 303
    draft = f"/ios/{(await _month_draft(pool, m)).io_id}"
    page = (await ui_at.get("/ios")).text
    unsent, sent, old = _rows(page)
    assert unsent.startswith("Not sent yet:") and "Home 2/1–2/28" in unsent and "Mart" in unsent
    assert "Review and send" in unsent and f'class="button" href="{draft}"' in page
    assert sent.startswith("Sent IOs:") and "Home 2/1–2/28 +1 No. 2026-0002 · Mart W" in sent
    assert "Waiting for an answer Expires" in sent and "¥10,000" in sent
    assert old.startswith("Sent IOs:") and "Home 12/7 No. 2026-0001 · Mart · Winter" in old
    assert "Declined" in old and page.count("Review and send</a>") == 1
    async with pool.connection() as conn:
        await conn.execute("delete from io_lines where io_id = %s", (UUID(draft[5:]),))
    page = (await ui_at.get("/ios")).text
    assert _rows(page)[0].startswith("Not sent yet: No video yet Draft Mart")
    assert "Review and send</a>" not in page


def _cell(page: str, first: date | str) -> dict[str, str]:
    """What the table's button for the period starting `first` posts; {} when there is none."""
    for body in re.findall(r'<form method="post" action="/book/lines">(.*?)</form>', page, re.S):
        if f'name="first" value="{first}"' in body:
            return dict(re.findall(r'name="([\w]+)" value="([^"]*)"', body))
    return {}


async def test_the_table_switches_grain(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    async def table(by: str) -> str:
        q = {"slot": str(m.slot.id), "by": by, "from": str(MON)}
        return (await ui_at.get("/book", params=q)).text

    day = await table("day")
    assert all(_cell(day, MON + timedelta(days=i)) for i in range(7)) and "¥1,000" in day
    assert not _cell(day, MON + timedelta(days=7))
    week = await table("week")
    assert _cell(week, MON) and "¥6,000" in week
    month = (await ui_at.get("/book", params={"slot": str(m.slot.id), "by": "month"})).text
    assert "Nothing is on sale here." in month  # no month price
    assert 'aria-current="page"' in month


async def test_a_tap_adds_and_stays(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    q = {"slot": str(m.slot.id), "by": "day", "from": str(MON)}
    page = (await ui_at.get("/book", params=q)).text
    r = await ui_at.post("/book/lines", data=_cell(page, MON))
    assert r.status_code == 303 and r.headers["location"].startswith("/book?")
    back = await ui_at.get(r.headers["location"])
    assert not _cell(back.text, MON) and _cell(back.text, MON + timedelta(days=1))
    assert "In your application" in back.text and "1 line" in back.text
    assert re.search(r'href="/ios/[0-9a-f-]+"', back.text)
    again = await ui_at.post("/book/lines", data=_cell(page, MON))  # pressed twice
    assert again.status_code == 303
    async with pool.connection() as conn:
        (io,) = await ios.org_ios(conn, m.advertiser.id)
        assert len(await ios.io_lines(conn, io.id)) == 1


async def test_the_table_marks_every_grain_a_line_covers(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    q = {"slot": str(m.slot.id), "by": "week", "from": str(MON)}
    week = (await ui_at.get("/book", params=q)).text
    await ui_at.post("/book/lines", data=_cell(week, MON))
    days = (await ui_at.get("/book", params={**q, "by": "day"})).text
    assert days.count("In your application") == 7 and not _cell(days, MON)
    async with pool.connection() as conn:
        dp = await dayparts.only(conn, m.slot.id)
    forged = {"slot_id": str(m.slot.id), "daypart_id": str(dp.id), "kind": "day",
              "first": str(MON + timedelta(days=2))}  # fmt: skip
    r = await ui_at.post("/book/lines", data=forged)
    assert r.status_code == 400, r.text[-600:]
    assert "That time is already in your application." in r.text


async def test_a_full_cell_tapped_says_so(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/book", params={"slot": str(m.slot.id), "from": "2027-01-01"})).text
    jan = _cell(page, "2027-01-01")
    async with pool.connection() as conn:
        sha = await _sha(conn, m)
        await bookings.book(conn, m.slot.id, sha, date(2027, 1, 1), date(2027, 1, 31))
    r = await ui_at.post("/book/lines", data=jan)
    assert r.status_code == 400 and "That month was just taken. Pick another." in r.text
    assert _cell(r.text, "2027-02-01")  # the table, still there


async def test_a_bad_window_falls_back(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    r = await ui_at.get("/book", params={"slot": str(m.slot.id), "by": "year", "from": "nope"})
    assert r.status_code == 200  # no month price: the first length that sells, from tomorrow
    assert _cell(r.text, "2026-12-07") and 'aria-current="page">Week<' in r.text


async def test_the_application_shows_where_a_coupon_does_not_apply(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        side = await make_slot(conn, m.owner, "Side")
        await conn.execute("update slots set integration_id = null where id = %s", (side.id,))
        for slot in (m.slot, side):
            line = await ios.add_line(
                conn, m.advertiser.id, slot.id, m.version, "day", MON, 1, None, False, at=FIXED
            )
    path = f"/ios/{line.io_id}"
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get(path)).text
    assert 'aria-labelledby="extras"' in page and "No coupon here" not in page  # always in sight
    r = await ui_at.post(f"{path}/extras", data={"title": "Off", "code": "save-10", "days": "14"})
    assert (r.status_code, r.headers["location"]) == (303, path)
    page = (await ui_at.get(path)).text
    home, other = (re.search(rf"<tr>(?:(?!</tr>).)*{n} · (?:(?!</tr>).)*</tr>", page, re.S)
                   for n in ("Home", "Side"))  # fmt: skip
    assert home and other and "No coupon here" in other[0] and "No coupon here" not in home[0]
    assert 'value="SAVE-10"' in page
    assert "12/7" in page and "2026-12-07" not in page  # dates as every other page writes them


async def test_a_bad_coupon_code_keeps_the_form(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    bad = {"title": "Off", "code": "bad code!", "days": "14"}
    r = await ui_at.post(f"{path}/extras", data=bad)
    assert r.status_code == 400 and "capital letters, digits and hyphens" in r.text
    assert 'value="bad code!"' in r.text


async def test_a_far_date_falls_back(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    for by, day in (("month", "9999-12-02"), ("week", "9999-12-30"), ("day", "9999-12-30")):
        r = await ui_at.get("/book", params={"slot": str(m.slot.id), "by": by, "from": day})
        assert r.status_code == 200, (by, day)


async def test_a_refused_coupon_keeps_the_name_and_what_was_ticked(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m, kiosk=True)  # Kiosk: no integration, so no coupon
    r = await ui_at.post(f"{path}/extras", data={"title": "Off", "survey": "on"})
    assert r.status_code == 400
    assert 'name="name" value="Door 12/7"' in r.text  # the send form's name, untouched
    assert 'name="survey" checked' in r.text


async def test_an_application_can_be_deleted(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    assert f'action="{path}/delete"' in (await ui_at.get(path)).text
    r = await ui_at.post(f"{path}/delete")
    assert (r.status_code, r.headers["location"]) == (303, "/venues")
    assert (await ui_at.get(path)).status_code == 404


async def test_removing_the_last_line_removes_the_application(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    remove = re.search(r'action="(/ios/[^"]+/lines/[^"]+/remove)"', (await ui_at.get(path)).text)
    assert remove
    r = await ui_at.post(remove[1])
    assert (r.status_code, r.headers["location"]) == (303, "/venues")
    assert (await ui_at.get(path)).status_code == 404
