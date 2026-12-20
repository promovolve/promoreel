"""The operator's side of the deal page (/op/ios/{id}), and what the two sides see of a cancel."""

import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from psycopg_pool import AsyncConnectionPool

from promoreel.ios import accept, io_lines
from promoreel.settlement import cancel_from, cancelled
from fake_stripe import PAY, FakeStripe
from test_account_routes import login
from test_inbox_routes import _own_pending, _sent  # pyright: ignore[reportPrivateUsage]
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import MON, Market, market
from test_money_routes import _op  # pyright: ignore[reportPrivateUsage]
from test_settlement import TOKYO, _line  # pyright: ignore[reportPrivateUsage]

TUE = datetime(2026, 12, 1, 3, tzinfo=UTC)


async def _accepted(pool: AsyncConnectionPool, m: Market) -> tuple[UUID, UUID]:
    """An accepted 3000 yen line, MON to MON + 2, with an offer: (the IO's id, the line's id)."""
    async with pool.connection() as conn:
        line = await _line(conn, m)
        cur = await conn.execute(
            "update io_lines set offer_title = 'Half off' where id = %s returning io_id", (line,)
        )
        row = await cur.fetchone()
    assert row
    return row[0], line


async def _pending(pool: AsyncConnectionPool, m: Market) -> str:
    return await _sent(pool, m)


async def _draft(pool: AsyncConnectionPool, m: Market) -> str:
    return await _sent(pool, m, send=False)


