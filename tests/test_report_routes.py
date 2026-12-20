import re
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
from psycopg_pool import AsyncConnectionPool

from conftest import FIXED
from promoreel import sales
from promoreel.money import amount as yen
from promoreel.settlement import shares
from promoreel.ios import decline
from promoreel.plays import record_upload, record_views, record_web
from promoreel.settlement import pay_passed_days
from test_account_routes import login
from test_delivery import local
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import Market, make_slot, market
from test_reports import WEB_DAY, delivered_day, past_io, members, web_line
from test_settlement import SIX, UP, _in_review, _screen  # pyright: ignore
from test_settlement import _delivered as delivered  # pyright: ignore
from test_plays import IP
from fake_stripe import PAY

BOM = "﻿"
LINES_HEAD = (
    "line,slot,first,last,days,amount,status,views,scans,members,coupons used,till amount,"
    "currency,hours bought,hours on air,plays,loops,delivered %,screens delivered,"
    "2-second views,impressions,hours with traffic,views outside bought hours"
)
DAYS_HEAD = "day,IO,advertiser,amount,fee,your share,status,delivered %,under review"


async def _seed(pool: AsyncConnectionPool) -> tuple[Market, str]:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await members(conn, m, io, 6, 6, 12)
    return m, str(io.id)


async def _as(pool: AsyncConnectionPool, http: httpx.AsyncClient, email: str) -> None:
    http.cookies.clear()
    await login(pool, http, await _user(pool, email))


