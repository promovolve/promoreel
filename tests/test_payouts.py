from datetime import date
from typing import Any

from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool
from stripe import APIConnectionError

from promoreel.ios import Io, accept
from promoreel.market import set_settings
from promoreel.payments import Stripe
from promoreel.settlement import decide_review, pay_out, refresh_accounts
from conftest import UI
from fake_stripe import FakeStripe
from test_earnings import to_review
from test_ios import AT, MON, Market, _sent, market  # pyright: ignore[reportPrivateUsage]
from test_settlement import _operator  # pyright: ignore[reportPrivateUsage]


async def _accepted_day(pool: AsyncConnectionPool, pay: Stripe) -> tuple[Market, Io]:
    """Mart's accepted IO of one ¥1,000 day at 20 %, waiting."""
    m = await market(pool)
    async with pool.connection() as conn:
        await set_settings(conn, 20, 72)
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=pay)
    return m, io


async def test_pay_out_keeps_back_what_waiting_days_could_refund(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m, _ = await _accepted_day(pool, pay)
    fake.available["acct_mart"] = 10_000
    async with pool.connection() as conn:
        assert await pay_out(conn, pay, AT) == 1
        cur = await conn.execute("select owner_org_id, amount, arrival from stripe_payouts")
        assert await cur.fetchall() == [(m.owner.id, 9_200, date(2026, 12, 2))]
    [p] = [p for n, p in fake.calls if n == "payouts.create"]
    assert (p["amount"], p["currency"], p["stripe_account"]) == (9_200, "jpy", "acct_mart")
    assert p["idempotency_key"] == f"promoreel-payout-{m.owner.id}-202612010300"


async def test_an_owed_refund_is_kept_back_too(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    """A day decided 30 % back whose ¥300 charge refund is still owed: it stays on the balance."""
    pay = Stripe(fake, UI)
    _, io = await _accepted_day(pool, pay)
    fake.available["acct_mart"] = 10_000
    async with pool.connection() as conn:
        cur = await conn.execute("select id from io_lines where io_id = %s", (io.id,))
        [(line,)] = await cur.fetchall()
        await to_review(conn, line, MON)
        await decide_review(conn, line, MON, refund_pct=30, by=await _operator(conn), stripe=pay)
        assert await pay_out(conn, pay, AT) == 1
    assert [p["amount"] for n, p in fake.calls if n == "payouts.create"] == [9_700]


async def test_nothing_to_pay_out_makes_no_call(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    await _accepted_day(pool, pay)
    fake.available["acct_mart"] = 800  # all of it could still go back
    async with pool.connection() as conn:
        assert await pay_out(conn, pay, AT) == 0
        cur = await conn.execute("select count(*) from stripe_payouts")
        assert await cur.fetchone() == (0,)
    assert "payouts.create" not in fake.names()


async def test_an_owner_not_ready_for_payouts_is_skipped(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m, _ = await _accepted_day(pool, pay)
    fake.available["acct_mart"] = 10_000
    async with pool.connection() as conn:
        await conn.execute(
            "update owner_accounts set payouts = false where org_id = %s", (m.owner.id,)
        )
        assert await pay_out(conn, pay, AT) == 0
    assert [p["stripe_account"] for n, p in fake.calls if n == "balance.retrieve"] == [
        "acct_kiosk"
    ]
    assert "payouts.create" not in fake.names()


async def test_an_owner_stripe_refuses_waits_and_the_others_are_paid(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    await _accepted_day(pool, pay)
    fake.available |= {"acct_mart": 10_000, "acct_kiosk": 500}
    retrieve = fake.v1.balance.retrieve
    refused: list[str] = []

    def refuse(params: dict[str, Any], options: dict[str, Any]) -> Any:
        if not refused:  # the first owner taken, whichever it is
            refused.append(options["stripe_account"])
            raise APIConnectionError("down")
        return retrieve(params, options)

    fake.v1.balance.retrieve = refuse
    async with pool.connection() as conn:
        assert await pay_out(conn, pay, AT) == 1
        cur = await conn.execute("select amount from stripe_payouts")
        paid = await cur.fetchall()
    assert paid == ([(500,)] if refused == ["acct_mart"] else [(9_200,)])


async def test_the_sweep_re_reads_accounts_not_yet_ready_and_pays_those_that_became_so(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    await _accepted_day(pool, pay)
    fake.available |= {"acct_mart": 10_000, "acct_kiosk": 0}
    async with pool.connection() as conn:
        await conn.execute("update owner_accounts set payouts = false")
        await conn.commit()
        await refresh_accounts(conn, pay)  # Stripe still says not ready
        assert conn.info.transaction_status == TransactionStatus.IDLE  # pay_out commits each
        assert await pay_out(conn, pay, AT) == 0
        fake.ready = True
        await refresh_accounts(conn, pay)
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert await pay_out(conn, pay, AT) == 1
        cur = await conn.execute("select count(*) from owner_accounts where payouts")
        assert await cur.fetchone() == (2,)
    assert [p["stripe_account"] for n, p in fake.calls if n == "payouts.create"] == ["acct_mart"]


async def test_a_suspended_owner_is_not_paid_out_until_reinstated(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m, _ = await _accepted_day(pool, pay)
    fake.available["acct_mart"] = 10_000
    async with pool.connection() as conn:
        await conn.execute("update orgs set status = 'suspended' where id = %s", (m.owner.id,))
        assert await pay_out(conn, pay, AT) == 0
        assert "payouts.create" not in fake.names()
        await conn.execute("update orgs set status = 'closing' where id = %s", (m.owner.id,))
        assert await pay_out(conn, pay, AT) == 1  # a leaving owner is paid as now
