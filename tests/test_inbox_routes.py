import html
import json
import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, ios
from promoreel.market import set_settings
from test_account_routes import login
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from helpers import as_screen, house_hand, pair_screen
from test_ios import AT, MON, Market, market
from test_org_routes import member
from fake_stripe import PAY


async def test_declining_a_held_io_without_stripe_says_so(
    pool: AsyncConnectionPool, ui_bare: httpx.AsyncClient
) -> None:
    from test_ios import _sent  # pyright: ignore  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
    await login(pool, ui_bare, await _user(pool, "r@example.com"))
    r = await ui_bare.post(f"/inbox/{io.id}/decline", data={"reason": "No room"})
    assert r.status_code == 400
    assert "Card payments aren't set up here." in html.unescape(r.text)
    async with pool.connection() as conn:
        got = await ios.get_io(conn, m.owner.id, io.id)
    assert got and got.status == "pending"


async def _sent(pool: AsyncConnectionPool, m: Market, send: bool = True) -> str:
    async with pool.connection() as conn:
        line = await ios.add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, at=AT
        )
        if send:
            await ios.send(
                conn,
                m.advertiser.id,
                line.io_id,
                "Winter",
                "",
                "",
                {"price": "¥198"},
                at=AT,
                stripe=PAY,
            )
    return str(line.io_id)


