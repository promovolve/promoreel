from datetime import timedelta

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, closing, integrations, sweep
from promoreel.closing import close_finished
from promoreel.ios import accept
from promoreel.passkeys import NewCredential, save_credential
from promoreel.payments import Stripe
from conftest import UI
from fake_stripe import FakeStripe
from helpers import pair_screen
from test_ios import AT, MON, Market, _sent, market  # pyright: ignore[reportPrivateUsage]

DAY = timedelta(days=1)


async def _close_on(conn: AsyncConnection, day: int, pay: Stripe) -> int:
    """The sweep on day `day` after leaving; it takes an idle connection."""
    await conn.commit()
    return await close_finished(conn, AT + day * DAY, stripe=pay)


async def _status(conn: AsyncConnection, org_id: object) -> str:
    cur = await conn.execute("select status from orgs where id = %s", (org_id,))
    return (await cur.fetchone() or ("",))[0]


async def _leaving(pool: AsyncConnectionPool) -> tuple[Market, str]:
    """Foods and Mart both leave at AT: each with a member who has a passkey and a session,
    Foods with a saved card and a library file, Mart with a paired screen and a QR-scan key."""
    m = await market(pool)
    async with pool.connection() as conn:
        await pair_screen(conn, m.slot.id)
        cur = await conn.execute("select integration_id from slots where id = %s", (m.slot.id,))
        row = await cur.fetchone()
        assert row
        iid = row[0]
        key = await integrations.rotate_key(conn, iid)
        await integrations.stop_old_key(conn, iid)
        await integrations.rotate_key(conn, iid)  # so `key` is the old one, still good for a day
        mart_admin = await accounts.get_user_by_email(conn, "r@example.com")
        assert mart_admin
        await accounts.request_side(conn, m.owner, "advertiser", by=mart_admin)
        await conn.execute("update slots set integration_id = null")  # the key is the org's, still
        await conn.execute("insert into assets (sha256, ext) values ('ab', 'mp4')")
        await conn.execute(
            "insert into library (org_id, sha256, ext, kind, name, width, height, size)"
            " values (%s, 'ab', 'mp4', 'video', 'a', 1, 1, 1)",
            (m.advertiser.id,),
        )
        for org in (m.advertiser, m.owner):
            members = "select user_id from org_members where org_id = %s"
            cur = await conn.execute(members, (org.id,))
            for (uid,) in await cur.fetchall():
                await save_credential(conn, uid, NewCredential(uid.bytes, b"k", 0))
                await conn.execute(
                    "insert into sessions (token_hash, user_id) values (%s, %s)", (uid.hex, uid)
                )
            await accounts.leave(conn, org.id, AT)
    return m, key


