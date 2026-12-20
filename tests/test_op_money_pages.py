import httpx
from psycopg_pool import AsyncConnectionPool

import re

from promoreel.delivery import review_days
from promoreel.settlement import pay_passed_days
from test_ios import market  # pyright: ignore
from test_money_routes import _op  # pyright: ignore[reportPrivateUsage]
from test_plays import IP  # pyright: ignore
from test_settlement import SIX, UP, _delivered, _screen  # pyright: ignore
from promoreel.plays import record_upload
from fake_stripe import PAY


async def _ja(pool: AsyncConnectionPool, http: httpx.AsyncClient, *paths: str) -> list[str]:
    await _op(pool, http)
    http.headers["Accept-Language"] = "ja"
    return [(await http.get(p)).text for p in paths]


async def test_each_money_page_does_one_job(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    review, settings = await _ja(pool, ui_at, "/op/money/review", "/op/money/settings")
    assert "配信不足の日はありません。" in review and "入金" not in review
    assert 'name="fee_pct"' in settings and 'name="topup_note"' not in settings
    assert 'name="deadline_h" type="number" min="1" max="144"' in settings  # a card hold's ~7 days
    assert 'name="fee_pct"' not in review
    subnav = re.findall(r'<nav class="subnav".*?</nav>', review, re.S)
    assert subnav and re.findall(r'href="([^"]+)"', subnav[0]) == [
        "/op/money/review", "/op/money/settings",
    ]  # fmt: skip
    assert '<a href="/op/money/review" aria-current="page"><span>お金' in review
    assert '<a href="/op/money/review" aria-current="true"><span>お金' in settings  # under お金


async def test_every_money_page_has_its_own_title_and_the_side_is_not_disabled(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    review, settings = await _ja(pool, ui_at, "/op/money/review", "/op/money/settings")
    assert "<title>配信不足の日 · Promoreel</title>" in review
    assert "配信率 = 放映時間の割合 × 最後まで再生したループの割合" in review
    assert "<title>設定 · Promoreel</title>" in settings
    assert 'aria-current="true" disabled' not in review


async def test_the_nav_marks_its_own_page_and_not_money_elsewhere(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    (page,) = await _ja(pool, ui_at, "/op/bookings")
    assert re.findall(r'<a href="([^"]+)" aria-current="page"', page) == ["/op/bookings"]


async def test_the_nav_badge_counts_what_the_review_page_lists(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, _lines, [booking], screen = await _screen(pool)
    await _op(pool, ui_at)
    ui_at.headers["Accept-Language"] = "ja"
    assert "><span>お金</span></a>" in (await ui_at.get("/op/money/review")).text
    async with pool.connection() as conn:
        await record_upload(conn, screen, IP, UP, _delivered(booking, 72))
        assert await pay_passed_days(conn, SIX, stripe=PAY) == 0
        n = len(await review_days(conn))
    page = (await ui_at.get("/op/money/review")).text
    assert n == 1 and '<span>お金</span><span class="n" aria-hidden="true">1</span>' in page
    assert page.count("/op/money/days/") == n
