import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from psycopg_pool import AsyncConnectionPool

sys.path.insert(0, str(Path(__file__).parents[1] / "dev"))

from demo import TOKYO, DemoError, seed  # noqa: E402

from promoreel import accounts, dayparts  # noqa: E402
from promoreel.ios import accept, add_line, send  # noqa: E402
from promoreel.media import Media  # noqa: E402
from promoreel.payments import Stripe  # noqa: E402

from fake_stripe import FakeStripe  # noqa: E402

ORIGIN = "http://localhost:8141"
MP4 = b"\0\0\0\x18ftypisom" + bytes(100)


async def orgs(pool: AsyncConnectionPool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from orgs")
        row = await cur.fetchone()
        assert row
        return row[0]


async def test_the_seed_without_a_key_leaves_the_paid_campaign_a_draft(
    pool: AsyncConnectionPool, tmp_path: Path
):
    now = datetime.now(UTC)
    async with pool.connection() as conn:
        d = await seed(conn, Media(tmp_path, ORIGIN), MP4, ORIGIN, now, stripe=None)
        cur = await conn.execute("select status from ios where id = %s", (d.io_id,))
        assert await cur.fetchall() == [("draft",)]
        cur = await conn.execute("select count(*) from ios where status <> 'draft'")
        assert await cur.fetchone() == (0,)
        today = now.astimezone(TOKYO).date()
        house = await accounts.house(conn)
        assert house
        # the house books its own slot and accepts it
        line = await add_line(
            conn, house.id, d.slots["House screen"], d.version_id, "day",
            today + timedelta(1), 3, None, False, None,
        )  # fmt: skip
        hio = await send(
            conn, house.id, line.io_id, "House test", "", "", {"price": "¥198"}, None, stripe=None
        )
        assert (await accept(conn, house.id, hio.id, {}, None, stripe=None)).status == "accepted"
        assert set(d.links) == {"operator", "Demo Foods", "Demo Drug", "Demo Kiosk"}
        door = {k.name: k for k in await dayparts.live(conn, d.slots["Door"])}
        assert {n: (k.color, k.positions, k.price_day) for n, k in door.items()} == {
            "Rush": ("#f2994a", 2, 5000), "Day": ("#6fa8dc", 6, 1500),
            "Night": ("#674ea7", 6, 800),
        }  # fmt: skip
        w = await dayparts.week(conn, d.slots["Door"])
        names = {c: n for n, k in door.items() for c, dp in w.items() if dp == k.id}
        assert len(names) == 5 * 17 + 9
        assert [names.get((0, h), "") for h in (5, 6, 9, 17, 19, 23)] == [
            "", "Rush", "Day", "Rush", "Night", "",
        ]  # fmt: skip
        assert [names.get((5, h), "") for h in (10, 11, 19, 20)] == ["", "Day", "Day", ""]
        for other in ("Front counter", "House screen"):
            assert [k.name for k in await dayparts.live(conn, d.slots[other])] == ["All day"]


async def test_a_key_without_a_demo_account_seeds_only_own_ios(
    pool: AsyncConnectionPool, tmp_path: Path, fake: FakeStripe, capsys: pytest.CaptureFixture[str]
):
    async with pool.connection() as conn:
        d = await seed(
            conn, Media(tmp_path, ORIGIN), MP4, ORIGIN, datetime.now(UTC),
            stripe=Stripe(fake, ORIGIN),
        )  # fmt: skip
        cur = await conn.execute("select count(*) from ios where status <> 'draft'")
        assert await cur.fetchone() == (0,)
    assert d.io_number == "" and fake.calls == []
    assert "PROMOREEL_DEMO_STRIPE_ACCOUNT" in capsys.readouterr().out


async def test_a_key_and_a_demo_account_hold_and_charge_the_paid_ios(
    pool: AsyncConnectionPool, tmp_path: Path, fake: FakeStripe
):
    fake.ready = True
    async with pool.connection() as conn:
        d = await seed(
            conn, Media(tmp_path, ORIGIN), MP4, ORIGIN, datetime.now(UTC),
            stripe=Stripe(fake, ORIGIN), account="acct_demo",
        )  # fmt: skip
        cur = await conn.execute("select account, charges, payouts from owner_accounts")
        assert await cur.fetchall() == [("acct_demo", True, True)]
        cur = await conn.execute("select card_brand, last4, payment_method from advertiser_cards")
        [(brand, last4, pm)] = await cur.fetchall()
        assert (brand, last4) == ("visa", "4242") and pm
        cur = await conn.execute(
            "select status, payment_intent is not null, application_fee is not null from ios"
            " where id in (%s, %s) order by number",
            (d.io_id, d.live_io_id),
        )
        assert await cur.fetchall() == [("accepted", True, True)] * 2
    assert fake.names().count("payment_intents.capture") == 2
    assert "accounts.update" in fake.names()  # manual payouts


async def test_seeding_twice_is_refused_and_writes_nothing(
    pool: AsyncConnectionPool, tmp_path: Path
):
    async with pool.connection() as conn:
        await seed(conn, Media(tmp_path, ORIGIN), MP4, ORIGIN, datetime.now(UTC), stripe=None)
    n = await orgs(pool)
    async with pool.connection() as conn:
        with pytest.raises(DemoError, match="Already seeded: Demo Foods exists."):
            await seed(conn, Media(tmp_path, ORIGIN), MP4, ORIGIN, datetime.now(UTC), stripe=None)
    assert await orgs(pool) == n


async def test_the_seed_refuses_a_file_that_is_not_an_mp4(
    pool: AsyncConnectionPool, tmp_path: Path
):
    async with pool.connection() as conn:
        with pytest.raises(DemoError):
            await seed(
                conn, Media(tmp_path, ORIGIN), b"GIF89a" * 10, ORIGIN, datetime.now(UTC),
                stripe=None,
            )  # fmt: skip
    assert await orgs(pool) == 0
    assert not (tmp_path / "assets").exists()


async def test_the_seed_sets_up_a_fresh_installation(
    db_url: str, bare_schema: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """On a database nobody set up, the demo runs in yen, in Tokyo: no page sends anyone to
    /setup."""
    from promoreel import install  # noqa: PLC0415
    from promoreel.db import migrate, open_pool  # noqa: PLC0415

    monkeypatch.setattr(install, "CURRENCY", "")
    p = await open_pool(db_url, schema=bare_schema)
    try:
        await migrate(p)
        async with p.connection() as conn:
            await seed(conn, Media(tmp_path, ORIGIN), MP4, ORIGIN, datetime.now(UTC), stripe=None)
            cur = await conn.execute("select currency, timezone from install")
            assert await cur.fetchall() == [("JPY", "Asia/Tokyo")]
    finally:
        await p.close()
    assert install.CURRENCY == "JPY"
