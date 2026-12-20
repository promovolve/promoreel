from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel.bookings import book
from promoreel.plays import MAX_AGE_S, air_masks, record_upload, record_views, record_web
from promoreel.screens import Screen
from helpers import paired
from promoreel.slots import create_slot
from helpers import paint
from test_bookings import a_creative

AT = datetime(2026, 12, 1, 3, tzinfo=UTC)  # Tue 1 Dec 2026, 12:00 in Tokyo
DAY = date(2026, 12, 1)
IP = "203.0.113.24"


async def setup(conn: AsyncConnection, tmp: Path) -> tuple[Screen, UUID]:
    """A Tokyo venue-screen slot (one kind, all hours), a paired screen and a booking for DAY."""
    slot = await create_slot(conn, "Checkout", placement="screen")
    c = await a_creative(conn, tmp)
    booking = await book(conn, slot.id, c.sha256, DAY, DAY)
    screen, _ = await paired(conn, slot.id, "Till 1")
    return screen, booking


def ev(play: UUID, event: str, age: Any, booking: UUID | None, **more: Any) -> dict[str, Any]:
    e: dict[str, Any] = {"play": str(play), "event": event, "age": age, **more}
    if booking:
        e["booking"] = str(booking)
    return e


async def air(conn: AsyncConnection, screen: Screen) -> dict[tuple[date, int], int]:
    cur = await conn.execute(
        "select day, hour, length(replace(seconds::text, '0', '')) from screen_air"
        " where screen_id = %s",
        (screen.id,),
    )
    return {(d, h): n for d, h, n in await cur.fetchall()}


async def play_row(conn: AsyncConnection, play: UUID) -> tuple[Any, ...] | None:
    cur = await conn.execute(
        "select booking_id, screen_id, loop_id, day, hour, started_at, last_at, position,"
        " seconds, milestone, viewable, error, host(ip) from plays where id = %s",
        (play,),
    )
    return await cur.fetchone()


async def tables(conn: AsyncConnection) -> list[list[tuple[Any, ...]]]:
    """Every row this module writes, for comparing before and after."""
    out: list[list[tuple[Any, ...]]] = []
    for table in ("plays", "play_loops", "screen_air", "play_rejects"):
        cur = await conn.execute(f"select * from {table} order by 1, 2, 3")
        out.append(await cur.fetchall())
    return out