async def test_an_owner_accepts_with_a_changed_value(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert "2026-0001" in (await ui_at.get("/inbox")).text
    page = await ui_at.get(f"/inbox/{io}")
    assert 'name="var:price"' in page.text and "¥198" in page.text
    assert "<cuelay-video" in page.text and "/static/design/player.js" in page.text
    r = await ui_at.post(f"/inbox/{io}/accept", data={"var:price": "¥180"})
    assert (r.status_code, r.headers["location"]) == (303, f"/inbox/{io}")
    # /slot serves today in the slot's timezone by the app's clock (Tue 1 Dec), so ask for MON
    async with pool.connection() as conn:
        ads = await bookings.ads_today(conn, m.slot.id, MON)
    assert json.loads(ads[0]["adParameters"])["vars"]["price"] == "¥180"
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    advertiser = await ui_at.get(f"/ios/{io}")
    assert "changed by the owner" in advertiser.text and "Withdraw" in advertiser.text


async def test_the_line_preview_is_the_ad_with_the_ios_values(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    async with pool.connection() as conn:  # a stored video, as an uploaded ad has
        await conn.execute("update creatives set video_url = '/media/assets/a.mp4'")
        line = (await ios.io_lines(conn, UUID(io)))[0]
    r = await ui_at.get(f"/inbox/{io}/lines/{line.id}/ad.json")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert json.loads(body["adParameters"])["vars"]["price"] == "¥198"
    assert body["video"].startswith(str(ui_at.base_url).rstrip("/"))
    assert body["creative"]["layers"]


async def test_accept_blocked_by_a_blank_value(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post(f"/inbox/{io}/accept", data={"var:price": ""})
    assert r.status_code == 400 and "Fill in price to accept." in r.text
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from bookings")
        row = await cur.fetchone()
    assert row and row[0] == 0


async def test_decline_needs_a_reason(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert (await ui_at.post(f"/inbox/{io}/decline", data={"reason": " "})).status_code == 400
    r = await ui_at.post(f"/inbox/{io}/decline", data={"reason": "No room"})
    assert r.status_code == 303
    assert "Declined" in (await ui_at.get(f"/inbox/{io}")).text


async def test_inbox_hides_drafts_and_other_owners(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    sent = await _sent(pool, m)
    draft = await _sent(pool, m, send=False)
    async with pool.connection() as conn:
        line = (await ios.io_lines(conn, UUID(sent)))[0]
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert draft not in (await ui_at.get("/inbox")).text
    assert (await ui_at.get(f"/inbox/{draft}")).status_code == 404
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "k@example.com"))
    assert (await ui_at.get(f"/inbox/{sent}")).status_code == 404
    assert (await ui_at.get(f"/inbox/{sent}/lines/{line.id}/ad.json")).status_code == 404
    assert (await ui_at.post(f"/inbox/{sent}/accept", data={})).status_code == 404
    ui_at.cookies.clear()
    admin = await _user(pool, "r@example.com")
    hanako = await member(pool, admin)
    await login(pool, ui_at, hanako)
    assert (await ui_at.get("/inbox")).status_code == 403
    ui_at.cookies.clear()  # an own draft has the house as its owner, and is still a draft
    own = await _own_pending(pool, 1, send=False, m=m)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "owner"})
    assert own not in (await ui_at.get("/inbox")).text
    assert (await ui_at.get(f"/inbox/{own}")).status_code == 404


async def test_accepting_twice_lands_on_the_result(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    for _ in range(2):
        r = await ui_at.post(f"/inbox/{io}/accept", data={"var:price": "¥180"})
        assert (r.status_code, r.headers["location"]) == (303, f"/inbox/{io}")


JA = {"Accept-Language": "ja"}


async def test_pending_io_page_has_the_decision_panel(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    async with pool.connection() as conn:
        due = await ios.get_io(conn, m.owner.id, UUID(io))
    assert due and due.expires_at
    local = due.expires_at.astimezone(ZoneInfo("Asia/Tokyo"))
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    assert "あと" in page and f"{local.month}/{local.day}" in page
    assert "¥2,400" in page and "総額 ¥3,000 − 手数料 20%" in page
    assert "12/7（月）" in page and "12/9（水）" in page and "販売します" in page
    accept = page[page.index(f'action="/inbox/{io}/accept"') :]
    assert "承認する" in accept.split("</form>")[0]
    decline = page[page.index(f'action="/inbox/{io}/decline"') :].split("</form>")[0]
    assert "却下する" in decline and "required" in decline  # in sight, not folded
    assert "過ぎると自動で取り消され、広告主に返金されます" in page


async def test_io_page_warns_of_a_contested_day(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    first = await _sent(pool, m)
    async with pool.connection() as conn:
        line = await ios.add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, at=AT
        )
        await ios.send(
            conn, m.advertiser.id, line.io_id, "Rival", "", "", {"price": "¥1"}, at=AT, stripe=PAY
        )
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{first}")).text
    assert "2026-0002" in page and "Mon 12/7" in page
    assert "can no longer be accepted" in page


async def test_closed_io_shows_outcome_not_share(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    declined, withdrawn, expired, accepted = [await _sent(pool, m) for _ in range(4)]
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    await ui_at.post(f"/inbox/{declined}/decline", data={"reason": "No room"})
    async with pool.connection() as conn:
        await ios.withdraw(conn, m.advertiser.id, UUID(withdrawn), at=AT, stripe=PAY)
        await ios.expire_overdue(conn, AT + timedelta(days=30), stripe=PAY)
        await ios.get_io(conn, m.owner.id, UUID(expired))
    # the expiry swept everything still pending, so accept a fresh one
    accepted = await _sent(pool, m)
    r = await ui_at.post(f"/inbox/{accepted}/accept", data={"var:price": "¥180"})
    assert r.status_code == 303
    for io, word in ((declined, "Declined"), (withdrawn, "Withdrawn"), (expired, "Expired")):
        page = (await ui_at.get(f"/inbox/{io}")).text
        assert word in page and "¥2,400" not in page and "You receive" not in page
    assert "No room" in (await ui_at.get(f"/inbox/{declined}")).text
    page = (await ui_at.get(f"/inbox/{accepted}")).text
    assert "Accepted" in page and "¥2,400" in page
    # the slot's name links to its page (sales, and the report a tab away); no line of its own
    assert f'<a href="/slots/{m.slot.id}">' in page and f"/slots/{m.slot.id}/report" not in page


async def test_inbox_lists_pending_first_by_deadline(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    ids: list[UUID] = []
    async with pool.connection() as conn:
        for at in (AT + timedelta(hours=1), AT, AT + timedelta(hours=2)):
            line = await ios.add_line(
                conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, at=AT
            )
            await ios.send(
                conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"}, at=at, stripe=PAY
            )
            ids.append(line.io_id)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    await ui_at.post(f"/inbox/{ids[1]}/decline", data={"reason": "No"})
    page = (await ui_at.get("/inbox")).text
    rows = {n: page[page.index(n) :].split("</tr>")[0] for n in ("0001", "0002", "0003")}
    assert page.index("0001") < page.index("0003") < page.index("0002")
    assert "¥2,400" in rows["0001"] and "¥2,400" not in rows["0002"]
    assert 'data-label="Expires"></td>' in rows["0002"]
    assert 'data-label="Expires"></td>' not in rows["0001"]
    assert "Home" in rows["0001"] and "12/7 – 12/9" in rows["0001"]


async def test_a_one_screen_line_says_1_screen(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        await pair_screen(conn, m.slot.id)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}")).text
    assert "1 screen" in page and "At least 120 plays an hour" in page  # 1 advertiser, 30 s ads


async def test_inbox_deadline_is_in_the_slots_time_zone(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await set_settings(conn, 20, 24)
        line = await ios.add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, at=AT
        )
        # due Thu 3 Dec 20:00 UTC = Fri 4 Dec 05:00 in Tokyo
        sent = datetime(2026, 12, 2, 20, tzinfo=UTC)
        await ios.send(
            conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"}, at=sent, stripe=PAY
        )
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert "Fri 12/4 05:00" in (await ui_at.get(f"/inbox/{line.io_id}")).text
    assert "Fri 12/4 05:00" in (await ui_at.get("/inbox")).text


async def _due_in(pool: AsyncConnectionPool, m: Market, hours: int) -> str:
    async with pool.connection() as conn:
        await set_settings(conn, 20, hours)
    return await _sent(pool, m)


async def test_a_pending_io_reads_waiting_for_an_answer(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    for url in (f"/inbox/{io}", "/inbox"):
        page = (await ui_at.get(url, headers=JA)).text
        assert "承認待ち" in page and "審査待ち" not in page


async def test_days_left_agree_on_the_sales_tab_and_the_io_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _due_in(pool, m, 71)  # 2 days 23 hours
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    io_page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    sales = (await ui_at.get(f"/slots/{m.slot.id}", headers=JA)).text
    assert "あと2日" in io_page and "あと2日" in sales and "あと3日" not in sales


async def test_under_a_day_left_counts_hours(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _due_in(pool, m, 5)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    for url in (f"/inbox/{io}", f"/slots/{m.slot.id}"):
        assert "あと5時間" in (await ui_at.get(url, headers=JA)).text
        assert "5 hours left" in (await ui_at.get(url)).text


async def test_one_hour_left_is_singular_in_english(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _due_in(pool, m, 1)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    for url in (f"/inbox/{io}", f"/slots/{m.slot.id}"):
        assert "1 hour left" in (await ui_at.get(url)).text


async def test_the_owners_own_share_reads_you_receive(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    async with pool.connection() as conn:
        await ios.accept(conn, m.owner.id, UUID(io), {}, at=AT, stripe=PAY)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    for url in (f"/slots/{m.slot.id}", "/inbox", "/payable"):
        page = (await ui_at.get(url, headers=JA)).text
        assert "受取額" in page and "小売店の取り分" not in page
        assert "You receive" in (await ui_at.get(url)).text


async def _settled_io(pool: AsyncConnectionPool) -> str:
    """Three days long past with 12 members, each using a coupon for 500 (a ¥6,000 till)."""
    from test_reports import past_io, members  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await members(conn, m, io, 6, 6, 12)
    return str(io.id)


async def test_the_owner_never_sees_the_till(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _settled_io(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    for lang in ("en", "ja"):
        ui_at.cookies.set("lang", lang)
        page = (await ui_at.get(f"/inbox/{io}")).text
        assert "¥6,000" not in page and "Till amount" not in page and "レジ金額" not in page
        assert "/report/lines.csv" not in page


async def test_the_owner_sees_counts(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _settled_io(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    assert "販売内容" in page and "結果" in page
    assert (
        "<dt>スキャン</dt><dd>12件</dd>" in page and "<dt>クーポン利用</dt><dd>12件</dd>" in page
    )
    assert "支払額" not in page and "返金" not in page and f"/inbox/{io}/accept" not in page


async def test_review_shows_the_reduced_share(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """¥100 at a 20 % fee delivered 2 %: the prefilled refund is 98 %, so the owner expects
    its share of what stays, marked as confirmed after review."""
    from promoreel.money import amount as yen  # noqa: PLC0415
    from promoreel.settlement import shares  # noqa: PLC0415
    from test_io_routes import _io_of_line  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]
    from test_settlement import SIX, _in_review  # noqa: PLC0415  # pyright: ignore

    _, line = await _in_review(pool, pct=2)
    io = await _io_of_line(pool, line)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and verdict[1] == (
        "12/7（月）に放映しました。配信率が2%のため、運営者が確認しています。受取額は確認後に確定します。"
    )
    assert "精算：確認中" in page and "返金" not in page and "ウォレット" not in page
    money = page[page.index(">金額<") : page.index("</section>", page.index(">金額<"))]
    due = yen(shares(100, 20, 98)[1])
    assert f"<dt>確認中</dt><dd>{due} <small>（確認後に確定）</small></dd>" in money
    assert "¥0" not in money and "受取額" not in money and "放映待ち" not in money
    earnings = (await ui_at.get("/payable", headers=JA)).text  # 売上・入金 agrees
    stages = re.findall(r'<div class="stage">\s*<h2>(.+?)</h2>\s*<b>(.+?)</b>', earnings)
    assert ("確認中", due) in stages
    assert f'<td class="num" data-label="受取額">{due}</td>' in earnings


async def test_a_review_without_a_measure_shows_no_amount_to_the_owner(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from test_io_routes import _io_of_line  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]
    from test_settlement import SIX, _in_review  # noqa: PLC0415  # pyright: ignore

    _, line = await _in_review(pool)
    async with pool.connection() as conn:
        await conn.execute("delete from delivery_days where line_id = %s", (line,))
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{await _io_of_line(pool, line)}", headers=JA)).text
    money = page[page.index(">金額<") : page.index("</section>", page.index(">金額<"))]
    assert "<dt>確認中</dt><dd>確認後に確定</dd>" in money and "¥0" not in money
    earnings = (await ui_at.get("/payable", headers=JA)).text
    stages = re.findall(r'<div class="stage">\s*<h2>(.+?)</h2>\s*<b>(.+?)</b>', earnings)
    assert ("確認中", "確認中") in stages
    rows = earnings[earnings.index('<tr class="io">') : earnings.index("</table>")]
    assert "¥0" not in rows and rows.count('<td class="num" data-label="受取額">確認中</td>') == 2


async def test_a_settled_io_says_what_the_owner_received(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from promoreel import accounts  # noqa: PLC0415
    from promoreel.settlement import decide_review  # noqa: PLC0415
    from test_io_routes import _io_of_line  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]
    from test_settlement import SIX, _in_review  # noqa: PLC0415  # pyright: ignore

    _, line = await _in_review(pool)
    async with pool.connection() as conn:
        op = await accounts.get_user_by_email(conn, "op@example.com")
        assert op
        await decide_review(conn, line, MON, refund_pct=28, by=op, at=SIX, stripe=PAY)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{await _io_of_line(pool, line)}", headers=JA)).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    # ¥100 at a 20 % fee, 28 % back to the advertiser: 100 - 28 - 14 of the fee
    assert verdict and verdict[1] == (
        "精算しました。受取額 ¥58 は売上・入金に計上済みです。配信率 72%。スキャン0件。"
    )
    assert "精算済み" in page and "<dt>受取額</dt><dd>¥58</dd>" in page and "返金" not in page


async def _own_pending(
    pool: AsyncConnectionPool, days: int, send: bool = True, m: Market | None = None
) -> str:
    """The house books its own All day screen from MON for `days` days, sent at AT with six days
    to answer (an own IO keeps the deadline from send, so it can be answered late)."""
    from promoreel import accounts  # noqa: PLC0415
    from promoreel.ads import create_ad  # noqa: PLC0415
    from test_ios import make_slot  # noqa: PLC0415

    m = m or await market(pool)
    async with pool.connection() as conn:
        await set_settings(conn, 20, 144)
        h = await accounts.house(conn)
        assert h
        screen = await make_slot(conn, h, "House screen")
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, h.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        line = await ios.add_line(conn, h.id, screen.id, row[0], "day", MON, days, None, False, AT)
        if send:
            await ios.send(
                conn, h.id, line.io_id, "Own", "", "", {"price": "¥250"}, AT, stripe=PAY
            )
    return str(line.io_id)


async def test_the_panel_warns_of_every_started_day(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from test_delivery import local  # noqa: PLC0415

    three = await _own_pending(pool, 3)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "owner"})
    ui_at.cookies.set("lang", "ja")
    clock[0] = local(MON, 21)
    page = (await ui_at.get(f"/inbox/{three}")).text
    warning = page[: page.index(f'action="/inbox/{three}/accept"')]
    assert (
        "今日（12/7）はすでに始まっています。"
        "承認すると、今日の配信は承認した時刻から計測されます（残り3時間）。"
    ) in warning
    clock[0] = local(MON + timedelta(days=2), 12)  # Wed: Mon and Tue are over, Wed is half gone
    page = (await ui_at.get(f"/inbox/{three}")).text
    warning = page[: page.index(f'action="/inbox/{three}/accept"')]
    assert "12/7（月）・12/8（火）・今日（12/9）はすでに始まっています。" in warning
    assert "承認すると、今日の配信は承認した時刻から計測されます（残り12時間）。" in warning
    assert "承認しても、12/7（月）・12/8（火）の配信は計測されません。" in warning
    assert "¥" not in warning[warning.index("すでに始まっています") :]
    clock[0] = local(MON - timedelta(days=1), 12)  # Sunday: nothing has started
    assert "すでに始まっています" not in (await ui_at.get(f"/inbox/{three}")).text


async def test_a_withdrawn_io_reads_for_the_owner(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    withdrawn, declined = await _sent(pool, m), await _sent(pool, m)
    async with pool.connection() as conn:
        await ios.withdraw(conn, m.advertiser.id, UUID(withdrawn), at=AT, stripe=PAY)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    await ui_at.post(f"/inbox/{declined}/decline", data={"reason": "No room"})
    for io, said in (
        (withdrawn, "Foodsが12/1（火）に取り下げました。"),
        (declined, "12/1（火）に却下しました：No room"),
    ):
        page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
        verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
        assert verdict and verdict[1] == said and "¥" not in verdict[1]
        assert "ウォレット" not in page and "返金" not in page and ">金額<" not in page


async def test_the_advertiser_never_sees_clash_notices(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """A second pending IO fills the first one's day: only the owner deciding hears of it."""
    m = await market(pool)
    first = await _sent(pool, m)
    async with pool.connection() as conn:
        line = await ios.add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 1, None, False, at=AT
        )
        await ios.send(
            conn, m.advertiser.id, line.io_id, "Rival", "", "", {"price": "¥1"}, at=AT, stripe=PAY
        )
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    for lang in ("en", "ja"):
        ui_at.cookies.set("lang", lang)
        page = (await ui_at.get(f"/ios/{first}")).text
        assert "2026-0002" not in page and "can no longer be accepted" not in page
        assert "承認できなくなります" not in page
    assert "Martの回答を待っています。期限 12/4（金）12:00。" in page  # one date format


async def test_the_owner_reads_its_pending_and_expired_verdicts(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)  # due Fri 12/4 12:00 in Tokyo, three days from AT
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and verdict[1] == "回答期限 12/4（金）12:00（あと3日）"
    async with pool.connection() as conn:
        await ios.expire_overdue(conn, AT + timedelta(days=30), stripe=PAY)
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and verdict[1] == "期限までに回答しなかったため取り消されました。"


async def test_waiting_and_review_days_are_told_apart(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    """Two ¥100 days at 20 %: Mon delivered 2 % (under review, ¥2 after the prefilled refund),
    Tue still waiting (¥80)."""
    from promoreel.plays import record_upload  # noqa: PLC0415
    from promoreel.settlement import pay_passed_days  # noqa: PLC0415
    from test_io_routes import _io_of_line  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]
    from test_plays import IP  # noqa: PLC0415
    from test_settlement import SIX, UP, _delivered, _screen  # noqa: PLC0415  # pyright: ignore

    _, [line], [booking], screen = await _screen(pool, days=2)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(booking, 2))
        await pay_passed_days(conn, SIX, stripe=PAY)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{await _io_of_line(pool, line)}", headers=JA)).text
    money = page[page.index(">金額<") : page.index("</section>", page.index(">金額<"))]
    assert "<dt>放映待ち</dt><dd>¥80 <small>1日</small></dd>" in money
    assert "<dt>確認中</dt><dd>¥2 <small>（確認後に確定）</small></dd>" in money
    page = (await ui_at.get(f"/inbox/{await _io_of_line(pool, line)}")).text
    assert "<dt>To come</dt><dd>¥80" in page and "<dt>Under review</dt><dd>¥2" in page


async def test_no_shinsa_machi_anywhere(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    for who, paths in (("b", ("/ios", f"/ios/{io}")), ("r", ("/inbox", f"/inbox/{io}"))):
        ui_at.cookies.clear()
        await login(pool, ui_at, await _user(pool, f"{who}@example.com"))
        for path in paths:
            page = (await ui_at.get(path, headers=JA)).text
            assert "承認待ち" in page and "審査待ち" not in page, path


async def test_an_own_pending_io_panel_has_no_money(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _own_pending(pool, 1)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "owner"})
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    start = page.index('class="panel"')
    panel = page[start : page.index("</aside>", start)]
    assert "受取額" not in panel and "手数料" not in panel and "返金" not in panel
    assert "過ぎると自動で取り消されます。" in panel and "承認する" in panel
    assert "広告はいつでも入れ替えられます" in panel and 'name="schedule"' not in panel



async def test_an_own_accepted_io_shows_its_schedule_to_the_owner(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _own_pending(pool, 3)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "owner"})
    r = await ui_at.post(f"/inbox/{io}/accept", data={"var:price": "¥250"})
    assert r.status_code == 303, r.text
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    assert 'aria-labelledby="schedule"' in page and "放映スケジュール" in page
    assert f'hx-post="/ios/{io}/lines/' in page  # changed here, as on its advertiser side
    assert "放映スケジュールをオフにする" not in page and "/stop" not in page  # nobody to stop


async def test_the_panel_does_not_repeat_the_deadline(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _due_in(pool, m, 71)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    assert page.count("あと2日") == 2


async def test_a_full_refund_review_shows_checking_not_zero(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    from test_io_routes import _io_of_line  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]
    from test_settlement import SIX, _in_review  # noqa: PLC0415  # pyright: ignore

    _, line = await _in_review(pool, pct=0)
    io = await _io_of_line(pool, line)
    clock[0] = SIX + timedelta(hours=1)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    money = page[page.index(">金額<") : page.index("</section>", page.index(">金額<"))]
    assert "<dt>確認中</dt><dd>確認後に確定</dd>" in money and "¥0" not in money
    earnings = (await ui_at.get("/payable", headers=JA)).text
    stages = re.findall(r'<div class="stage">\s*<h2>(.+?)</h2>\s*<b>(.+?)</b>', earnings)
    assert ("確認中", "確認中") in stages
    rows = earnings[earnings.index('<tr class="io">') : earnings.index("</table>")]
    assert "¥0" not in rows and rows.count('<td class="num" data-label="受取額">確認中</td>') == 2


async def test_verdict_ranges_are_unspaced(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _settled_io(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    verdict = re.search(r'<p class="verdict">(.*?)</p>', page)
    assert verdict and " 〜 " not in verdict[1]
    from test_reports import D0  # noqa: PLC0415

    def day(d: date) -> str:
        return f"{d.month}/{d.day}（{'月火水木金土日'[d.weekday()]}）"

    assert f"{day(D0)}〜{day(D0 + timedelta(2))}に放映しました。" in verdict[1]


async def test_an_own_io_shows_no_money_in_the_inbox(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    own = await _own_pending(pool, 1)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "owner"})
    page = (await ui_at.get("/inbox")).text
    row = page[page.index(f'href="/inbox/{own}"') :]
    row = row[: row.index("</tr>")]
    assert '<td class="num" data-label="Total"></td>' in row and "¥" not in row


async def test_the_panels_range_is_unspaced(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _sent(pool, await market(pool))
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    assert "を1広告主分、12/7（月）〜12/9（水）（" in page


async def test_the_legend_is_swatches_and_meaning_only(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io}", headers=JA)).text
    legend = re.search(r'<p class="legend">(.*?)</p>', page, re.S)
    assert legend
    text = legend.group(1)
    assert "破線" not in page and "実線" not in page and "空白：" not in page
    # Only what the strip draws: no day of it is full, and grey is outside its hours, not free.
    assert "この広告掲載申込" in text and "他に販売済み" not in text and "空き" not in text
    assert re.search(r'class="key mine" style="--k:#', text)
    assert "完売" not in page
    assert re.search(r'<p class="sr">[^<]*この広告掲載申込で1広告主分', page)


async def _sold_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, accept: bool, who: str
) -> str:
    m = await market(pool)
    io = await _sent(pool, m)
    async with pool.connection() as conn:
        await conn.execute("update dayparts set positions = 1")
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    if accept:
        await ui_at.post(f"/inbox/{io}/accept", data={"var:price": "¥180"})
    if who == "advertiser":
        ui_at.cookies.clear()
        await login(pool, ui_at, await _user(pool, "b@example.com"))
        return (await ui_at.get(f"/ios/{io}", headers=JA)).text
    return (await ui_at.get(f"/inbox/{io}", headers=JA)).text


async def test_a_pending_io_whose_days_others_filled_draws_them_full(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    first, second = await _sent(pool, m), await _sent(pool, m)
    async with pool.connection() as conn:
        await conn.execute("update dayparts set positions = 1")
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    await ui_at.post(f"/inbox/{first}/accept", data={"var:price": "¥180"})
    page = (await ui_at.get(f"/inbox/{second}", headers=JA)).text
    lanes = "".join(re.findall(r'<span class="lane"[^>]*>(.*?)</span>', page, re.S))
    # Its 3 days are the others' now: drawn full, as a sold-out kind is, never as this IO's.
    assert lanes.count('<i class="full">') and 'class="mine"' not in lanes
    legend = re.search(r'<p class="legend">(.*?)</p>', page, re.S)
    assert legend and '<i class="key full"></i> 他に販売済み' in legend.group(1)
    assert "他で売り切れのため、承認できません" in page


async def test_an_accepted_owner_io_stamps_each_filled_day_sold(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    page = await _sold_page(pool, ui_at, True, "owner")
    assert page.count('<em class="stamp"') == 4  # three days and the legend's key
    assert '<em class="stamp">完売</em> 満枠</p>' in page and "完売：" not in page
    # the weekday in brackets: 「7月」 would read as July
    assert re.search(r'<b>\d{1,2}（[月火水木金土日]）</b><span class="lane"', page)


async def test_the_advertiser_and_a_pending_io_have_no_sold_stamp(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    assert "完売" not in await _sold_page(pool, ui_at, True, "advertiser")


async def test_a_pending_io_has_no_sold_stamp(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    assert "完売" not in await _sold_page(pool, ui_at, False, "owner")


async def test_another_side_with_something_waiting_says_so(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """On the advertiser side, an IO waiting for the same organisation's owner answer shows on
    the switch and, quieter, on 今日."""
    await _own_pending(pool, 1)
    await login(pool, ui_at, await house_hand(pool))
    await ui_at.post("/account/side", data={"side": "advertiser"})
    page = (await ui_at.get("/")).text
    assert '<section class="part other" aria-labelledby="as-owner">' in page
    assert re.search(r'value="owner"><button>Owner <span aria-hidden="true">\(1\)', page)


H = {"HX-Request": "true"}


async def test_htmx_opens_a_review_in_the_list(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    a, b = await _sent(pool, m), await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.get(f"/inbox/{a}", headers=H)
    assert r.status_code == 200 and "<html" not in r.text and 'id="inbox"' in r.text
    assert r.text.count('class="review"') == 1
    assert f'action="/inbox/{a}/accept"' in r.text and f'action="/inbox/{b}/accept"' not in r.text
    assert f'hx-get="/inbox/{b}"' in r.text and "<cuelay-video" in r.text


async def test_the_plain_io_page_is_unchanged(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    a = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{a}")).text
    assert "<html" in page and 'class="review"' not in page


async def test_htmx_on_a_decided_io_opens_nothing(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    a = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    await ui_at.post(f"/inbox/{a}/decline", data={"reason": "No"})
    r = await ui_at.get(f"/inbox/{a}", headers=H)
    assert 'class="review"' not in r.text and f'hx-get="/inbox/{a}"' not in r.text


async def test_inbox_page_loads_the_player(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert "/static/design/player.js" in (await ui_at.get("/inbox")).text


async def test_htmx_next_goes_down_the_deadlines_then_wraps(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    ids: list[UUID] = []
    async with pool.connection() as conn:
        for h in (0, 1, 2):
            line = await ios.add_line(
                conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, at=AT
            )
            await ios.send(
                conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"},
                at=AT + timedelta(hours=h), stripe=PAY,
            )  # fmt: skip
            ids.append(line.io_id)
    a, b, c = ids
    await login(pool, ui_at, await _user(pool, "r@example.com"))

    def opened(text: str) -> list[UUID]:
        return [x for x in ids if f'action="/inbox/{x}/decline"' in text]

    r = await ui_at.post(
        f"/inbox/{b}/decline", data={"reason": "No"}, headers={"HX-Request": "true"}
    )
    assert opened(r.text) == [c]
    r = await ui_at.post(
        f"/inbox/{c}/decline", data={"reason": "No"}, headers={"HX-Request": "true"}
    )
    assert opened(r.text) == [a]


async def _two(pool: AsyncConnectionPool, ui: httpx.AsyncClient) -> tuple[str, str]:
    m = await market(pool)
    a, b = await _sent(pool, m), await _sent(pool, m)
    await login(pool, ui, await _user(pool, "r@example.com"))
    return a, b


async def test_htmx_accept_opens_the_next_and_lowers_the_count(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    a, b = await _two(pool, ui_at)
    r = await ui_at.post(f"/inbox/{a}/accept", data={"var:price": "¥180"}, headers=H)
    assert r.status_code == 200 and f'action="/inbox/{b}/accept"' in r.text
    assert f'hx-get="/inbox/{a}"' not in r.text
    assert re.search(r'<span id="n-inbox"[^>]*hx-swap-oob="true"[^>]*>.*1', r.text, re.S)
    assert "<html" not in r.text and 'hx-post="/inbox/' in r.text


async def test_htmx_decline_of_the_last_says_nothing_else(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    a = await _sent(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post(f"/inbox/{a}/decline", data={"reason": "No"}, headers=H)
    assert 'class="review"' not in r.text and "Nothing else is waiting." in r.text
    assert re.search(r'<span id="n-inbox"[^>]*hx-swap-oob="true"[^>]*>\s*</span>', r.text)


async def test_htmx_decline_without_a_reason_keeps_the_row_open(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    a, _ = await _two(pool, ui_at)
    r = await ui_at.post(f"/inbox/{a}/decline", data={"reason": ""}, headers=H)
    assert r.status_code == 400 and f'action="/inbox/{a}/decline"' in r.text
    assert "<html" not in r.text and 'class="error"' in r.text


async def test_htmx_accept_refused_keeps_the_typed_value(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    a, _ = await _two(pool, ui_at)
    r = await ui_at.post(f"/inbox/{a}/accept", data={"var:price": ""}, headers=H)
    assert r.status_code == 400 and f'action="/inbox/{a}/accept"' in r.text
    assert "Fill in price to accept." in r.text and "<html" not in r.text


async def test_htmx_decline_without_stripe_says_so(
    pool: AsyncConnectionPool, ui_bare: httpx.AsyncClient
) -> None:
    from test_ios import _sent as sent  # pyright: ignore  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await sent(conn, m, [("day", MON, 1)])
    await login(pool, ui_bare, await _user(pool, "r@example.com"))
    r = await ui_bare.post(f"/inbox/{io.id}/decline", data={"reason": "No room"}, headers=H)
    assert r.status_code == 400 and f'action="/inbox/{io.id}/decline"' in r.text
    assert "Card payments aren't set up here." in html.unescape(r.text)


async def test_htmx_accepting_twice_lands_on_the_list(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    a, _ = await _two(pool, ui_at)
    for _ in range(2):
        r = await ui_at.post(f"/inbox/{a}/accept", data={"var:price": "¥180"}, headers=H)
        assert r.status_code == 200 and 'id="inbox"' in r.text


async def test_the_io_pages_forms_stay_plain(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    a, _ = await _two(pool, ui_at)
    assert "hx-post" not in (await ui_at.get(f"/inbox/{a}")).text
