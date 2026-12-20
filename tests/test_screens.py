from psycopg_pool import AsyncConnectionPool
import pytest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from promoreel.screens import (
    ScreenError,
    authenticate,
    check_claim,
    OfflinePeriod,
    offline_periods,
    pair,
    paired_count,
    record_offline,
    remove,
    renew,
    Setup,
    setup_of,
    slot_screens,
)
from promoreel import venues
from promoreel.slots import create_slot
from helpers import as_screen, paired
from test_ios import market
from test_venues import SHIBUYA


async def test_a_claimed_screen_is_made_when_its_device_pairs(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        assert await paired_count(conn, slot.id) == 0
        sid = uuid4()  # given at the claim
        got = await pair(conn, slot.id, sid, "Till 1")
        assert got
        screen, token = got
        assert (screen.id, screen.slot_id, screen.name) == (sid, slot.id, "Till 1")
        assert await authenticate(conn, token) == screen
        assert await paired_count(conn, slot.id) == 1
        # the same claim collected again (its answer was lost): the same screen, a new token
        again = await pair(conn, slot.id, sid, "Till 1")
        assert again and again[0] == screen
        assert await authenticate(conn, token) is None
        assert await paired_count(conn, slot.id) == 1


async def test_a_claim_is_checked_first(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        page = await create_slot(conn, "Shop page")
        assert await authenticate(conn, "nope") is None
        with pytest.raises(ScreenError, match="No such slot"):
            await check_claim(conn, uuid4(), name="Till 1")
        with pytest.raises(ScreenError, match="Only a screen slot"):
            await check_claim(conn, page.id, name="Till 1")
        with pytest.raises(ScreenError, match="Give the screen a name."):
            await check_claim(conn, slot.id, name="  ")
        screen, _ = await paired(conn, slot.id)
        assert await check_claim(conn, slot.id, screen_id=screen.id) is None
        other = await create_slot(conn, "Other", placement="screen")
        with pytest.raises(ScreenError, match="No such screen"):
            await check_claim(conn, other.id, screen_id=screen.id)
        await remove(conn, slot.id, screen.id)
        with pytest.raises(ScreenError, match="No such screen"):
            await check_claim(conn, slot.id, screen_id=screen.id)


async def test_a_new_screen_needs_a_place_of_its_own_org(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        mine = await venues.create(conn, m.owner.id, SHIBUYA)
        theirs = await venues.create(conn, m.kiosk.id, SHIBUYA)
        with pytest.raises(ScreenError, match=venues.NO_VENUE):
            await check_claim(conn, m.slot.id, name="入口")
        with pytest.raises(ScreenError, match=venues.NO_VENUE):
            await check_claim(conn, m.slot.id, name="入口", venue_id=theirs.id)
        assert await check_claim(conn, m.slot.id, name=" 入口 ", venue_id=mine.id) == "入口"


async def test_moving_a_screen_to_a_device_asks_no_place(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        screen, _ = await paired(conn, slot.id)
        assert await check_claim(conn, slot.id, screen_id=screen.id) is None


async def test_pair_saves_the_place(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        place = await venues.create(conn, m.owner.id, SHIBUYA)
        sid = uuid4()
        assert await pair(conn, m.slot.id, sid, "入口", place.id)
        cur = await conn.execute("select venue_id from screens where id = %s", (sid,))
        assert await cur.fetchone() == (place.id,)


async def test_a_claim_for_a_slot_that_became_a_page_does_not_pair(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Till", placement="screen")
        screen, _ = await paired(conn, slot.id)
        await conn.execute("update slots set placement = 'page' where id = %s", (slot.id,))
        assert await pair(conn, slot.id, uuid4(), "Till 2") is None
        assert await pair(conn, slot.id, screen.id, None) is None


async def test_a_removed_screen_is_no_longer_paired(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        screen, token = await paired(conn, slot.id, "Till 1")
        assert [s[3] for s in await slot_screens(conn, slot.id)] == [None]  # never seen yet
        assert await authenticate(conn, token) == screen
        assert (await slot_screens(conn, slot.id))[0][3] is not None  # seen just now
        other = await create_slot(conn, "Other", placement="screen")
        assert not await remove(conn, other.id, screen.id)  # only from its own slot
        assert await remove(conn, slot.id, screen.id)
        assert not await remove(conn, slot.id, screen.id)
        assert await authenticate(conn, token) is None
        assert await slot_screens(conn, slot.id) == []
        # nor paired again, by a claim for it or the claim that made it
        assert await pair(conn, slot.id, screen.id, None) is None
        assert await pair(conn, slot.id, screen.id, "Till 1") is None


async def test_pairing_again_moves_the_screen_to_a_new_device(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        first, old = await paired(conn, slot.id, "Till 1")
        got = await pair(conn, slot.id, first.id, None)
        assert got
        screen, new = got
        assert screen == first and await authenticate(conn, new) == screen
        assert await authenticate(conn, old) is None  # the old device shows a code again
        assert await paired_count(conn, slot.id) == 1


async def day_old(conn, sid) -> None:  # type: ignore[no-untyped-def]
    await conn.execute(
        "update screens set token_at = now() - interval '25 hours' where id = %s", (sid,)
    )


async def test_a_day_old_token_is_replaced_and_works_until_the_new_one_is_used(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        screen, old = await paired(conn, slot.id, "Till 1")
        sid = screen.id
        assert await renew(conn, sid, old) is None  # not a day old yet
        await day_old(conn, sid)
        new = await renew(conn, sid, old)
        assert new and await renew(conn, sid, new) is None
        assert await authenticate(conn, old) == screen  # the reply with the new one may be lost
        assert await authenticate(conn, new) == screen
        assert await authenticate(conn, old) is None  # a copy of it stops here


async def test_a_lost_new_token_is_replaced_again(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        screen, old = await paired(conn, slot.id, "Till 1")
        sid = screen.id
        await day_old(conn, sid)
        lost = await renew(conn, sid, old)
        again = await renew(conn, sid, old)  # the device still sends the old one
        assert lost and again and again != lost
        assert await authenticate(conn, lost) is None
        assert await authenticate(conn, again) == screen
        assert await authenticate(conn, old) is None


async def test_pairing_again_ends_the_token_before_too(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        screen, old = await paired(conn, slot.id, "Till 1")
        sid = screen.id
        await day_old(conn, sid)
        assert await renew(conn, sid, old)
        await pair(conn, slot.id, sid, None)
        assert await authenticate(conn, old) is None


async def test_offline_periods_are_kept_once_and_shown_for_7_days(
    pool: AsyncConnectionPool,
) -> None:
    at = datetime(2026, 12, 7, 3, 0, tzinfo=UTC)  # noon in Tokyo
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        sid = (await paired(conn, slot.id, "Till 1"))[0].id
        a, b, old, blip = uuid4(), uuid4(), uuid4(), uuid4()
        batch = [
            OfflinePeriod(a, "saved", 7200, 3600),  # 10:00–11:00 local
            OfflinePeriod(b, "own", 3600, 1800),  # 11:00–11:30
            OfflinePeriod(old, "none", 8 * 86400 + 60, 8 * 86400),  # ended 8 days ago
            OfflinePeriod(blip, "saved", 617, 600),  # 17 seconds: a reconnect, not listed
        ]
        assert await record_offline(conn, sid, at, batch) == 4
        assert await record_offline(conn, sid, at, batch) == 0  # a resent batch is stored once
        got = await offline_periods(conn, slot.id, at)
    assert list(got) == [sid]
    assert [(s.hour, s.minute, e.hour, e.minute, k) for s, e, k in got[sid]] == [
        (11, 0, 11, 30, "own"),
        (10, 0, 11, 0, "saved"),
    ]
    assert got[sid][0][0].tzinfo is None  # in the slot's local time, as slot_screens gives
    assert all(e > at.replace(tzinfo=None) - timedelta(days=8) for _, e, _ in got[sid])


async def test_a_screen_heard_from_in_the_last_90_seconds_is_online(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        near, far, never = [(await paired(conn, slot.id, n))[0].id for n in ("A", "B", "C")]
        for sid, ago in ((near, "30 seconds"), (far, "2 minutes")):
            await conn.execute(
                "update screens set last_seen = now() - %s::interval where id = %s", (ago, sid)
            )
        online = {r[0]: r[4] for r in await slot_screens(conn, slot.id)}
    assert online == {near: True, far: False, never: False}


async def test_the_screens_tab_lists_a_screens_10_latest_offline_periods(
    pool: AsyncConnectionPool,
) -> None:
    at = datetime(2026, 12, 7, 3, 0, tzinfo=UTC)
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        sid = (await paired(conn, slot.id, "Till 1"))[0].id
        flaps = [OfflinePeriod(uuid4(), "saved", 60 * (i + 1), 60 * i) for i in range(12)]
        await record_offline(conn, sid, at, flaps)
        got = (await offline_periods(conn, slot.id, at))[sid]
    assert len(got) == 10
    assert got[0][1] == at.replace(tzinfo=None) + timedelta(hours=9)  # the newest: ends now


async def test_setup_of_counts_each_step_on_its_own(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    org = m.kiosk.id
    async with pool.connection() as conn:
        # the market's web slot, rejected: one that isn't would be setup done
        await conn.execute("update slots set status = 'rejected' where org_id = %s", (org,))
        assert await setup_of(conn, org) == Setup(False, False, False, False, False)
        await venues.create(conn, org, SHIBUYA)
        slot = await create_slot(conn, "Door", placement="screen")
        await conn.execute(
            "update slots set org_id = %s, status = 'pending' where id = %s", (org, slot.id)
        )
        s = await setup_of(conn, org)
        assert (s.venue, s.slot, s.approved, s.done) == (True, True, False, False)
        await conn.execute("update slots set status = 'active' where id = %s", (slot.id,))
        s = await setup_of(conn, org)
        assert (s.approved, s.paired, s.done) == (True, False, False)
        await paired(conn, slot.id)
        s = await setup_of(conn, org)
        assert (s.paired, s.done) == (True, True)


async def test_setup_is_done_by_a_screen_or_a_web_slot(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    org, other = m.kiosk.id, m.owner.id
    async with pool.connection() as conn:
        await conn.execute("update slots set status = 'rejected'")  # the market's web slots
        assert not (await setup_of(conn, org)).done  # as a fresh owner org
        slot = await create_slot(conn, "Door", placement="screen")
        await conn.execute("update slots set org_id = %s where id = %s", (org, slot.id))
        screen, _ = await paired(conn, slot.id)
        assert (await setup_of(conn, org)).done
        await conn.execute("update slots set status = 'ended' where id = %s", (slot.id,))
        assert not (await setup_of(conn, org)).done  # its slot ended: back to the wizard
        await conn.execute("update slots set status = 'rejected' where id = %s", (slot.id,))
        assert not (await setup_of(conn, org)).paired  # not approved: the TV says so too
        await conn.execute("update slots set status = 'pending' where id = %s", (slot.id,))
        assert (await setup_of(conn, org)).paired  # connected while its slot waits
        await conn.execute("update slots set status = 'active' where id = %s", (slot.id,))
        assert await remove(conn, slot.id, screen.id)
        s = await setup_of(conn, org)  # its last screen removed: back to the wizard
        assert (s.slot, s.approved, s.paired, s.done) == (True, True, False, False)
        # a web slot counts from the moment it's asked for, until the operator rejects it
        page = await create_slot(conn, "Top", placement="page")
        await conn.execute(
            "update slots set org_id = %s, status = 'pending' where id = %s", (other, page.id)
        )
        s = await setup_of(conn, other)
        assert (s.paired, s.web, s.done) == (False, True, True)
        await conn.execute("update slots set status = 'rejected' where id = %s", (page.id,))
        assert not (await setup_of(conn, other)).done