async def test_a_resent_batch_changes_nothing(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        play, loop = uuid4(), uuid4()
        batch: list[dict[str, Any]] = [
            {"event": "loop_start", "loop": str(loop), "age": 31},
            ev(play, "impression", 30, booking, loop=str(loop)),
            ev(play, "progress", 25, booking, position=5.0),
            ev(play, "view", 24, booking),
            ev(play, "progress", 20, booking, position=10.0),
            ev(play, "q50", 19, booking),
            ev(play, "error", 18, booking, reason="file"),
            ev(play, "complete", 15, booking),
            {"event": "loop_end", "loop": str(loop), "age": 14},
        ]
        first = await record_upload(conn, screen, IP, AT, batch)
        assert (first.accepted, first.rejected) == (len(batch), {})
        row, before = await play_row(conn, play), await tables(conn)
        assert row and row[7:10] == (10.0, 10, 5)
        assert row[12] == IP  # a screen play keeps the uploading screen's address
        later = [{**e, "age": e["age"] + 30} for e in batch]  # its ages have grown since
        again = await record_upload(conn, screen, IP, AT + timedelta(seconds=30), later)
        assert (again.accepted, again.rejected) == (len(batch), {})  # repeats, not faults
        assert await tables(conn) == before
        assert before[3] == []  # no play_rejects
        stale = await record_upload(conn, screen, IP, AT + timedelta(seconds=30), batch)
        assert stale.rejected == {"stuck": 2}  # same ages, so 30 s later and not moved
        after = await play_row(conn, play)
        assert after and after[7:10] == row[7:10]  # position, seconds, milestone
        assert (await tables(conn))[1:3] == before[1:3]  # loops and air
        cur = await conn.execute("select count(*) from plays")
        assert await cur.fetchone() == (1,)


async def test_time_comes_from_the_server_clock_and_age(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        play = uuid4()
        got = await record_upload(conn, screen, IP, AT, [ev(play, "impression", 3600, booking)])
        assert got.accepted == 1
        row = await play_row(conn, play)
        assert row and row[3:6] == (DAY, 11, AT - timedelta(hours=1))


async def test_overlapping_signals_never_exceed_the_hour(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        a, b = uuid4(), uuid4()
        batch: list[dict[str, Any]] = []
        for age in range(3595, -1, -5):  # every 5 s from 11:00:05 to 12:00:00
            pos = float(3600 - age)
            batch += [
                ev(a, "progress", age, booking, position=pos),
                ev(b, "progress", age, None, position=pos),
            ]
        got = await record_upload(conn, screen, IP, AT, batch)
        assert (got.accepted, got.rejected) == (len(batch), {})
        aired = await air(conn, screen)
        assert aired[DAY, 11] == 3600
        assert all(n <= 3600 for n in aired.values())


async def test_a_frozen_position_earns_nothing(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        play = uuid4()
        got = await record_upload(
            conn,
            screen,
            IP,
            AT,
            [
                ev(play, "progress", 35, booking, position=5.0),
                ev(play, "progress", 30, booking, position=5.0),  # 5 s later, not moved
            ],
        )
        assert (got.accepted, got.rejected) == (1, {"stuck": 1})
        assert await air(conn, screen) == {(DAY, 11): 6}


async def test_an_older_signal_after_a_newer_one_is_a_repeat(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        a, b = uuid4(), uuid4()
        got = await record_upload(
            conn,
            screen,
            IP,
            AT,
            [
                ev(a, "progress", 20, booking, position=10.0),
                ev(a, "progress", 25, booking, position=5.0),  # reordered in the batch
                ev(b, "progress", 20, booking, position=10.0),
            ],
        )
        assert (got.accepted, got.rejected) == (3, {})
        aired = await air(conn, screen)
        got = await record_upload(  # reordered across batches: b's older signal comes later
            conn,
            screen,
            IP,
            AT + timedelta(seconds=30),
            [ev(b, "progress", 55, booking, position=5.0)],
        )
        assert (got.accepted, got.rejected) == (1, {})
        assert await air(conn, screen) == aired == {(DAY, 11): 6}
        assert [(await play_row(conn, p) or ())[7:9] for p in (a, b)] == [(10.0, 5)] * 2


async def test_an_ad_outside_its_kind_is_rejected(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        kinds = await paint(conn, slot.id, {(1, 17): "Rush", (1, 18): "Rush"})  # Tue 17-19
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, DAY, DAY, daypart_id=kinds["Rush"])
        screen, _ = await paired(conn, slot.id, "Till")
        play = uuid4()
        batch = [ev(play, "progress", 0, booking, position=5.0)]  # 12:00
        got = await record_upload(conn, screen, IP, AT, batch)
        assert (got.accepted, got.rejected) == (0, {"outside_hours": 1})
        assert await play_row(conn, play) is None
        assert await air(conn, screen) == {}
        at_17 = AT + timedelta(hours=5)
        assert (await record_upload(conn, screen, IP, at_17, batch)).accepted == 1


async def test_a_sold_days_frozen_hours_count_after_a_template_edit(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        kinds = await paint(conn, slot.id, {(1, 17): "Rush", (1, 18): "Rush"})
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, DAY, DAY, daypart_id=kinds["Rush"])
        await paint(conn, slot.id, {(1, 9): "Rush"})  # the template moves Rush to 9
        screen, _ = await paired(conn, slot.id, "Till")
        batch = [ev(uuid4(), "progress", 0, booking, position=5.0)]
        got = await record_upload(conn, screen, IP, AT + timedelta(hours=5), batch)  # 17:00
        assert got.accepted == 1
        got = await record_upload(conn, screen, IP, AT - timedelta(hours=3), batch)  # 9:00
        assert (got.accepted, got.rejected) == (0, {"outside_hours": 1})


async def test_another_slots_booking_is_rejected(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, _ = await setup(conn, tmp_path)
        other = await create_slot(conn, "Other", placement="screen")
        c = await a_creative(conn, tmp_path)
        theirs = await book(conn, other.id, c.sha256, DAY, DAY)
        play = uuid4()
        got = await record_upload(
            conn, screen, IP, AT, [ev(play, "progress", 0, theirs, position=5.0)]
        )
        assert (got.accepted, got.rejected) == (0, {"not_booked": 1})
        assert await play_row(conn, play) is None
        assert await air(conn, screen) == {}


async def test_a_booking_not_running_that_day_is_rejected(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        got = await record_upload(
            conn, screen, IP, AT, [ev(uuid4(), "impression", 86400, booking)]
        )
        assert got.rejected == {"not_booked": 1}  # 30 Nov, before its first day
        await conn.execute("update bookings set status = 'cancelled' where id = %s", (booking,))
        got = await record_upload(conn, screen, IP, AT, [ev(uuid4(), "impression", 0, booking)])
        assert got.rejected == {"not_booked": 1}


async def test_bad_and_old_events_are_counted_not_raised(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        p = uuid4()
        batch: list[Any] = [
            "not an event",
            ev(p, "dance", 0, booking),
            {"event": "impression", "age": 0},  # no play
            ev(p, "impression", -5, booking),
            ev(p, "impression", "soon", booking),
            ev(p, "progress", 0, booking),  # no position
            ev(p, "error", 0, booking, reason="gremlins"),
            {"event": "loop_start", "age": 0, "loop": "nope"},
            ev(p, "progress", 0, booking, position=1e39),  # beyond a real
            ev(p, "progress", 0, booking, position=86400.5),  # longer than a day
            ev(p, "progress", 0, booking, position=10**400),  # beyond a float
            ev(p, "impression", 10**400, booking),
            ev(p, "impression", MAX_AGE_S + 1, booking),
        ]
        got = await record_upload(conn, screen, IP, AT, batch)
        assert (got.accepted, got.rejected) == (0, {"bad": 12, "too_old": 1})
        await record_upload(conn, screen, IP, AT, batch[:1])
        cur = await conn.execute(
            "select day, reason, n from play_rejects where screen_id = %s order by day",
            (screen.id,),
        )
        old = date(2026, 11, 24)  # the too-old event's own day: 24 Nov, 11:59:59 in Tokyo
        assert await cur.fetchall() == [(old, "too_old", 1), (DAY, "bad", 13)]


async def test_own_content_counts_toward_air(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        screen, _ = await setup(conn, tmp_path)
        play = uuid4()
        got = await record_upload(
            conn, screen, IP, AT, [ev(play, "progress", 0, None, position=5)]
        )
        assert got.accepted == 1
        assert await air(conn, screen) == {(DAY, 11): 5, (DAY, 12): 1}  # 11:59:55 to 12:00:00
        row = await play_row(conn, play)
        assert row and row[:2] == (None, screen.id)


async def test_milestones_only_rise_and_view_and_error_stick(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        play = uuid4()
        batch = [
            ev(play, "attempt", 40, booking),
            ev(play, "q75", 30, booking),
            ev(play, "view", 25, booking),
            ev(play, "q25", 20, booking),
            ev(play, "error", 10, booking, reason="playback"),
        ]
        assert (await record_upload(conn, screen, IP, AT, batch)).accepted == 5
        row = await play_row(conn, play)
        assert row and row[9:12] == (4, True, "playback")
        assert row[6] == AT - timedelta(seconds=10)  # last_at


async def test_a_loop_is_started_and_finished(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        loop, play = uuid4(), uuid4()
        batch: list[dict[str, Any]] = [
            {"event": "loop_start", "loop": str(loop), "age": 3600},
            ev(play, "impression", 3590, booking, loop=str(loop)),
            {"event": "loop_end", "loop": str(loop), "age": 3500},
        ]
        assert (await record_upload(conn, screen, IP, AT, batch)).accepted == 3
        cur = await conn.execute(
            "select screen_id, day, hour, started_at, finished from play_loops where id = %s",
            (loop,),
        )
        assert await cur.fetchone() == (screen.id, DAY, 11, AT - timedelta(hours=1), True)
        row = await play_row(conn, play)
        assert row and row[2] == loop
        other, _ = await paired(conn, screen.slot_id, "Till")
        got = await record_upload(conn, other, IP, AT, [batch[0], batch[2]])
        assert got.rejected == {"conflict": 2}  # another screen's loop


async def test_another_screen_cannot_change_a_play(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        other, _ = await paired(conn, screen.slot_id, "Till 2")
        play = uuid4()
        await record_upload(conn, screen, IP, AT, [ev(play, "impression", 0, booking)])
        row = await play_row(conn, play)
        got = await record_upload(
            conn, other, "198.51.100.7", AT, [ev(play, "complete", 0, booking)]
        )
        assert (got.accepted, got.rejected) == (0, {"conflict": 1})
        assert await play_row(conn, play) == row


async def test_a_web_event_cannot_change_a_screen_play(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        page = await create_slot(conn, "Shop page")
        c = await a_creative(conn, tmp_path)
        web_booking = await book(conn, page.id, c.sha256, DAY, DAY)
        play = uuid4()
        await record_upload(conn, screen, IP, AT, [ev(play, "impression", 0, booking)])
        row = await play_row(conn, play)
        await record_web(conn, [(web_booking, play, "complete", AT)])
        await record_web(conn, [(booking, play, "complete", AT)])
        assert await play_row(conn, play) == row


async def test_a_web_play_has_no_ip(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        page = await create_slot(conn, "Shop page")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, page.id, c.sha256, DAY, DAY)
        play = uuid4()
        await record_web(conn, [(booking, play, "impression", AT), (booking, play, "q50", AT)])
        row = await play_row(conn, play)
        assert row and (row[0], row[1], row[3], row[4], row[9], row[12]) == (
            booking,
            None,
            DAY,
            12,
            3,
            None,
        )
    async with pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "insert into plays (id, booking_id, day, hour, started_at, last_at, received_at,"
                " ip) values (%s, %s, %s, 12, now(), now(), now(), '192.0.2.1')",
                (uuid4(), booking, DAY),
            )


async def test_a_web_event_for_a_screen_slot_is_ignored(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        _, booking = await setup(conn, tmp_path)
        await record_web(
            conn,
            [
                (booking, uuid4(), "impression", AT),
                (uuid4(), uuid4(), "impression", AT),  # no such booking
            ],
        )
        cur = await conn.execute("select count(*) from plays")
        assert await cur.fetchone() == (0,)


async def test_views_are_stored_for_known_bookings(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        page = await create_slot(conn, "Shop page")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, page.id, c.sha256, DAY, DAY)
        await record_views(conn, [(booking, AT, None), (uuid4(), AT, None)])
        cur = await conn.execute("select booking_id, at from views")
        assert await cur.fetchall() == [(booking, AT)]


async def test_a_tiny_position_is_stored_as_zero(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        screen, booking = await setup(conn, tmp_path)
        play = uuid4()
        got = await record_upload(
            conn, screen, IP, AT, [ev(play, "progress", 0, booking, position=1e-50)]
        )
        assert (got.accepted, got.rejected) == (1, {})
        row = await play_row(conn, play)
        assert row and row[7] == 0.0


def test_air_masks_skip_the_hour_lost_to_daylight_saving() -> None:
    ny = ZoneInfo("America/New_York")  # 8 Mar 2026: 02:00 EST jumps to 03:00 EDT
    masks = air_masks([datetime(2026, 3, 8, 3, 0, 2, tzinfo=ny)])
    d = date(2026, 3, 8)
    assert {k: bin(m).count("1") for k, m in masks.items()} == {(d, 1): 3, (d, 3): 3}


def test_air_masks_span_an_hour_boundary() -> None:
    masks = air_masks([datetime(2026, 12, 1, 10, 0, 2, 500_000, tzinfo=ZoneInfo("Asia/Tokyo"))])
    assert {k: bin(m).count("1") for k, m in masks.items()} == {(DAY, 9): 3, (DAY, 10): 3}
    assert masks[DAY, 10] == sum(1 << (3599 - s) for s in (0, 1, 2))  # second 0 leftmost
