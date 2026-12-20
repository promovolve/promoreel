import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from ohra import ActorRef, Find, Receptionist, ask, batching
from ohra.testkit import ActorTestKit, TestProbe
from psycopg_pool import AsyncConnectionPool

from promoreel.bookings import book, cancel
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.push import (
    CHANGED,
    HOLDERS,
    HolderMsg,
    HoldersChanged,
    Scanned,
    SlotChanged,
    SlotMsg,
    SlotNew,
    SlotPush,
    SlotScanned,
    SlotWatch,
    Subscribe,
    listen,
    scanned_event,
    slot_entity_type,
)
from promoreel.runtime import Refs, root
from promoreel.slots import create_slot
from exports import make_export

DAY = date(2026, 11, 21)


@asynccontextmanager
async def listening(db_url: str) -> AsyncGenerator[asyncio.Queue[UUID | Scanned | None]]:
    """A running `listen` whose slot changes and scans both land in one queue, its first call
    (None: connected) already taken."""
    q: asyncio.Queue[UUID | Scanned | None] = asyncio.Queue()
    task = asyncio.create_task(listen(db_url, q.put_nowait, q.put_nowait))
    try:
        assert await asyncio.wait_for(q.get(), 5) is None
        yield q
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def a_creative(pool: AsyncConnectionPool, tmp: Path) -> tuple[UUID, str]:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout")
        overlay, tag = make_export(tmp)
        c = await ingest(conn, Media(tmp / "media", "http://promoreel.test"), overlay, tag)
    return slot.id, c.sha256


