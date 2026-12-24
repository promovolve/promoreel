import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import AsyncConnectionPool

from psycopg import AsyncConnection

from promoreel import accounts
from promoreel.accounts import Org
from promoreel.bookings import BookingError, ads_today, book
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.integrations import (
    RUNNING,
    IntegrationError,
    authenticate_integration,
    create_integration,
    org_integration,
    rotate_key,
    stop_old_key,
    set_scan_page,
    turn_off_integration,
    turn_on_integration,
)
from promoreel.scans import scan, with_short_links
from promoreel.slots import Terms, create_org_slot
from exports import make_export, vast
from test_scans import ORIGIN, a_screen, code_of, qr_creative, qr_of

TERMS = Terms("Checkout", "Asia/Tokyo", 1, 5000, None, None)
PAGE = "https://mart.example/scan"


async def test_owner_key_authenticates(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        r, key = await create_integration(conn, "Maruetsu", "https://shop.example/scan")
        assert r.name == "Maruetsu" and r.scan_page == "https://shop.example/scan"
        assert await authenticate_integration(conn, key) == r
        assert await authenticate_integration(conn, key + "x") is None
        cur = await conn.execute("select key_hash from integrations")
        row = await cur.fetchone()
        assert row and key not in row[0]


async def test_the_scan_page_is_https_except_on_a_local_network(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        for page in (
            "javascript:alert(1)", "", "https://shop.example/scan#top", "https://",
            "http://shop.example/scan", "http://8.8.8.8/scan", "http://localhost.evil.example/",
            "https://shop.example/a b", "https://shop.example/\x00", "https://[bad/",
        ):  # fmt: skip
            with pytest.raises(IntegrationError):
                await create_integration(conn, "Maruetsu", page)
        for page in (
            "http://localhost:8142/scan", "http://127.0.0.1/s", "http://[::1]:8142/s",
            "http://192.168.1.20:8142/scan",  # a phone on the developer's own network
        ):  # fmt: skip
            await create_integration(conn, "Maruetsu", page)
        with pytest.raises(IntegrationError):
            await create_integration(conn, "  ", "https://shop.example/scan")


async def _org(conn: AsyncConnection, kind: str = "owner", approve: bool = True) -> Org:
    u = await accounts.sign_up(
        conn,
        email="o@example.com",
        display_name="O",
        org_name="Mart",
        side=kind,  # pyright: ignore
    )
    m = await accounts.membership(conn, u.id)
    assert m
    if not approve:
        return m[0]
    op = await accounts.make_operator(conn, "op@example.com")
    return await accounts.approve_org(conn, m[0].id, by=op)


async def _book_on(
    conn: AsyncConnection, tmp: Path, slot: UUID, days_from_today: int
) -> tuple[UUID, dict[str, Any]]:
    """A one-day QR booking from the slot's own today; returns the screen and that day's ad."""
    cur = await conn.execute(
        "select (now() at time zone timezone)::date from slots where id = %s", (slot,)
    )
    row = await cur.fetchone()
    assert row
    day = row[0] + timedelta(days=days_from_today)
    overlay, tag = make_export(tmp, qr_creative(), vast_xml=vast(click="https://advertiser.example/"))
    cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
    await book(conn, slot, cr.sha256, day, day)
    return await a_screen(conn, slot), (await ads_today(conn, slot, day))[0]


async def _scan(conn: AsyncConnection, screen: UUID, ad: dict[str, Any]) -> str | None:
    served = await with_short_links(conn, ad, ORIGIN, screen)
    return await scan(conn, code_of(qr_of(served)["click"]["url"]))


async def test_turning_the_integration_on_gives_the_slots_the_owner(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        a = await create_org_slot(conn, org, TERMS)
        b = await create_org_slot(conn, org, TERMS)
        r, key = await turn_on_integration(conn, org, PAGE)
        cur = await conn.execute(
            "select id, integration_id from slots where org_id = %s", (org.id,)
        )
        assert {(i, rid) for i, rid in await cur.fetchall()} == {(a.id, r.id), (b.id, r.id)}
        assert await org_integration(conn, org.id) == r
        assert await authenticate_integration(conn, key) == r
        assert (await create_org_slot(conn, org, TERMS)).integration_id == r.id


async def test_refused_while_a_booking_runs(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        s = await create_org_slot(conn, org, TERMS)
        await _book_on(conn, tmp_path, s.id, 0)
        with pytest.raises(IntegrationError) as e:
            await turn_on_integration(conn, org, PAGE)
        assert str(e.value) == RUNNING
        cur = await conn.execute("select integration_id from slots where id = %s", (s.id,))
        assert await cur.fetchone() == (None,)
        assert await org_integration(conn, org.id) is None
        cur = await conn.execute("select count(*) from integrations")
        assert await cur.fetchone() == (0,)


async def test_a_finished_booking_does_not_refuse(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        s = await create_org_slot(conn, org, TERMS)
        await _book_on(conn, tmp_path, s.id, -1)
        r, _ = await turn_on_integration(conn, org, PAGE)
        assert r.scan_page == PAGE


async def test_a_running_slots_scans_keep_their_destination(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        s = await create_org_slot(conn, org, TERMS)
        screen, ad = await _book_on(conn, tmp_path, s.id, 0)
        with pytest.raises(IntegrationError):
            await turn_on_integration(conn, org, PAGE)
        assert await _scan(conn, screen, ad) == "https://advertiser.example/"


async def test_after_turning_on_scans_go_to_the_scan_page(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        s = await create_org_slot(conn, org, TERMS)
        await _book_on(conn, tmp_path, s.id, -1)
        await turn_on_integration(conn, org, PAGE)
        screen, ad = await _book_on(conn, tmp_path, s.id, 0)
        location = await _scan(conn, screen, ad)
        assert location and location.startswith(f"{PAGE}?scan=")


async def test_once_only(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        await turn_on_integration(conn, org, PAGE)
        with pytest.raises(IntegrationError, match="The integration is already on."):
            await turn_on_integration(conn, org, PAGE)


async def test_only_an_active_owner_turns_it_on(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _org(conn, approve=False)
        with pytest.raises(IntegrationError, match="Only an active owner"):
            await turn_on_integration(conn, org, PAGE)


async def test_rotate_key(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        r, old = await turn_on_integration(conn, org, PAGE)
        new = await rotate_key(conn, r.id)
        assert await authenticate_integration(conn, new) == r
        assert await authenticate_integration(conn, old) == r  # for a day, to change it over
        on = await org_integration(conn, org.id)
        assert on and on.old_key_until
        left = on.old_key_until - datetime.now(UTC)
        assert timedelta(hours=23) < left <= timedelta(hours=24, minutes=1)
        lost, new = new, await rotate_key(conn, r.id)  # the new key was lost before its use
        assert await authenticate_integration(conn, old) == r  # still the one in use
        assert await authenticate_integration(conn, lost) is None
        assert await authenticate_integration(conn, new) == r
        same = await org_integration(conn, org.id)
        assert same and same.old_key_until == on.old_key_until
        await conn.execute("update integrations set old_key_until = now() - interval '1 second'")
        assert await authenticate_integration(conn, old) is None
        on = await org_integration(conn, org.id)
        assert on and on.old_key_until is None
        newer = await rotate_key(conn, r.id)
        await stop_old_key(conn, r.id)  # it leaked
        assert await authenticate_integration(conn, new) is None
        assert await authenticate_integration(conn, newer) == r
        with pytest.raises(IntegrationError, match="No such owner."):
            await rotate_key(conn, org.id)


async def test_set_scan_page_checks_it(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _org(conn)
        r, key = await turn_on_integration(conn, org, PAGE)
        with pytest.raises(IntegrationError):
            await set_scan_page(conn, r.id, "ftp://x")
        await set_scan_page(conn, r.id, "https://mart.example/s2")
        got = await authenticate_integration(conn, key)
        assert got and got.scan_page == "https://mart.example/s2"
        with pytest.raises(IntegrationError, match="No such owner."):
            await set_scan_page(conn, org.id, PAGE)


async def test_running_means_the_slots_own_today(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        await conn.execute("set local timezone = 'Etc/GMT-14'")  # the DB's day is 26 h ahead
        org = await _org(conn)
        s = await create_org_slot(conn, org, Terms("Dock", "Etc/GMT+12", 1, 5000, None, None))
        await _book_on(conn, tmp_path, s.id, 0)  # ends on the slot's today, the DB's yesterday
        with pytest.raises(IntegrationError) as e:
            await turn_on_integration(conn, org, PAGE)
        assert str(e.value) == RUNNING


async def test_a_booking_that_starts_during_turn_on_sees_the_owner(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    """book waits for turn-on's lock and reads the committed integration_id. A survey with no offer
    is refused only in an owner's slot, so the refusal proves book saw the owner."""
    async with pool.connection() as setup:
        org = await _org(setup)
        s = await create_org_slot(setup, org, TERMS)
        await _book_on(setup, tmp_path, s.id, -1)  # finished: turn-on is allowed
        overlay, tag = make_export(
            tmp_path, qr_creative(), vast_xml=vast(click="https://b.example/")
        )
        cr = await ingest(setup, Media(tmp_path / "media", ORIGIN), overlay, tag)
    async with pool.connection() as one, pool.connection() as two:
        await turn_on_integration(one, org, PAGE)  # holds its locks, uncommitted
        cur = await two.execute("select (now() at time zone timezone)::date from slots limit 1")
        row = await cur.fetchone()
        assert row
        task = asyncio.create_task(book(two, s.id, cr.sha256, row[0], row[0], survey=True))
        done, _ = await asyncio.wait({task}, timeout=0.3)
        assert not done  # blocked behind turn-on
        await one.commit()
        with pytest.raises(BookingError, match="needs an offer"):
            await asyncio.wait_for(task, 5)


async def test_turning_it_off_and_on_again(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    now = datetime.now(UTC)
    async with pool.connection() as conn:
        org = await _org(conn)
        s = await create_org_slot(conn, org, TERMS)
        on, old = await turn_on_integration(conn, org, PAGE)
        rotated = await rotate_key(conn, on.id)
        await turn_off_integration(conn, org, now)
        assert await org_integration(conn, org.id) is None
        assert await authenticate_integration(conn, old) is None
        assert await authenticate_integration(conn, rotated) is None
        cur = await conn.execute("select integration_id from slots where id = %s", (s.id,))
        assert await cur.fetchone() == (None,)
        with pytest.raises(IntegrationError, match="already off"):
            await turn_off_integration(conn, org, now)
        r, new = await turn_on_integration(conn, org, PAGE)
        assert await authenticate_integration(conn, new) == r
        await _book_on(conn, tmp_path, s.id, 0)
        with pytest.raises(IntegrationError, match="bookings running"):
            await turn_off_integration(conn, org, now)