async def test_the_operator_sees_both_sides(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, _ = await _accepted(pool, m)
    await _op(pool, ui_at)
    r = await ui_at.get(f"/op/ios/{io_id}")
    page = r.text
    assert r.status_code == 200
    assert "Till amount" in page and "Coupon days" in page
    assert page.count('id="money-advertiser"') == 1 and page.count('id="money-owner"') == 1
    assert "Withdraw" not in page and 'action="/inbox/' not in page
    assert (
        "No. 2026-0001" in page and "<title>2026-0001" not in page
    )  # the number under the name, not the title


async def test_a_pending_io_has_no_decision_panel_for_the_operator(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    pending = await _pending(pool, m)
    await _op(pool, ui_at)
    page = (await ui_at.get(f"/op/ios/{pending}")).text
    assert 'aria-label="Decision"' not in page and "Waiting for the owner&#39;s answer" in page


async def test_a_draft_is_not_found_for_the_operator(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    draft = await _draft(pool, m)
    await _op(pool, ui_at)
    assert (await ui_at.get(f"/op/ios/{draft}")).status_code == 404
    assert (await ui_at.get(f"/op/ios/{UUID(int=0)}")).status_code == 404


async def test_only_the_operator_opens_the_operator_view(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, _ = await _accepted(pool, m)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.get(f"/op/ios/{io_id}")).status_code in (403, 404)


async def test_the_owner_view_is_unchanged(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, _ = await _accepted(pool, m)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/inbox/{io_id}")).text
    assert "Till amount" not in page and 'id="money-advertiser"' not in page
    assert page.count('id="money"') == 1 and "Coupon days" in page


async def test_both_sides_see_the_cancel_reason(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    op = await _user(pool, "op@example.com")
    async with pool.connection() as conn:
        await cancel_from(
            conn, line, first=MON + timedelta(1), pct=100, reason="Store closed",
            by=op, at=TOKYO, stripe=PAY
        )  # fmt: skip
    for who, url in (("b@example.com", f"/ios/{io_id}"), ("r@example.com", f"/inbox/{io_id}")):
        ui_at.cookies.clear()
        await login(pool, ui_at, await _user(pool, who))
        page = (await ui_at.get(url)).text
        assert "Cancelled by the operator from 12/8 (reason: Store closed)" in page


async def test_a_cancel_without_a_stored_reason_says_no_reason(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    async with pool.connection() as conn:
        await conn.execute(
            "update io_lines set cancelled_from = %s where id = %s",
            (MON + timedelta(1), line),
        )
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get(f"/ios/{io_id}")).text
    assert "Cancelled by the operator from 12/8." in page and "reason: )" not in page


async def _days(pool: AsyncConnectionPool) -> list[tuple[object, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute("select day, status, refund from io_days order by day")
        return await cur.fetchall()


CANCEL = {"first": "2026-12-08", "pct": "50", "reason": "Closed"}


async def test_the_confirm_shows_the_yen_each_side_ends_up_with(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, fake: FakeStripe
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    await _op(pool, ui_at)
    page = (await ui_at.get(f"/op/ios/{io_id}")).text
    assert 'popovertarget="cancel-' in page and "Cancel this line<" in page and "<label" in page
    assert 'min="2026-12-01"' in page and 'max="2026-12-09"' in page
    r = await ui_at.post(f"/op/ios/{io_id}/lines/{line}/cancel/confirm", data=CANCEL)
    assert r.status_code == 200
    # 12/8 and 12/9, ¥1,000 a day at 20 %: half back, the rest less its fee to the owner
    for want in ("2 days", "¥1,000", "¥800", "¥200", "Foods", "Mart", "Closed"):
        assert want in r.text
    assert f'action="/op/ios/{io_id}/lines/{line}/cancel"' in r.text
    async with pool.connection() as conn:
        cur = await conn.execute("select cancelled_from from io_lines where id = %s", (line,))
        assert await cur.fetchone() == (None,)  # the confirm changed nothing
    assert "refunds.create" not in fake.names()  # and refunded nothing


async def test_confirm_then_done_names_the_io_and_amounts(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, fake: FakeStripe
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    await _op(pool, ui_at)
    r = await ui_at.post(f"/op/ios/{io_id}/lines/{line}/cancel", data=CANCEL)
    assert r.headers["location"] == f"/op/ios/{io_id}?done=line:{line}"
    page = (await ui_at.get(r.headers["location"])).text
    assert "2026-0001" in page and "¥1,000" in page and 'role="status"' in page
    assert "Cancelled Home on 2026-0001 from 12/8." in page
    assert "Cancel this line<" not in page
    assert fake.names().count("refunds.create") == 2  # refunded once the cancel committed


async def test_a_second_confirm_lands_on_the_done_notice(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, fake: FakeStripe
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    await _op(pool, ui_at)
    url = f"/op/ios/{io_id}/lines/{line}/cancel"
    first = await ui_at.post(url, data=CANCEL)
    after = await _days(pool), list(fake.calls)
    second = await ui_at.post(url, data=CANCEL)
    assert first.status_code == second.status_code == 303
    assert first.headers["location"] == second.headers["location"]
    assert (await _days(pool), fake.calls) == after


async def test_a_refusal_keeps_the_inputs_next_to_the_panel(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    await _op(pool, ui_at)
    r = await ui_at.post(
        f"/op/ios/{io_id}/lines/{line}/cancel/confirm",
        data={"first": "2026-11-30", "pct": "50", "reason": "Closed"},
    )
    assert r.status_code == 400 and 'value="50"' in r.text and "Closed" in r.text
    assert 'class="decide-panel" data-open' in r.text and "today or a later day" in r.text
    r = await ui_at.post(f"/op/ios/{io_id}/lines/{line}/cancel", data={**CANCEL, "pct": "half"})
    assert r.status_code == 400 and "Enter a date and a whole percentage." in r.text


async def test_an_own_line_cancels_without_yen(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from promoreel import accounts  # noqa: PLC0415

    io_id = await _own_pending(pool, 3)
    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h
        await accept(conn, h.id, UUID(io_id), {"price": "¥250"}, TUE, stripe=PAY)
        [ln] = await io_lines(conn, UUID(io_id))
    await _op(pool, ui_at)
    page = (await ui_at.get(f"/op/ios/{io_id}")).text
    assert '<input type="hidden" name="pct" value="100">' in page
    assert "Back to the advertiser (%)" not in page
    data = {**CANCEL, "first": str(MON)}
    r = await ui_at.post(f"/op/ios/{io_id}/lines/{ln.id}/cancel/confirm", data=data)
    assert r.status_code == 200 and "¥" not in r.text
    assert "Cancel House screen · All day on 2026-0001 from 12/7." in r.text
    r = await ui_at.post(f"/op/ios/{io_id}/lines/{ln.id}/cancel", data=data)
    assert r.status_code == 303
    page = (await ui_at.get(r.headers["location"])).text
    notice = re.search(r'role="status">(.*?)</p>', page)
    assert notice and notice[1] == "Cancelled House screen on 2026-0001 from 12/7."
    async with pool.connection() as conn:
        cur = await conn.execute("select status from bookings where id = %s", (ln.booking_id,))
        assert await cur.fetchone() != ("active",)


async def test_a_done_line_of_another_io_shows_nothing(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    other = await _pending(pool, m)  # first: the accepted line fills the slot
    io_id, line = await _accepted(pool, m)
    await _op(pool, ui_at)
    await ui_at.post(f"/op/ios/{io_id}/lines/{line}/cancel", data=CANCEL)
    assert 'role="status"' not in (await ui_at.get(f"/op/ios/{other}?done=line:{line}")).text
    assert 'role="status"' not in (await ui_at.get(f"/op/ios/{io_id}?done=line:junk")).text


async def test_an_ended_line_has_no_panel(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    m = await market(pool)
    io_id, _ = await _accepted(pool, m)
    clock[0] = TOKYO + timedelta(days=3)  # MON + 3, past the last day
    await _op(pool, ui_at)
    page = (await ui_at.get(f"/op/ios/{io_id}")).text
    assert "Cancel this line<" not in page and ">Ended<" in page


async def test_bookings_lists_deals_by_state_and_links_them(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, _ = await _accepted(pool, m)
    await _op(pool, ui_at)
    page = (await ui_at.get("/op/bookings")).text
    assert (
        "<form" not in page.split("<main")[1]
        and "<title>Insertion orders · Promoreel</title>" in page
    )
    assert f'href="/op/ios/{io_id}"' in page and "Days settled" in page
    running = page.split('id="running"')[1].split('id="ended"')[0]
    assert "2026-0001" in running and "0 / 3" in running
    assert "Nothing has ended." in page and "No line has been cancelled." in page


async def test_a_cancelled_line_stays_visible_with_its_reason(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    _, line = await _accepted(pool, m)
    op = await _user(pool, "op@example.com")
    async with pool.connection() as conn:
        await cancel_from(
            conn,
            line,
            first=MON + timedelta(1),
            pct=50,
            reason="Closed",
            by=op,
            at=TOKYO,
            stripe=PAY,
        )
    await _op(pool, ui_at)
    cancelled = (await ui_at.get("/op/bookings")).text.split('id="cancelled"')[1]
    assert "2026-0001" in cancelled and "12/8" in cancelled and "50%" in cancelled
    assert "Closed" in cancelled and "op@example.com" in cancelled


async def test_an_ended_io_moves_to_ended(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    m = await market(pool)
    await _accepted(pool, m)
    await _op(pool, ui_at)
    clock[0] = TOKYO + timedelta(days=4)
    page = (await ui_at.get("/op/bookings")).text
    assert "2026-0001" in page.split('id="ended"')[1]
    assert "2026-0001" not in page.split('id="running"')[1].split('id="ended"')[0]


async def test_a_pending_io_is_not_listed(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _pending(pool, m)
    await _op(pool, ui_at)
    page = (await ui_at.get("/op/bookings")).text
    assert "Nothing is running or coming up." in page and "Nothing has ended." in page


async def test_a_stale_tab_cannot_cancel_a_cancelled_line_again(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    io_id, line = await _accepted(pool, m)
    op = await _user(pool, "op@example.com")
    async with pool.connection() as conn:
        await cancel_from(
            conn,
            line,
            first=MON + timedelta(2),
            pct=50,
            reason="Closed",
            by=op,
            at=TOKYO,
            stripe=PAY,
        )
        before = await cancelled(conn, line)
    days = await _days(pool)
    await _op(pool, ui_at)
    url = f"/op/ios/{io_id}/lines/{line}/cancel"
    for to in (f"{url}/confirm", url):
        r = await ui_at.post(to, data=CANCEL)  # from MON + 1, before the cancel
        assert r.status_code == 400 and "already cancelled from that day" in r.text
    assert await _days(pool) == days
    async with pool.connection() as conn:
        assert await cancelled(conn, line) == before
