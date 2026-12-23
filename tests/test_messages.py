import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, messages, screens, venues
from promoreel.accounts import Org
from promoreel.messages import MessageError
from promoreel.push import CHANNEL
from helpers import pair_screen
from test_playlist import _org, _slot  # pyright: ignore[reportPrivateUsage]

AT = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
TOKYO = ZoneInfo("Asia/Tokyo")  # the slots'


async def _place(conn: AsyncConnection, org: Org, name: str) -> UUID:
    cur = await conn.execute(
        "insert into venues (org_id, name) values (%s, %s) returning id", (org.id, name)
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def _screen(conn: AsyncConnection, org: Org, venue: UUID | None = None) -> UUID:
    """A screen of the org's own new slot."""
    slot = await _slot(conn, org, f"S{uuid4().hex[:6]}", "screen")
    await pair_screen(conn, slot, venue)
    cur = await conn.execute("select id from screens where slot_id = %s", (slot,))
    row = await cur.fetchone()
    assert row
    return row[0]


async def _by(conn: AsyncConnection) -> UUID:
    return (await accounts.make_operator(conn, "op@example.com")).id


def _texts(shown: list[dict[str, Any]]) -> list[str]:
    return [m["text"] for m in shown]


async def test_the_operator_reaches_every_owner(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        one, two = await _screen(conn, a), await _screen(conn, b)
        m = await messages.send(
            conn, None, None, "danger", " Quake ", True, 60, await _by(conn), AT
        )
        for s in (one, two):
            assert await messages.for_screen(conn, s, AT) == [
                {
                    "id": str(m), "from": "operator", "kind": "danger", "text": "Quake",
                    "full": True, "seconds": 3600, "by": "", "at": f"{AT.astimezone(TOKYO):%H:%M}",
                }
            ]  # fmt: skip


async def test_an_owner_reaches_its_place_only(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        shibuya, ueno = await _place(conn, a, "Shibuya"), await _place(conn, a, "Ueno")
        here, there = await _screen(conn, a, shibuya), await _screen(conn, a, ueno)
        other = await _screen(conn, b)
        await messages.send(conn, a.id, shibuya, "danger", "Fire", True, 60, await _by(conn), AT)
        got = [_texts(await messages.for_screen(conn, s, AT)) for s in (here, there, other)]
    assert got == [["Fire"], [], []]


async def test_order(pool: AsyncConnectionPool) -> None:
    """The operator's first, then the place's, then the one for all places, however sent."""
    a = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        by, place = await _by(conn), await _place(conn, a, "Shibuya")
        screen = await _screen(conn, a, place)
        await messages.send(conn, None, None, "danger", "operator", False, 60, by, AT)
        await messages.send(conn, a.id, place, "danger", "place", False, 60, by, AT)
        await messages.send(conn, a.id, None, "danger", "all", False, 60, by, AT)
        shown = await messages.for_screen(conn, screen, AT)
    assert [(m["from"], m["text"]) for m in shown] == [
        ("operator", "operator"), ("owner", "place"), ("owner", "all"),
    ]  # fmt: skip


async def test_sending_again_replaces(pool: AsyncConnectionPool) -> None:
    a = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        by, place = await _by(conn), await _place(conn, a, "Shibuya")
        await messages.send(conn, a.id, place, "danger", "old", True, 60, by, AT)
        await messages.send(conn, a.id, None, "danger", "all", True, 60, by, AT)
        await messages.send(
            conn, a.id, place, "danger", "new", False, 60, by, AT + timedelta(seconds=1)
        )
        listed = await messages.active(conn, a.id, AT + timedelta(seconds=2))
    assert [(m.text, m.venue) for m in listed] == [("new", "Shibuya"), ("all", None)]


async def test_two_at_once_leave_one(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        by = await _by(conn)

    async def one(text: str) -> None:
        async with pool.connection() as conn:
            await messages.send(conn, None, None, "danger", text, True, 60, by, AT)

    await asyncio.gather(one("a"), one("b"))
    async with pool.connection() as conn:
        assert len(await messages.active(conn, None, AT)) == 1


async def test_it_ends_and_stops(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        by, screen = await _by(conn), await _screen(conn, a)
        await messages.send(conn, None, None, "danger", "short", True, 30, by, AT)
        assert await messages.for_screen(conn, screen, AT + HOUR / 2) == []
        assert await messages.active(conn, None, AT + HOUR / 2) == []
        ops = await messages.send(conn, None, None, "danger", "operator", True, 60, by, AT)
        own = await messages.send(conn, a.id, None, "danger", "own", True, 60, by, AT)
        for org, m in ((a.id, ops), (b.id, own), (None, own)):
            with pytest.raises(MessageError):
                await messages.stop(conn, org, m, AT)
        await messages.stop(conn, a.id, own, AT)
        assert _texts(await messages.for_screen(conn, screen, AT)) == ["operator"]
        await messages.stop(conn, None, ops, AT)
        assert await messages.for_screen(conn, screen, AT) == []


async def test_refused_input(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        by, theirs = await _by(conn), await _place(conn, b, "Theirs")
        await messages.send(conn, a.id, None, "danger", "x" * 200, True, 60, by, AT)
        for org, venue, text, minutes in (
            (a.id, None, "  ", 60), (a.id, None, "x" * 201, 60), (a.id, None, "x", 45),
            (a.id, None, "a\x00b", 60), (a.id, theirs, "x", 60), (None, theirs, "x", 60),
        ):  # fmt: skip
            with pytest.raises(MessageError):
                await messages.send(conn, org, venue, "danger", text, True, minutes, by, AT)


async def test_receipts(pool: AsyncConnectionPool) -> None:
    a = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        by = await _by(conn)
        got, silent, gone = [await _screen(conn, a) for _ in range(3)]
        await conn.execute("update screens set removed_at = now() where id = %s", (gone,))
        await conn.execute("update screens set last_seen = now() where id = %s", (got,))
        assert await messages.connected(conn, None, None) == 1
        assert await messages.connected(conn, a.id, None) == 1
        await messages.send(conn, a.id, None, "danger", "own", False, 60, by, AT)
        await messages.send(conn, None, None, "danger", "all", False, 60, by, AT)
        for _ in range(2):
            await messages.for_screen(conn, got, AT)
        (own,) = await messages.active(conn, a.id, AT)
        (ops,) = await messages.active(conn, None, AT)
    name = screens.label("Test", silent)
    assert (own.screens, own.received, own.missing) == (2, 1, [name])
    assert (ops.screens, ops.received, ops.missing) == (2, 1, [f"{a.name} · {name}"])


async def test_a_deleted_place_takes_its_message(pool: AsyncConnectionPool) -> None:
    a = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        place, screen = await _place(conn, a, "Shibuya"), await _screen(conn, a)
        await messages.send(conn, a.id, place, "danger", "Fire", True, 60, await _by(conn), AT)
        await venues.delete(conn, a.id, place)
        assert await messages.for_screen(conn, screen, AT) == []
        assert await messages.active(conn, a.id, AT) == []


async def test_reached_slots_are_told(pool: AsyncConnectionPool, db_url: str) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        by, mine = await _by(conn), await _screen(conn, a)
        await _screen(conn, b)
        cur = await conn.execute("select slot_id from screens where id = %s", (mine,))
        row = await cur.fetchone()
        assert row
        slot = str(row[0])
        await pair_screen(conn, UUID(slot))
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as lc:
        await lc.execute(f"listen {CHANNEL}")
        async with pool.connection() as conn:
            m = await messages.send(conn, a.id, None, "danger", "Fire", True, 60, by, AT)
        async with pool.connection() as conn:
            await messages.stop(conn, a.id, m, AT)
        told = [n.payload async for n in lc.notifies(timeout=1)]
    assert told == [slot, slot]  # once for each, and no other owner's


async def test_a_venue_deleted_during_a_send_is_no_deadlock(pool: AsyncConnectionPool) -> None:
    a = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        by, place = await _by(conn), await _place(conn, a, "Shibuya")
        await messages.send(conn, a.id, place, "danger", "old", True, 60, by, AT)
    async with pool.connection() as gone, pool.connection() as conn:
        await gone.execute("select 1 from venues where id = %s for update", (place,))
        sending = asyncio.create_task(
            messages.send(conn, a.id, place, "danger", "new", True, 60, by, AT)
        )
        await asyncio.sleep(0.3)  # it waits for the venue
        await venues.delete(gone, a.id, place)
        await gone.commit()
        with pytest.raises(MessageError):
            await sending


async def test_an_owner_s_is_signed_by_its_place_or_its_organisation(
    pool: AsyncConnectionPool,
) -> None:
    """Who a passer-by sees it is from: the place, or the owner's name when it is for all."""
    a = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        by, place = await _by(conn), await _place(conn, a, "Shibuya")
        screen = await _screen(conn, a, place)
        await messages.send(conn, a.id, place, "caution", "one", False, 60, by, AT)
        await messages.send(conn, a.id, None, "info", "all", False, 60, by, AT)
        got = [(m["kind"], m["by"]) for m in await messages.for_screen(conn, screen, AT)]
        assert got == [("caution", "Shibuya"), ("info", a.name)]
        assert {m.kind for m in await messages.active(conn, a.id, AT)} == {"caution", "info"}
