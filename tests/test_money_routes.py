import re
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, delivery
from promoreel.delivery import review_days
from conftest import FIXED
from promoreel.ios import accept
from promoreel.market import set_settings
from promoreel.plays import record_upload
from promoreel.settlement import decide_review, pay_passed_days
from test_account_routes import login
from test_io_routes import _draft, _user  # pyright: ignore[reportPrivateUsage]
from test_reports import _drop_all_day, past_io  # pyright: ignore
from test_ios import MON, _sent  # pyright: ignore
from test_ios import market
from test_settlement import SIX, TOKYO, UP, _delivered, _line, _screen  # pyright: ignore
from test_delivery import local
from test_plays import IP, ev
from test_earnings import paid_out, to_review
from test_org_routes import member
from fake_stripe import PAY, FakeStripe


async def _op(pool: AsyncConnectionPool, http: httpx.AsyncClient) -> accounts.User:
    op = await _user(pool, "op@example.com")
    await login(pool, http, op)
    return op


async def test_settings_change_the_next_ios_fee(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _op(pool, ui_at)
    r = await ui_at.post("/op/money/settings", data={"fee_pct": "101", "deadline_h": "72"})
    assert r.status_code == 400 and "The fee is 0 to 100 %." in r.text
    r = await ui_at.post("/op/money/settings", data={"fee_pct": "25", "deadline_h": "72"})
    assert r.status_code == 303
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        cur = await conn.execute("select fee_pct from ios where id = %s", (io.id,))
        row = await cur.fetchone()
    assert row and row[0] == 25


async def _io_of(pool: AsyncConnectionPool, line: object) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute("select io_id from io_lines where id = %s", (line,))
        row = await cur.fetchone()
    assert row
    return str(row[0])


async def test_the_operator_cancels_a_line_from_a_day(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _op(pool, ui_at)
    async with pool.connection() as conn:
        line = await _line(conn, m)
    page = (await ui_at.get("/op/bookings")).text
    assert "2026-0001" in page and "Foods" in page and "Mart" in page
    r = await ui_at.post(
        f"/op/ios/{await _io_of(pool, line)}/lines/{line}/cancel",
        data={"first": str(MON), "pct": "100", "reason": "Closed"},
    )
    assert r.status_code == 303
    async with pool.connection() as conn:
        cur = await conn.execute("select cancelled_from from io_lines where id = %s", (line,))
        row = await cur.fetchone()
        assert row and row[0] == MON
    cancelled = (await ui_at.get("/op/bookings")).text.split('id="cancelled"')[1]
    assert "2026-0001" in cancelled and "Closed" in cancelled


async def test_only_the_operator_sees_money_pages(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.get("/op/money/review")).status_code == 403
    assert (await ui_at.get("/op/bookings")).status_code == 403


async def test_the_advertiser_sees_its_wallet_and_holds(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _sent(conn, m, [("day", MON, 3)])
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/wallet")).text
    assert "¥3,000" in page
    assert "Available" not in page and "Top-up" not in page  # no balance: the card holds


async def test_the_owner_sees_its_settled_and_payouts(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _line(conn, m)
        await pay_passed_days(conn, TOKYO + timedelta(days=3), stripe=PAY)
        await paid_out(conn, m, "po_1", 2_300, MON + timedelta(4))
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get("/payable")).text
    assert "¥0" in page and "¥2,400" in page and "¥2,300" in page
    home = (await ui_at.get("/")).text  # settled is on its Stripe balance: not still to come
    assert '<p class="figure zero"><span>Still to come</span><b>¥0</b>' in home


async def test_earnings_follow_the_money_in_four_stages(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    op = await _user(pool, "op@example.com")
    async with pool.connection() as conn:
        line = await _line(conn, m)
        await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY)
        await to_review(conn, line, MON + timedelta(1))
        await decide_review(
            conn, line, MON + timedelta(1), refund_pct=30, by=op, stripe=PAY
        )  # ¥560
        await paid_out(conn, m, "po_1", 500, MON + timedelta(3))  # Thu 12/10
        await paid_out(conn, m, "po_2", 300, MON + timedelta(4))  # Fri 12/11
        cur = await conn.execute("select id from ios")
        row = await cur.fetchone()
        assert row
        io_id = row[0]
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get("/payable")).text
    assert "<title>売上・入金 · Promoreel</title>" in page and "<h1>売上・入金</h1>" in page
    stages = re.findall(r'<div class="stage[^"]*">\s*<h2>(.+?)</h2>\s*<b>(.+?)</b>', page)
    assert stages == [
        ("放映待ち", "¥800"), ("確認中", "¥0"), ("精算済み", "¥1,360"),
        ("入金済み", "¥800"),
    ]  # fmt: skip
    assert "最後の振込 12/11（金）" in page
    transfers = page.split('<aside class="panel">')[1].split("</aside>")[0]
    assert "12/11（金） · ¥300" in transfers and "12/10（木） · ¥500" in transfers
    assert transfers.index("12/11") < transfers.index("12/10")  # newest first
    assert page.count(f'href="/inbox/{io_id}"') == 1
    assert "2日精算済み（1日一部返金） · 放映待ち 1日" in page and "一部返金 30%" in page
    assert (
        "確定した売上は Stripe があなたの口座へ振り込みます。"
        "Stripe の決済手数料が先に差し引かれます。" in page
    )
    assert "振込待ち" not in page  # no operator transfers to wait for
    ui_at.headers["Accept-Language"] = "en"
    page = (await ui_at.get("/payable")).text
    assert "Settled" in page and "2 days settled (1 partly refunded)" in page
    assert (
        "Stripe pays your settled earnings to your bank; Stripe&#39;s card fees come out first."
        in page
    )
    assert "1 day to air" in page and "1 days" not in page
    ui_at.cookies.clear()
    await login(pool, ui_at, await member(pool, await _user(pool, "r@example.com")))
    page = (await ui_at.get("/payable")).text
    assert "2026-0001" in page and 'href="/inbox/' not in page


async def test_a_one_day_io_reads_1_day(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, FIXED, stripe=PAY)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "en"
    page = (await ui_at.get("/payable")).text
    assert "12/7 (Mon) · 1 day</small>" in page and "1 days" not in page


async def test_the_inbox_shows_the_owners_share(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await set_settings(conn, 20, 72)
        io = await _sent(conn, m, [("day", MON, 3)])
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert "¥2,400" in (await ui_at.get(f"/inbox/{io.id}")).text
    assert "¥2,400" in (await ui_at.get("/inbox")).text


async def test_the_inbox_opens_after_a_past_ios_kind_is_removed(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await past_io(conn, m)
        await _drop_all_day(conn, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert (await ui_at.get("/inbox")).status_code == 200
    assert (await ui_at.get(f"/inbox/{io.id}")).status_code == 200


async def test_a_declined_card_is_explained_on_send(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, fake: FakeStripe
) -> None:
    m = await market(pool)
    fake.decline = "card_declined"
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    path = await _draft(ui_at, m)
    r = await ui_at.post(path + "/send", data={"name": "Winter", "var:price": "¥1"})
    assert r.status_code == 400
    assert "Your card was declined." in r.text and 'href="/wallet"' in r.text


async def test_wallet_and_payable_are_per_side(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert (await ui_at.get("/wallet")).status_code == 403
    assert (await ui_at.get("/payable")).status_code == 200
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.get("/payable")).status_code == 403


async def test_a_second_cancel_of_a_line_shows_why(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _op(pool, ui_at)
    async with pool.connection() as conn:
        line = await _line(conn, m)
    io_id = await _io_of(pool, line)
    url = f"/op/ios/{io_id}/lines/{line}/cancel"
    data = {"first": str(MON + timedelta(1)), "pct": "100", "reason": "Closed"}
    assert (await ui_at.post(url, data=data)).status_code == 303
    # the same cancel again lands on its done notice; an earlier-ended one says why
    r = await ui_at.post(url, data=data)
    assert (r.status_code, r.headers["location"]) == (303, f"/op/ios/{io_id}?done=line:{line}")
    r = await ui_at.post(url, data={**data, "first": str(MON + timedelta(2))})
    assert r.status_code == 400 and "already cancelled" in r.text


# --- the review queue ---------------------------------------------------------------------------


async def _two_review_days(pool: AsyncConnectionPool):
    """A two-day screen line: Mon 72 % and Tue 50 % delivered, both gone to review at Wed 06:00."""
    m, [line], [booking], screen = await _screen(pool, days=2)
    tue = MON + timedelta(1)
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(booking, 72))
        await record_upload(conn, screen, IP, UP + timedelta(1), _delivered(booking, 50, tue))
        assert await pay_passed_days(conn, SIX + timedelta(1), stripe=PAY) == 0
    return m, line


async def test_money_page_lists_review_days_oldest_first(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _m, line = await _two_review_days(pool)
    await _op(pool, ui_at)
    async with pool.connection() as conn:
        days = await review_days(conn)
    assert [(d.line_id, d.day) for d in days] == [(line, MON), (line, MON + timedelta(1))]
    page = (await ui_at.get("/op/money/review")).text
    assert "Under-delivered days" in page and "2026-0001" in page
    assert "Delivery = share of the bought time on air" in page
    assert page.index(f"/op/money/days/{line}/{MON}") < page.index(
        f"/op/money/days/{line}/{MON + timedelta(1)}"
    )


async def test_review_row_prefills_the_refund(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _m, _, [booking], screen = await _screen(pool)
    events = _delivered(booking, 72)
    for i in range(2):  # two more loops, each missing the ad on a file error
        t, loop, p = (UP - local(MON, 18, 40 + i)).total_seconds(), str(uuid4()), uuid4()
        events += [
            {"event": "loop_start", "loop": loop, "age": t},
            ev(p, "impression", t - 1, booking, loop=loop),
            ev(p, "error", t - 2, booking, reason="file"),
            {"event": "loop_end", "loop": loop, "age": t - 59},
        ]
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, events)
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        (d,) = await review_days(conn)
    assert (d.plays, d.loops, d.file_missed, d.errors) == (36, 52, 2, {"file": 2})
    assert 0 < d.refund_pct < 100 and d.on_air_s == d.bought_s == 7200
    await _op(pool, ui_at)
    page = (await ui_at.get("/op/money/review")).text
    assert f'value="{d.refund_pct}"' in page
    assert (
        "Foods" in page
        and "Mart" in page
        and "2.0 / 2.0" in page
        and "Plays 36" in page  # the counts under the delivered figure
    )
    assert "File errors" in page and "¥" in page.split("<h2>Under-delivered days")[1]


async def test_operator_confirms_a_refund(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _m, line = await _two_review_days(pool)
    await _op(pool, ui_at)
    r = await ui_at.post(f"/op/money/days/{line}/{MON}", data={"refund_pct": "28"})
    assert r.status_code == 303
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select status, release_pct, refund is not null from io_days"
            " where line_id = %s and day = %s",
            (line, MON),
        )
        assert await cur.fetchone() == ("part", 28, True)  # refunded once the decision committed
        assert [d.day for d in await review_days(conn)] == [MON + timedelta(1)]


async def test_a_bad_refund_shows_an_error(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _, line = await _two_review_days(pool)
    await _op(pool, ui_at)
    for bad in ("101", "x", ""):
        r = await ui_at.post(f"/op/money/days/{line}/{MON}", data={"refund_pct": bad})
        assert r.status_code == 400 and 'role="alert"' in r.text, bad
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select status from io_days where line_id = %s and day = %s", (line, MON)
        )
        assert await cur.fetchone() == ("waiting",)


async def test_a_non_operator_cannot_decide(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    _, line = await _two_review_days(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    r = await ui_at.post(f"/op/money/days/{line}/{MON}", data={"refund_pct": "28"})
    assert r.status_code == 403
    async with pool.connection() as conn:
        assert len(await review_days(conn)) == 2


async def test_a_day_whose_sweep_always_fails_still_reaches_the_operator(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, [line], _, _ = await _screen(pool)

    async def boom(*_a: object) -> None:
        raise RuntimeError("rollup broke")

    monkeypatch.setattr(delivery, "rollup", boom)
    async with pool.connection() as conn:
        assert await pay_passed_days(conn, SIX - timedelta(minutes=1), stripe=PAY) == 0
        assert await review_days(conn) == []
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        (d,) = await review_days(conn)
        assert (d.line_id, d.day, d.bought_s, d.plays, d.errors) == (line, MON, 0, 0, {})
        cur = await conn.execute("select status from io_days where line_id = %s", (line,))
        assert await cur.fetchone() == ("waiting",)
    await _op(pool, ui_at)
    page = (await ui_at.get("/op/money/review")).text
    assert "No measurement" in page and 'value="0"' in page


async def test_payable_reads_the_glossary_and_mutes_zero_stages(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await _line(conn, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get("/payable")).text
    assert "放映待ち" in page and "精算済み" in page and "これから" not in page
    assert 'class="stage zero"' in page  # a ¥0 stage card


async def test_the_wallet_shows_the_stages_and_no_balance(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await _line(conn, m)
        await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY)
        await to_review(conn, line, MON + timedelta(1))
        cur = await conn.execute("select id from ios")
        row = await cur.fetchone()
        assert row
        io_id = row[0]
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get("/wallet")).text
    stages = ("確保中", "確認中", "支払済み", "返金済み")
    at = [page.index(w) for w in stages]
    assert at == sorted(at) and "利用可能額" not in page
    assert "返金額は確認後" in page and f'href="/ios/{io_id}"' in page


async def test_an_unmeasured_review_day_reads_confirmed_after_review_once(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line = await _line(conn, m)
        await pay_passed_days(conn, TOKYO + timedelta(hours=24, minutes=5), stripe=PAY)
        await to_review(conn, line, MON + timedelta(1))
        row = await (await conn.execute("select id from ios")).fetchone()
        assert row
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    page = (await ui_at.get(f"/inbox/{row[0]}")).text
    assert "<dd>確認後に確定</dd>" in page and "<dd>確認中</dd>" not in page
