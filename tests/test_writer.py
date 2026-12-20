import asyncio
import subprocess
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from ohra import ActorSystem, StatusReply, ask_with_status
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from promoreel import writer
from promoreel.plays import Recorded, record_upload
from promoreel.screens import Screen
from promoreel.site_map import SiteMap
from promoreel.writer import (
    Upload,
    WebAnswer,
    WebEvent,
    WebGate,
    WebView,
    WriteMsg,
    delivery_writer,
)
from test_plays import AT, IP, ev, play_row, setup


async def test_one_failing_upload_does_not_fail_the_others(
    pool: AsyncConnectionPool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with pool.connection() as conn:
        bad, _ = await setup(conn, tmp_path / "a")
        good, booking = await setup(conn, tmp_path / "b")
    calls: list[str] = []

    async def failing(
        conn: AsyncConnection, screen: Screen, ip: str, at: Any, events: list[dict[str, Any]]
    ) -> Recorded:
        calls.append("bad" if screen.id == bad.id else "good")
        if screen.id == bad.id:
            raise RuntimeError("this screen's write fails")
        return await record_upload(conn, screen, ip, at, events)

    monkeypatch.setattr(writer, "record_upload", failing)
    system: ActorSystem[WriteMsg] = ActorSystem(
        delivery_writer(lambda: pool, WebGate(), SiteMap()), "t"
    )
    try:
        play = uuid4()

        async def upload(screen: Screen, events: list[dict[str, Any]]) -> Recorded:
            return await ask_with_status(
                system, lambda r: Upload(screen, IP, AT, events, r), timeout=5
            )

        # asked together, so both land in one batch and its group write fails
        got = await asyncio.gather(
            upload(good, [ev(play, "impression", 1, booking)]),
            upload(bad, [ev(uuid4(), "impression", 1, None)]),
            return_exceptions=True,
        )
    finally:
        system.terminate()
        await system.when_terminated()
    assert calls == ["good", "bad", "good", "bad"]  # the group rolled back, then one by one
    assert got[0] == Recorded(1, {})
    assert isinstance(got[1], StatusReply.ErrorMessage)
    async with pool.connection() as conn:
        row = await play_row(conn, play)
    assert row and row[1] == good.id


def test_web_events_are_dropped_above_the_limit() -> None:
    gate = WebGate(2)
    assert [gate.admit(), gate.admit(), gate.admit()] == [True, True, False]
    gate.done(1)
    assert gate.admit()
    assert not gate.admit()


async def ask_upload(
    system: ActorSystem[WriteMsg], screen: Screen, events: list[dict[str, Any]]
) -> Recorded:
    return await ask_with_status(system, lambda r: Upload(screen, IP, AT, events, r), timeout=5)


class Down:
    """A pool that can't connect: every connection attempt times out, and is counted."""

    def __init__(self) -> None:
        self.attempts = 0

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncGenerator[AsyncConnection]:
        self.attempts += 1
        raise PoolTimeout("couldn't get a connection")
        yield  # pyright: ignore[reportUnreachable]


async def test_no_connection_refuses_the_whole_batch_at_once() -> None:
    down, gate = Down(), WebGate()
    system: ActorSystem[WriteMsg] = ActorSystem(
        delivery_writer(lambda: cast(AsyncConnectionPool, down), gate, SiteMap()), "t"
    )
    try:
        screen = Screen(uuid4(), uuid4(), "Till 1")
        assert gate.admit()
        system.tell(WebView(uuid4(), AT))
        got = await asyncio.gather(
            *(ask_upload(system, screen, [ev(uuid4(), "impression", 1, None)]) for _ in range(3)),
            return_exceptions=True,
        )
    finally:
        system.terminate()
        await system.when_terminated()
    assert all(isinstance(g, StatusReply.ErrorMessage) for g in got), got
    assert down.attempts == 1  # not one more per upload
    assert gate.pending == 0  # a failed web write releases the gate too


async def test_uploads_commit_in_groups_and_are_answered_per_group(
    pool: AsyncConnectionPool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with pool.connection() as conn:
        screen, _ = await setup(conn, tmp_path)
    first_answered = asyncio.Event()
    txids: list[int] = []

    async def counting(
        conn: AsyncConnection, screen: Screen, ip: str, at: Any, events: list[dict[str, Any]]
    ) -> Recorded:
        if events[0]["n"] == 2:  # the third waits for the first's answer
            await asyncio.wait_for(first_answered.wait(), 3)
        row = await (await conn.execute("select txid_current()")).fetchone()
        assert row
        txids.append(row[0])
        return await record_upload(conn, screen, ip, at, events)

    monkeypatch.setattr(writer, "record_upload", counting)
    system: ActorSystem[WriteMsg] = ActorSystem(
        delivery_writer(lambda: pool, WebGate(), SiteMap()), "t"
    )
    try:
        asks = [
            asyncio.create_task(ask_upload(system, screen, [{"n": n}] * 1500)) for n in range(3)
        ]
        asks[0].add_done_callback(lambda _: first_answered.set())
        got = await asyncio.gather(*asks)
    finally:
        system.terminate()
        await system.when_terminated()
    assert got == [Recorded(0, {"bad": 1500})] * 3
    assert len(set(txids)) == 3  # 4,500 events: three transactions of at most 2,000


async def test_written_web_messages_release_the_gate(
    pool: AsyncConnectionPool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = WebGate()
    system: ActorSystem[WriteMsg] = ActorSystem(
        delivery_writer(lambda: pool, gate, SiteMap()), "t"
    )
    try:
        for msg in (
            WebView(uuid4(), AT),
            WebEvent(uuid4(), uuid4(), "impression", AT),
            WebAnswer(uuid4(), "c", "1", None, None),
        ):
            assert gate.admit()
            system.tell(msg)
    finally:
        system.terminate()
        await system.when_terminated()
    assert gate.pending == 0

    async def failing(*_: Any) -> None:
        raise RuntimeError("the write fails")

    monkeypatch.setattr(writer, "record_web", failing)
    system = ActorSystem(delivery_writer(lambda: pool, gate, SiteMap()), "t")
    try:
        assert gate.admit()
        system.tell(WebEvent(uuid4(), uuid4(), "impression", AT))
    finally:
        system.terminate()
        await system.when_terminated()
    assert gate.pending == 0


@pytest.mark.parametrize("module", ["promoreel.plays", "promoreel.writer"])
def test_the_module_imports_first(module: str) -> None:
    """Whichever a script imports first: no import cycle through push (review Minor 1)."""
    subprocess.run([sys.executable, "-c", f"import {module}"], check=True)


async def test_the_writer_reads_the_map_or_the_database(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    from test_app import ORIGIN, booked
    from helpers import plays_on
    from promoreel.media import Media

    slot = (await booked(pool, tmp_path, Media(tmp_path / "media", ORIGIN)))[0]
    await plays_on(pool, slot)  # example.com, verified
    async with pool.connection() as conn:
        cur = await conn.execute("select id from bookings where slot_id = %s", (slot,))
        [(b,)] = await cur.fetchall()
    loaded = SiteMap()
    loaded.load({str(slot): "other.example"})  # loaded, and lacks example.com
    for book, views in ((SiteMap(), 1), (loaded, 0)):  # unloaded: the database; loaded: the map
        await _view_from(pool, book, b, "https://example.com")
        async with pool.connection() as conn:
            cur = await conn.execute("select count(*) from views")
            assert await cur.fetchone() == (views,)
            await conn.execute("delete from views")


async def _view_from(pool: AsyncConnectionPool, book: SiteMap, booking: Any, origin: str) -> None:
    gate = WebGate()
    system: ActorSystem[WriteMsg] = ActorSystem(delivery_writer(lambda: pool, gate, book), "t")
    try:
        assert gate.admit()
        system.tell(WebView(booking, AT, None, origin))
    finally:
        system.terminate()
        await system.when_terminated()
