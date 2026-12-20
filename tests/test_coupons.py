from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel.coupons import record_uses
from promoreel.integrations import Integration
from promoreel.scans import claim
from test_scans import member_slot, scan_id, scanned_at

PAGE = "https://shop.example/scan"


async def coupon(conn: AsyncConnection, tmp: Path, member: str = "m-1") -> tuple[Integration, str]:
    """An owner's member scan, claimed: the owner and the coupon's code."""
    rid, screen, ad = await member_slot(conn, tmp)
    c = await claim(conn, rid, scan_id(await scanned_at(conn, ad, screen)), member)
    assert c.coupon
    return Integration(rid, "Maruetsu", PAGE), c.coupon.code


def use(code: object, at: object = None, **more: Any) -> dict[str, Any]:
    return {"code": code, "at": at or datetime.now(UTC).isoformat(), **more}


async def stored(conn: AsyncConnection, code: str) -> tuple[Any, ...] | None:
    cur = await conn.execute(
        "select used_at, used_amount from scans where coupon_code = %s", (code,)
    )
    return await cur.fetchone()


async def test_a_use_counts_once(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        r, code = await coupon(conn, tmp_path)
        at = datetime.now(UTC).isoformat()
        assert await record_uses(conn, r, [use(code, at, amount=480)]) == [(code, "counted")]
        low = code.lower()
        again = await record_uses(conn, r, [use(low, at, amount=480)])
        assert again == [(low, "already counted")]
        assert await record_uses(conn, r, [use(code, at, amount=500)]) == [(code, "used before")]
        row = await stored(conn, code)
        assert row and row[1] == 480
        assert row[0] == datetime.fromisoformat(at)


async def test_one_call_judges_in_order(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        r, code = await coupon(conn, tmp_path / "a")
        at = datetime.now(UTC).isoformat()
        got = await record_uses(conn, r, [use(code, at, amount=480), use(code, at, amount=500)])
        assert [result for _, result in got] == ["counted", "used before"]
        r2, code2 = await coupon(conn, tmp_path / "b", "m-2")
        spaced = f" {code2[:4]} {code2[4:].lower()} "
        assert await record_uses(conn, r2, [use(spaced)]) == [(spaced, "counted")]


async def test_unknown_expired_wrong_currency(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        r, code = await coupon(conn, tmp_path / "a")
        other, theirs = await coupon(conn, tmp_path / "b", "m-2")
        got = await record_uses(conn, r, [use(theirs), use("NOPE-AAAAAA")])
        assert [result for _, result in got] == ["unknown", "unknown"]
        assert await record_uses(conn, r, [use(code, currency="usd")]) == [
            (code, "wrong currency")
        ]
        await conn.execute(
            "update scans set coupon_until = now() - interval '1 hour' where coupon_code = %s",
            (theirs,),
        )
        assert await record_uses(conn, other, [use(theirs)]) == [(theirs, "expired")]
        assert await stored(conn, theirs) == (None, None)
        assert await record_uses(conn, r, [use(code, currency="jpy")]) == [(code, "counted")]


async def test_bad_uses(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        r, code = await coupon(conn, tmp_path)
        cur = await conn.execute("select member_at from scans where coupon_code = %s", (code,))
        row = await cur.fetchone()
        assert row
        issued: datetime = row[0]
        now = datetime.now(UTC)
        bads: list[object] = [
            [],
            "x",
            use(7),
            use("A\x00B"),
            use(code, "2026-11-18T10:00"),
            use(code, 7),
            use(code, (now + timedelta(minutes=6)).isoformat()),
            use(code, (issued - timedelta(minutes=6)).isoformat()),
            use(code, amount=-1),
            use(code, amount=480.0),
            use(code, amount=True),
            use(code, amount=10**12),
            use(code, currency=5),
        ]
        got = await record_uses(conn, r, bads)
        assert [result for _, result in got] == ["bad"] * len(bads)
        assert got[2][0] is None and got[3][0] == "A\x00B"
        assert await stored(conn, code) == (None, None)
        behind = (issued - timedelta(minutes=1)).isoformat()  # a till clock a minute behind
        assert await record_uses(conn, r, [use(code, behind)]) == [(code, "counted")]


async def test_uses_of_a_cancelled_booking_count(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        r, code = await coupon(conn, tmp_path)
        cur = await conn.execute("update bookings set status = 'cancelled' returning id")
        assert isinstance((await cur.fetchone() or [None])[0], UUID)
        assert await record_uses(conn, r, [use(code)]) == [(code, "counted")]


async def test_a_till_report_at_a_past_time(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    past = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    async with pool.connection() as conn:
        rid, screen, ad = await member_slot(conn, tmp_path)
        c = await claim(conn, rid, scan_id(await scanned_at(conn, ad, screen, past)), "m", past)
        assert c.coupon
        r, code = Integration(rid, "Maruetsu", PAGE), c.coupon.code
        day = past + timedelta(days=1)
        report = day + timedelta(hours=1)
        late = (report + timedelta(minutes=6)).isoformat()
        assert await record_uses(conn, r, [use(code, late)], report) == [(code, "bad")]
        sent: list[object] = [use(code, day.isoformat(), amount=500)]
        assert await record_uses(conn, r, sent, report) == [(code, "counted")]
        cur = await conn.execute(
            "select used_reported_at from scans where coupon_code = %s", (code,)
        )
        assert await cur.fetchone() == (report,)
