"""An advertiser's open search hears of a change to what it lists: a trigger, the listener, the
topic, this pod's open searches, the page's stream."""

import asyncio
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import pytest
from ohra import ActorSystem, ClusterSettings, Topic, batching
from ohra.remote import Address
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, sessions, venues
from promoreel.push import CHANGED, VenuesChanged, Watch, listen
from promoreel.runtime import Refs, root
from helpers import as_screen, pair_screen, serve
from test_cluster import all_up, free_port
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import _sha, market  # pyright: ignore[reportPrivateUsage]
from test_push import DAY, a_pod
from test_screen_routes import app_for, next_event
from test_venues import SHIBUYA


async def test_what_a_search_lists_is_heard_when_it_changes(
    pool: AsyncConnectionPool, db_url: str
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        venue = await venues.create(conn, m.owner.id, SHIBUYA)
        await pair_screen(conn, m.slot.id, venue.id)
        sha = await _sha(conn, m)
    heard: asyncio.Queue[None] = asyncio.Queue()

    def ignore(_: object) -> None: ...

    task = asyncio.create_task(listen(db_url, ignore, ignore, lambda: heard.put_nowait(None)))
    try:
        await asyncio.wait_for(heard.get(), 5)  # connected: something may have been missed

        async def hears(sql: str, *args: object) -> bool:
            async with pool.connection() as conn:
                await conn.execute(sql, args)  # type: ignore[arg-type]
            try:
                await asyncio.wait_for(heard.get(), 0.5)
            except TimeoutError:
                return False
            await asyncio.sleep(0.05)
            while not heard.empty():
                heard.get_nowait()
            return True

        slot = m.slot.id
        assert await hears("update venues set name = 'x' where id = %s", venue.id)
        assert await hears("update dayparts set price_month = 5 where slot_id = %s", slot)
        assert await hears("delete from timetable where slot_id = %s and hour = 3", slot)
        assert await hears("update slots set name = 'x' where id = %s", slot)
        assert await hears("update orgs set name = 'x' where id = %s", m.owner.id)
        # a screen says it is there all day long, and renews its key
        assert not await hears("update screens set last_seen = now() where slot_id = %s", slot)
        assert not await hears("update screens set token_hash = 'x' where slot_id = %s", slot)
        site = "(select id from sites where org_id = %s limit 1)"
        assert await hears(f"update sites set verified_at = null where id = {site}", m.owner.id)
        assert await hears("delete from slot_sites where slot_id = %s", m.kiosk_slot.id)
        assert await hears("insert into timetable_days (slot_id, day, hour) values (%s, %s, 1)",
                           slot, DAY)  # fmt: skip
        assert await hears("update ios set status = 'withdrawn' where false")
        assert await hears("update screens set token_hash = null where slot_id = %s", slot)
        assert await hears("update screens set token_hash = 'y' where slot_id = %s", slot)
        assert await hears("update screens set venue_id = null where slot_id = %s", slot)
        assert await hears("update screens set removed_at = now() where slot_id = %s", slot)
        async with pool.connection() as conn:
            await bookings.book(conn, slot, sha, DAY, DAY)
        await asyncio.wait_for(heard.get(), 2)
    finally:
        task.cancel()


async def test_open_searches_hear_one_change_a_second() -> None:
    async with a_pod() as (_, _pod, refs):
        q, gone = asyncio.Queue[str](), asyncio.Queue[str]()
        for s in (q, gone):
            refs.searches.tell(Watch(s.put_nowait, True))
        refs.searches.tell(Watch(gone.put_nowait, False))
        for _ in range(5):
            refs.venues.tell(Topic.Publish(VenuesChanged()))
        assert await asyncio.wait_for(q.get(), 2) == CHANGED
        assert await asyncio.wait_for(q.get(), 2) == CHANGED  # the last of the burst, later
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 1.2)
        assert gone.empty()


@pytest.mark.timeout(60)
async def test_a_venue_change_crosses_nodes() -> None:
    host, ports = "127.0.0.1", (free_port(), free_port())
    seed = Address("promoreel", host, ports[0])
    a_refs, b_refs = Refs(), Refs()
    async with AsyncExitStack() as stack:
        systems = [
            await stack.enter_async_context(
                ActorSystem(
                    root(batching(1, 1, lambda _: None), refs),
                    "promoreel",
                    address=(host, port),
                    cluster=ClusterSettings(seed_nodes=(seed,)),
                )
            )
            for refs, port in ((a_refs, ports[0]), (b_refs, ports[1]))
        ]
        await asyncio.wait_for(all_up(systems), 30)
        q = asyncio.Queue[str]()
        b_refs.searches.tell(Watch(q.put_nowait, True))

        async def crosses() -> None:  # A learns of B's topic a moment after B is up
            while q.empty():
                a_refs.venues.tell(Topic.Publish(VenuesChanged()))
                await asyncio.sleep(0.2)

        await asyncio.wait_for(crosses(), 20)
        assert q.get_nowait() == CHANGED


async def test_an_open_search_is_told_of_a_booking(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        sha = await _sha(conn, m)
    user = await _user(pool, "b@example.com")
    async with pool.connection() as conn:
        token = await sessions.create(conn, user.id)
    async with serve(app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            r = await http.get("/venues/events")
            assert r.status_code != 200  # an advertiser's page, like the search
            http.headers["Cookie"] = f"{sessions.COOKIE}={token}"
            await asyncio.sleep(1.5)  # the listener has connected, and said so
            async with http.stream("GET", "/venues/events") as s:
                assert s.headers["content-type"].startswith("text/event-stream")
                lines = s.aiter_lines()
                async with pool.connection() as conn:
                    await bookings.book(conn, m.slot.id, sha, DAY, DAY)
                assert await asyncio.wait_for(next_event(lines), 5) == "changed"