async def test_a_committed_booking_notifies(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    slot, sha = await a_creative(pool, tmp_path)
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            await book(conn, slot, sha, DAY, DAY)
        assert await asyncio.wait_for(q.get(), 2) == slot


async def test_a_rolled_back_booking_notifies_nothing(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    slot, sha = await a_creative(pool, tmp_path)
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            async with conn.transaction(force_rollback=True):
                await book(conn, slot, sha, DAY, DAY)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 0.3)


async def test_cancel_notifies(pool: AsyncConnectionPool, db_url: str, tmp_path: Path) -> None:
    slot, sha = await a_creative(pool, tmp_path)
    async with pool.connection() as conn:
        booking = await book(conn, slot, sha, DAY, DAY)
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            await cancel(conn, booking)
        assert await asyncio.wait_for(q.get(), 2) == slot


async def test_a_scan_notification_is_heard(pool: AsyncConnectionPool, db_url: str) -> None:
    slot, screen, booking = uuid4(), uuid4(), uuid4()
    ids = {"slot": str(slot), "screen": str(screen), "booking": str(booking), "age": 42.5}
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            await conn.execute("select pg_notify('promoreel_scan', %s)", (json.dumps(ids),))
        got = await asyncio.wait_for(q.get(), 2)
    assert got == Scanned(slot, screen, booking, 42.5)


async def test_a_bad_scan_payload_is_skipped(pool: AsyncConnectionPool, db_url: str) -> None:
    good: dict[str, object] = {
        "slot": str(uuid4()),
        "screen": str(uuid4()),
        "booking": str(uuid4()),
    }
    no_age = json.dumps(good)
    good["age"] = 0
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            bad = (
                "nope",
                '{"slot": "x"}',
                "[]",
                '{"slot": 1, "screen": 1, "booking": 1}',
                "[" * 5000,
                no_age,
                *(json.dumps({**good, "age": a}) for a in ("3", -1, True, None)),
            )
            for payload in (*bad, json.dumps(good)):
                await conn.execute("select pg_notify('promoreel_scan', %s)", (payload,))
        assert await asyncio.wait_for(q.get(), 2) == Scanned(
            UUID(str(good["slot"])), UUID(str(good["screen"])), UUID(str(good["booking"])), 0
        )
        assert q.empty()


@asynccontextmanager
async def a_pod(**kw: Any) -> AsyncGenerator[tuple[ActorTestKit, ActorRef[SlotMsg], Refs]]:
    """`runtime.root` under a test kit, so probes can stand in for holders."""
    async with ActorTestKit() as kit:
        refs = Refs()
        pod = kit.spawn(root(batching(1, 1, lambda _: None), refs, **kw), "pod")
        await asyncio.wait_for(refs.ready.wait(), 1)
        yield kit, pod, refs


async def subscribed(
    pod: ActorRef[SlotMsg], slot: UUID, *screens: UUID
) -> list[asyncio.Queue[str]]:
    """A stream per screen, opened one by one. The first hears one changed from the holder: the
    SlotNew answering its first watch of the slot, after which the slot's entity knows it."""
    queues: list[asyncio.Queue[str]] = []
    for screen in screens:
        q: asyncio.Queue[str] = asyncio.Queue()
        pod.tell(Subscribe(slot, screen, q.put_nowait))
        if not queues:
            assert await asyncio.wait_for(q.get(), 1) == CHANGED
        queues.append(q)
    return queues


async def test_a_change_reaches_every_screen_of_the_slot_once() -> None:
    async with a_pod() as (_, pod, refs):
        slot = uuid4()
        qa, qb = await subscribed(pod, slot, uuid4(), uuid4())
        refs.slot(slot).tell(SlotChanged())
        for q in (qa, qb):
            assert await asyncio.wait_for(q.get(), 1) == CHANGED
        for q in (qa, qb):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(q.get(), 0.2)


async def test_scanned_reaches_only_its_screen() -> None:
    async with a_pod() as (_, pod, refs):
        slot, a, b, booking = uuid4(), uuid4(), uuid4(), uuid4()
        qa, qb = await subscribed(pod, slot, a, b)
        refs.slot(slot).tell(SlotScanned(str(a), str(booking), 42.5))
        sent = 'event: scanned\ndata: {"booking": "%s", "age": 42.5}\n\n' % booking
        assert await asyncio.wait_for(qa.get(), 1) == sent == scanned_event(booking, 42.5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(qb.get(), 0.3)


async def test_changes_in_a_burst_are_coalesced() -> None:
    async with a_pod(slots=slot_entity_type(coalesce_s=0.3)) as (_, pod, refs):
        slot = uuid4()
        (qa,) = await subscribed(pod, slot, uuid4())
        for _ in range(5):
            refs.slot(slot).tell(SlotChanged())
        assert await asyncio.wait_for(qa.get(), 0.2) == CHANGED  # one now
        assert await asyncio.wait_for(qa.get(), 0.5) == CHANGED  # one trailing
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(qa.get(), 0.5)


async def test_a_restarted_entity_makes_the_holder_refresh() -> None:
    # the entity passivates between two beats, so the next beat meets a new one
    async with a_pod(slots=slot_entity_type(idle_s=0.2), beat_s=0.6) as (_, pod, _refs):
        (qa,) = await subscribed(pod, uuid4(), uuid4())
        assert await asyncio.wait_for(qa.get(), 1) == CHANGED


async def test_a_silent_holder_is_dropped() -> None:
    async with a_pod(slots=slot_entity_type(ttl_s=0.3, coalesce_s=0.01)) as (kit, _, refs):
        slot = uuid4()
        probe: TestProbe[HolderMsg] = kit.create_test_probe()
        refs.slot(slot).tell(SlotWatch(str(slot), probe.ref))
        await probe.expect_message(SlotNew(str(slot)), 1)
        refs.slot(slot).tell(SlotChanged())
        await probe.expect_message(SlotPush(str(slot), None, CHANGED), 1)
        await asyncio.sleep(0.4)
        refs.slot(slot).tell(SlotChanged())
        await probe.expect_no_message(0.3)


async def test_holders_changed_reaches_every_stream() -> None:
    async with a_pod() as (kit, pod, _):
        queues = [
            *await subscribed(pod, uuid4(), uuid4()),
            *await subscribed(pod, uuid4(), uuid4()),
        ]
        listing = await ask(Receptionist(kit.system).ref, lambda r: Find(HOLDERS, r), 1)
        (holder,) = listing.service_instances
        holder.tell(HoldersChanged())
        for q in queues:
            assert await asyncio.wait_for(q.get(), 1) == CHANGED


async def test_listen_logs_any_error_and_reconnects(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[UUID | None] = []
    again = asyncio.Event()

    def on_slot(slot: UUID | None) -> None:
        calls.append(slot)
        if len(calls) == 1:
            raise RuntimeError("a bug in a handler")
        again.set()

    task = asyncio.create_task(listen(db_url, on_slot, lambda _: None, retry_s=0.01))
    try:
        await asyncio.wait_for(again.wait(), 5)  # it came back, not died
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls == [None, None]
    assert "a bug in a handler" in caplog.text