async def test_the_advertiser_reads_its_io_report_and_csv(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _, io = await _seed(pool)
    await _as(pool, ui_at, "b@example.com")
    r = await ui_at.get(f"/ios/{io}")
    assert r.status_code == 200
    assert "¥6,000" in r.text and "Tried it?" in r.text and "Aired on" in r.text
    assert "from 5 coupon users" not in r.text
    assert "/ios/" + io + "/report/lines.csv" in r.text
    c = await ui_at.get(f"/ios/{io}/report/lines.csv")
    assert c.headers["content-type"] == "text/csv; charset=utf-8"
    assert 'filename="2026-0001-lines.csv"' in c.headers["content-disposition"]
    head, *rows = c.text.removeprefix(BOM).splitlines()
    assert head == LINES_HEAD
    assert len(rows) == 1 and ",Home · All day," in rows[0] and ",settling,0,12,12,12," in rows[0]
    a = await ui_at.get(f"/ios/{io}/report/answers.csv")
    head, *rows = a.text.removeprefix(BOM).splitlines()
    assert head == "line,question,choice,answers,rate,coupons used"
    assert len(rows) == 2 and rows[0].endswith("Tried it?,Yes,6,50.0%,6")


async def test_reports_are_404_to_anyone_else(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, io = await _seed(pool)
    ios = [f"/ios/{io}/report/lines.csv", f"/ios/{io}/report/answers.csv"]
    slot = [
        f"/slots/{m.slot.id}/report",
        f"/slots/{m.slot.id}/report/bookings.csv",
        f"/slots/{m.slot.id}/report/days.csv",
    ]
    for path in ios + slot:
        r = await ui_at.get(path, follow_redirects=False)
        back = f"/login?next={quote(path, safe='')}"  # signed in, back to the report
        assert (r.status_code, r.headers["location"]) == (303, back)
    await _as(pool, ui_at, "r@example.com")  # an owner: the wrong side
    assert [(await ui_at.get(p)).status_code for p in ios] == [403] * 2
    await _as(pool, ui_at, "k@example.com")  # another owner
    assert [(await ui_at.get(p)).status_code for p in slot] == [404] * 3
    await _as(pool, ui_at, "b@example.com")  # an advertiser: the wrong side
    assert [(await ui_at.get(p)).status_code for p in slot] == [403] * 3
    from test_ios import _org  # pyright: ignore[reportPrivateUsage]
    from promoreel import accounts

    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op9@example.com")
        await _org(conn, "b2@example.com", "Other", "advertiser", op)
    await _as(pool, ui_at, "b2@example.com")
    assert [(await ui_at.get(p)).status_code for p in ios] == [404] * 2


async def test_the_owner_reads_its_slot_report_and_csv(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, _ = await _seed(pool)
    await _as(pool, ui_at, "r@example.com")
    r = await ui_at.get(f"/slots/{m.slot.id}/report")
    assert r.status_code == 200 and "Foods" in r.text and "2026-0001" in r.text
    assert "/report" in (await ui_at.get(f"/slots/{m.slot.id}")).text
    d = await ui_at.get(f"/slots/{m.slot.id}/report/days.csv")
    assert 'filename="slot-Home-days.csv"' in d.headers["content-disposition"]
    head, *rows = d.text.removeprefix(BOM).splitlines()
    assert head == DAYS_HEAD and len(rows) == 3
    assert ",2026-0001,Foods," in rows[0]
    b = await ui_at.get(f"/slots/{m.slot.id}/report/bookings.csv")
    head, *rows = b.text.removeprefix(BOM).splitlines()
    assert head == "IO,advertiser,first,last,status,scans,members,coupons used"
    assert rows[0].startswith("2026-0001,Foods,") and rows[0].endswith(",12,12,12")


async def test_the_slot_report_never_shows_the_till(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """12 members spent ¥6,000 with their coupons: the owner sees the counts, not the till."""
    m, _ = await _seed(pool)
    await _as(pool, ui_at, "r@example.com")
    for lang in ("en", "ja"):
        ui_at.cookies.set("lang", lang)
        page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
        assert "¥6,000" not in page and "Till amount" not in page and "レジ金額" not in page
    csv = (await ui_at.get(f"/slots/{m.slot.id}/report/bookings.csv")).text
    assert "till" not in csv and "6000" not in csv and "JPY" not in csv


async def test_a_pending_io_has_no_report_yet(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    from test_io_routes import _draft  # pyright: ignore[reportPrivateUsage]

    await _as(pool, ui_at, "b@example.com")
    path = await _draft(ui_at, m)
    await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥250"})
    page = (await ui_at.get(path)).text
    assert "Waiting for Mart to answer." in page
    assert "/report" not in page and "Results" not in page


async def test_a_declined_io_says_it_was_not_accepted(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    from test_io_routes import _draft  # pyright: ignore[reportPrivateUsage]

    await _as(pool, ui_at, "b@example.com")
    path = await _draft(ui_at, m)
    await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥250"})
    async with pool.connection() as conn:
        await decline(conn, m.owner.id, UUID(path.rsplit("/", 1)[1]), "No room", FIXED, stripe=PAY)
    page = (await ui_at.get(path)).text
    assert "Mart declined: No room." in page and "Results" not in page and "/report" not in page


async def test_the_members_column_is_not_the_org_member_list(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, io = await _seed(pool)
    await _as(pool, ui_at, "b@example.com")
    ui_at.cookies.set("lang", "ja")
    assert "会員数" in (await ui_at.get(f"/ios/{io}")).text
    await _as(pool, ui_at, "r@example.com")
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert '<th scope="col" class="num">会員数</th>' in page and "メンバー一覧</th>" not in page


async def test_the_results_in_japanese(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _, io = await _seed(pool)
    await _as(pool, ui_at, "b@example.com")
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/ios/{io}")).text
    assert "結果" in page and "CSVをダウンロード" in page and "スキャン12件" in page


async def test_the_slot_report_statuses_in_japanese(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, _ = await _seed(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "update io_days set status = 'released' where day = (select min(day) from io_days)"
        )
        await conn.execute("update io_days set status = 'paid' where status = 'waiting'")
    await _as(pool, ui_at, "r@example.com")
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert "精算済み" in page and "広告主へ返金済み" in page
    assert "Released" not in page and "Paid<" not in page


# --- delivery -----------------------------------------------------------------------------------

ADDRESS = "198.51.100.7"


async def _delivered(pool: AsyncConnectionPool) -> tuple[Market, str, UUID]:
    """A paid screen day whose screen is "Till 7" at ADDRESS; returns the market, IO and screen."""
    m, line, _, screen = await delivered_day(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "update screens set name = 'Till 7', last_ip = %s where id = %s", (ADDRESS, screen.id)
        )
        cur = await conn.execute("select io_id from io_lines where id = %s", (line,))
        row = await cur.fetchone()
        assert row
    return m, str(row[0]), screen.id


async def _web(pool: AsyncConnectionPool, m: Market) -> tuple[str, str]:
    """A page line on a new slot "Far" with 3 views at 17:00 and 1 at 19:00; none at 18:00.
    Returns the IO and the slot."""
    async with pool.connection() as conn:
        far = await make_slot(conn, m.owner, "Far")
        io, booking = await web_line(conn, m, far)
        at = local(WEB_DAY, 17, 5)
        await record_views(conn, [(booking, at, None)] * 3 + [(booking, local(WEB_DAY, 19), None)])
        await record_web(conn, [(booking, uuid4(), "impression", at)])
    return str(io.id), str(far.id)


async def test_advertiser_report_has_no_ip_or_screen_rows(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _, io, screen = await _delivered(pool)
    await _as(pool, ui_at, "b@example.com")
    page = (await ui_at.get(f"/ios/{io}")).text
    assert "2.0 / 2.0" in page and "1 / 1" in page  # hours on air / bought, screens delivering
    lines = (await ui_at.get(f"/ios/{io}/report/lines.csv")).text
    for text in (page, lines):
        assert ADDRESS not in text and "Till 7" not in text and str(screen) not in text
        assert "Outside its hours" not in text and "outside_hours" not in text


async def test_owner_report_shows_each_screen_and_address(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, _, _ = await _delivered(pool)
    await _as(pool, ui_at, "r@example.com")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    row = re.search(
        r'<tr><td data-label="Day">2026-12-07</td><td data-label="Screen">Till 7</td>.*?</tr>',
        page,
    )
    assert row, page
    assert row.group(0) == (
        '<tr><td data-label="Day">2026-12-07</td><td data-label="Screen">Till 7</td>'
        '<td class="num" data-label="Hours on air">2.0</td><td class="num" data-label="Plays">50</td>'
        '<td class="num" data-label="Loops">50</td><td data-label="Refused events">Outside its hours: 1</td>'
        f'<td data-label="Last address">{ADDRESS}</td></tr>'
    )


async def test_a_day_under_review_is_labelled_on_both_reports(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        cur = await conn.execute("select io_id from io_lines where id = %s", (line,))
        row = await cur.fetchone()
        assert row
    await _as(pool, ui_at, "b@example.com")
    assert "Under review" in (await ui_at.get(f"/ios/{row[0]}")).text
    ui_at.cookies.set("lang", "ja")
    assert "確認中" in (await ui_at.get(f"/ios/{row[0]}")).text
    await _as(pool, ui_at, "r@example.com")
    assert "Being checked" in (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    days = (await ui_at.get(f"/slots/{m.slot.id}/report/days.csv")).text
    assert days.removeprefix(BOM).splitlines()[1].endswith(",waiting,72,yes")
    ui_at.cookies.set("lang", "ja")
    assert "確認中" in (await ui_at.get(f"/slots/{m.slot.id}/report")).text


async def test_csvs_gain_the_delivery_columns(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, io, _ = await _delivered(pool)
    web, _ = await _web(pool, m)
    await _as(pool, ui_at, "b@example.com")
    head, row = (await ui_at.get(f"/ios/{io}/report/lines.csv")).text.splitlines()
    assert head.removeprefix(BOM) == LINES_HEAD
    assert row.endswith(",2.0,2.0,50,50,100,1,,,,")
    _, row = (await ui_at.get(f"/ios/{web}/report/lines.csv")).text.splitlines()
    assert row.endswith(",2,,,,,,3,1,1,1")  # 2 hours bought, 3 views and 1 impression in them
    await _as(pool, ui_at, "r@example.com")
    head, row = (await ui_at.get(f"/slots/{m.slot.id}/report/days.csv")).text.splitlines()
    assert head.removeprefix(BOM) == DAYS_HEAD
    assert row.endswith(",paid,100,no")


async def test_a_bought_hour_without_views_is_flagged_on_both_reports(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io, far = await _web(pool, m)
    await _as(pool, ui_at, "b@example.com")
    advertiser = (await ui_at.get(f"/ios/{io}")).text
    await _as(pool, ui_at, "r@example.com")
    owner = (await ui_at.get(f"/slots/{far}/report")).text
    for page in (advertiser, owner):
        assert "Hours with traffic: 1 of 2" in page and "Views outside bought hours: 1" in page
        assert page.count("No views") == 1  # 18:00
        assert (
            '<td data-label="Hour">17:00</td><td class="num" data-label="2-second views">3</td>'
            '<td class="num" data-label="First-frame impressions">1</td>'
        ) in page


async def test_reports_never_say_people_or_reach(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, io, _ = await _delivered(pool)
    web, far = await _web(pool, m)
    banned = re.compile(r"people|reach|viewer|audience|人数|リーチ|視聴者|オーディエンス", re.I)
    advertiser = [f"/ios/{i}{p}" for i in (io, web) for p in ("", "/report/lines.csv")]
    owner = [f"/slots/{s}/report{p}" for s in (m.slot.id, far)
                for p in ("", "/days.csv", "/bookings.csv")]  # fmt: skip
    for email, paths in (("b@example.com", advertiser), ("r@example.com", owner)):
        await _as(pool, ui_at, email)
        for lang in ("en", "ja"):
            ui_at.cookies.set("lang", lang)
            for path in paths:
                r = await ui_at.get(path)
                assert r.status_code == 200 and not banned.search(r.text), (path, lang)


async def test_the_slot_reports_expected_is_its_upcoming_stage(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """Mon short and under review, Tue and Wed to air: only those two are expected."""
    m, [line], [booking], screen = await _screen(pool, days=3)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, delivered(booking, 72))
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        upcoming = await sales.upcoming(conn, m.slot.id)
    assert upcoming == 160
    await _as(pool, ui_at, "r@example.com")
    ui_at.cookies.set("lang", "ja")
    report = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    sell = (await ui_at.get(f"/slots/{m.slot.id}")).text
    assert "放映待ち: ¥160" in report
    assert re.search(r"放映待ち <b>¥160</b>", sell)
    assert line


# --- one status word ----------------------------------------------------------------------------


async def test_slot_report_links_each_io(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_org_routes import member

    m, io = await _seed(pool)
    await _as(pool, ui_at, "r@example.com")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert f'<a href="/inbox/{io}">2026-0001</a>' in page
    admin = await _user(pool, "r@example.com")
    await member(pool, admin)
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "hanako@example.com"))
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert "2026-0001" in page and "/inbox/" not in page


async def test_slot_report_says_ended_after_the_last_day(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, _ = await _seed(pool)
    await _as(pool, ui_at, "r@example.com")
    for lang, active in (("en", "Active"), ("ja", "有効")):
        ui_at.cookies.set("lang", lang)
        page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
        assert active not in page
        assert ("Settling" if lang == "en" else "精算中") in page
    b = (await ui_at.get(f"/slots/{m.slot.id}/report/bookings.csv")).text.splitlines()[1]
    assert ",settling," in b


async def test_slot_report_money_uses_the_stages(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select d.amount, d.fee, v.refund_pct from io_days d"
            " join delivery_days v on v.line_id = d.line_id and v.day = d.day"
            " where d.line_id = %s",
            (line,),
        )
        amount, fee, refund = await cur.fetchone()  # pyright: ignore
    await _as(pool, ui_at, "r@example.com")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    days = page[page.index("Earnings by day") :]
    row = re.search(r"<tr><td data-label=\"Day\">.*?</tr>", days)
    assert row
    assert "Being checked" in row.group(0) and "¥0<" not in row.group(0)
    assert yen(shares(amount, fee, refund)[1]) in row.group(0)
    assert "Under review" not in days and "Waiting<" not in days
    ui_at.cookies.set("lang", "ja")
    assert "確認中" in (await ui_at.get(f"/slots/{m.slot.id}/report")).text


async def test_an_empty_slot_report_says_so(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _as(pool, ui_at, "r@example.com")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert "No IOs yet." in page and "<table" not in page.split("<h2>Insertion orders")[1][:400]
    ui_at.cookies.set("lang", "ja")
    assert "まだ広告掲載申込はありません。" in (await ui_at.get(f"/slots/{m.slot.id}/report")).text


def _header(page: str) -> str:
    return page[page.index("</a></p>\n<p>") + 8 : page.index("<h2>")].strip()


async def test_the_slot_report_header_uses_the_stages(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """Mon delivered 72 % and is under review: ¥58 after the prefilled 28 % refund. Tue and Wed
    are still to air."""
    m, _, [booking], screen = await _screen(pool, days=3)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, delivered(booking, 72))
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
    await _as(pool, ui_at, "r@example.com")
    ui_at.cookies.set("lang", "ja")
    header = _header((await ui_at.get(f"/slots/{m.slot.id}/report")).text)
    assert header == "<p>放映待ち: ¥160 · 確認中: ¥58 · 精算済み: ¥0</p>"


async def test_a_partly_refunded_day_on_the_slot_report_says_how_much(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """Worded as 売上・入金 words it: 一部返金 and its percentage."""
    m, line = await _in_review(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "update io_days set status = 'part', release_pct = 28, review_at = null"
            " where line_id = %s",
            (line,),
        )
    await _as(pool, ui_at, "r@example.com")
    ui_at.cookies.set("lang", "ja")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert "一部返金 28%" in page, re.findall(r"data-label=\"状態\">([^<]*)", page)


async def test_a_full_refund_review_on_the_slot_report_has_no_amount(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    """Delivered 0 %: the prefilled refund is all of it, so nothing shows as ¥0."""
    m, _ = await _in_review(pool, pct=0)
    await _as(pool, ui_at, "r@example.com")
    page = (await ui_at.get(f"/slots/{m.slot.id}/report")).text
    assert _header(page) == "<p>Expected: ¥0 · Being checked · Settled: ¥0</p>"
    days = page[page.index("Earnings by day") :]
    row = re.search(r"<tr><td data-label=\"Day\">.*?</tr>", days)
    assert row and "Being checked" in row[0]
    assert '<td class="num" data-label="You receive"></td>' in row[0]