async def test_closes_after_14_days_when_nothing_is_open(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m, key = await _leaving(pool)
    async with pool.connection() as conn:
        for table in ("credentials", "sessions", "advertiser_cards", "library"):
            cur = await conn.execute(f"select count(*) from {table}")  # noqa: S608
            assert (await cur.fetchone() or (0,))[0] > 0, table  # there is something to remove
        assert await integrations.authenticate_integration(conn, key)
        assert await _close_on(conn, 13, pay) == 0
        assert await _close_on(conn, 14, pay) == 2
        assert conn.info.transaction_status == TransactionStatus.IDLE  # each org committed
        for org in (m.advertiser, m.owner):
            assert await _status(conn, org.id) == "closed"
            cur = await conn.execute(
                "select u.id, u.email, u.display_name from users u"
                " join org_members o on o.user_id = u.id where o.org_id = %s",
                (org.id,),
            )
            for uid, email, name in await cur.fetchall():
                assert (email, name) == (f"closed-{uid}@invalid", "")
        for table in ("credentials", "sessions", "passkey_links", "advertiser_cards", "library"):
            cur = await conn.execute(f"select count(*) from {table}")  # noqa: S608
            assert (await cur.fetchone()) == (0,), table
        cur = await conn.execute("select count(*) from screens where removed_at is null")
        assert (await cur.fetchone()) == (0,)
        assert await integrations.authenticate_integration(conn, key) is None
        cur = await conn.execute("select count(*) from side_requests where status = 'pending'")
        assert (await cur.fetchone()) == (0,)  # out of the operator's queue
        assert ("payment_methods.detach", {"id": "pm_foods"}) in fake.calls
        [(_, p)] = [c for c in fake.calls if c[0] == "accounts.update"]
        assert p["id"] == "acct_mart"
        assert p["settings"]["payouts"]["schedule"]["interval"] == "daily"
        assert await _close_on(conn, 15, pay) == 0
        # the email is free again
        await accounts.sign_up(
            conn, email="b@example.com", display_name="B", org_name="Foods 2", side="advertiser"
        )


async def test_waits_for_booked_days_to_be_decided(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
        for org in (m.advertiser, m.owner):
            await accounts.leave(conn, org.id, AT)
        assert await _close_on(conn, 30, pay) == 0
        await conn.execute("update io_days set status = 'paid'")
        assert await _close_on(conn, 30, pay) == 2


async def test_waits_for_an_owed_refund(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    pay = Stripe(fake, UI)
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)], stripe=pay)
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=pay)
        await conn.execute("update io_days set status = 'part', release_pct = 30")  # owed back
        await accounts.leave(conn, m.advertiser.id, AT)
        assert await _close_on(conn, 30, pay) == 0
        await conn.execute("update io_days set refund = 're_1', fee_refund = 're_2'")
        assert await _close_on(conn, 30, pay) == 1


async def test_stay_on_day_13_keeps_everything(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m, key = await _leaving(pool)
    async with pool.connection() as conn:
        await accounts.stay(conn, m.owner.id)
        assert await _close_on(conn, 14, pay) == 1  # only Foods
        assert await _status(conn, m.owner.id) == "active"
        assert await integrations.authenticate_integration(conn, key)
        assert not [c for c in fake.calls if c[0] == "accounts.update"]


async def test_a_stripe_refusal_leaves_the_org_closing(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    pay = Stripe(fake, UI)
    m, _ = await _leaving(pool)
    async with pool.connection() as conn:
        fake.down = True
        assert await _close_on(conn, 14, pay) == 0
        assert await _status(conn, m.advertiser.id) == "closing"
        cur = await conn.execute("select count(*) from credentials")
        assert (await cur.fetchone()) != (0,)
        fake.down = False
        assert await _close_on(conn, 14, pay) == 2


async def test_the_sweep_closes_them(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    m, _ = await _leaving(pool)
    await sweep.steps(pool, Stripe(fake, UI), lambda: AT + 14 * DAY)
    async with pool.connection() as conn:
        assert await _status(conn, m.advertiser.id) == "closed"


async def test_a_stay_before_the_close_lands_keeps_everything(
    pool: AsyncConnectionPool, fake: FakeStripe
) -> None:
    """The sweep listed the org as due, then its admin pressed Stay: the close does nothing."""
    m, _ = await _leaving(pool)
    async with pool.connection() as conn:
        await accounts.stay(conn, m.advertiser.id)
        await closing._close(conn, m.advertiser.id, Stripe(fake, UI))  # pyright: ignore[reportPrivateUsage]
        assert await _status(conn, m.advertiser.id) == "active"
        cur = await conn.execute("select count(*) from advertiser_cards")
        assert (await cur.fetchone()) == (1,)
    assert "payment_methods.detach" not in fake.names()


async def test_a_card_already_detached_counts(pool: AsyncConnectionPool, fake: FakeStripe) -> None:
    """Detached in a run whose transaction then rolled back: the next run closes anyway."""
    pay = Stripe(fake, UI)
    m, _ = await _leaving(pool)
    pay.forget_card("pm_foods")
    async with pool.connection() as conn:
        assert await _close_on(conn, 14, pay) == 2
