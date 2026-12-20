import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from ohra import ActorSystem
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, sites
from promoreel.app import create_app
from promoreel.media import Media
from promoreel.site_map import PutAll, PutSlot, SiteMap, hosts_now, site_map
from test_ios import market
from test_sites import NOW


async def until(check: Callable[[], bool], timeout: float = 5) -> None:
    async def wait() -> None:
        while not check():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout)


async def ticked(pool: AsyncConnectionPool) -> UUID:
    """A slot that plays on the test site localhost:8799."""
    m = await market(pool)
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by is not None
        b = await sites.add(conn, m.owner.id, "http://localhost:8799", by, NOW)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {b.id}, by, NOW)
    return m.slot.id


async def test_without_a_cluster_the_map_is_local() -> None:
    book, s, other = SiteMap(), uuid4(), uuid4()
    system = ActorSystem(site_map(book), "t")
    try:
        assert book.hosts(s) is None and not book.loaded
        system.tell(PutSlot(str(s), "example.com localhost:8799", 3))
        system.tell(PutAll({str(other): "example.org", str(s): "stale.example"}, 2))
        await until(lambda: book.loaded)
        assert book.hosts(s) == {"example.com", "localhost:8799"}  # the higher version stays
        assert book.hosts(other) == {"example.org"}
        assert book.hosts(uuid4()) == frozenset()
        system.tell(PutSlot(str(s), "older.example", 2))
        system.tell(PutSlot(str(s), "", 4))
        await until(lambda: book.hosts(s) == frozenset())
        system.tell(PutSlot(str(s), "older.example", 3))
        system.tell(PutSlot(str(other), "", 5))
        await until(lambda: book.hosts(other) == frozenset())
        assert book.hosts(s) == frozenset()
    finally:
        system.terminate()
        await system.when_terminated()


async def test_hosts_and_version_are_read_together(pool: AsyncConnectionPool) -> None:
    slot = await ticked(pool)
    async with pool.connection() as conn:
        before, hosts = await sites.hosts_at(conn, None)
        assert hosts[slot] == {"localhost:8799"} and before > 0
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by is not None
        org = await (
            await conn.execute("select org_id from slots where id = %s", (slot,))
        ).fetchone()
        assert org is not None
        await sites.set_slot_sites(conn, org[0], slot, set(), by, NOW)
        after, hosts = await sites.hosts_at(conn, None)
        assert after > before and hosts[slot] == frozenset()  # an emptied web slot is there


async def test_before_loading_hosts_now_reads_the_database(pool: AsyncConnectionPool) -> None:
    slot = await ticked(pool)
    async with pool.connection() as conn:
        state = SimpleNamespace(site_map=SiteMap())
        assert await hosts_now(state, conn, slot) == {"localhost:8799"}
        state.site_map.load({})  # loaded, and the map knows nothing of the slot
        assert await hosts_now(state, conn, slot) == frozenset()


async def test_the_app_fills_the_map_on_startup(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot = await ticked(pool)
    app = create_app(db_url, Media(tmp_path / "media", "http://promoreel.test"), schema=schema)
    async with app.router.lifespan_context(app):
        book: SiteMap = app.state.site_map
        await until(lambda: book.loaded)
        assert book.hosts(slot) == {"localhost:8799"}
