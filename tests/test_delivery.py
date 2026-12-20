from pathlib import Path
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts
from promoreel.ads import create_ad
from promoreel.delivery import ScreenHour, bought_hours, measure, purge, rollup
from promoreel.ios import accept, add_line, io_lines, send
from promoreel.plays import record_upload
from promoreel.screens import Screen, remove
from helpers import paired, plays_on
from helpers import as_screen, paint
from test_ios import AT, _sent, make_slot, market  # pyright: ignore[reportPrivateUsage]
from test_plays import IP, ev
from fake_stripe import PAY

S1, S2, S3 = uuid4(), uuid4(), uuid4()


def test_delivery_is_on_air_times_plays_per_loop():
    m = measure(
        [ScreenHour(S1, 17, 3600, 25, 20, 0, 20), ScreenHour(S1, 18, 2880, 25, 20, 0, 20)],
        [17, 18],
        1,
    )
    assert (m.bought_s, m.on_air_s) == (7200, 6480)
    assert m.delivered == Fraction(72, 100) and m.refund_pct == 28 and not m.pays


def test_a_file_error_credits_the_refund_but_never_pays_alone():
    m = measure(
        [ScreenHour(S1, 17, 3600, 25, 20, 5, 20), ScreenHour(S1, 18, 2880, 25, 20, 5, 20)],
        [17, 18],
        1,
    )
    assert m.credited == Fraction(90, 100) and m.refund_pct == 10 and not m.pays
    full = measure([ScreenHour(S1, 17, 3600, 10, 8, 2, 8)], [17], 1)
    assert full.credited == 1 and full.refund_pct == 0 and not full.pays


def test_95_percent_pays():
    assert measure([ScreenHour(S1, 17, 3420, 1, 1, 0, 1)], [17], 1).pays
    assert not measure([ScreenHour(S1, 17, 3419, 1, 1, 0, 1)], [17], 1).pays


def test_one_of_five_screens_delivers_a_fifth():
    rows = [ScreenHour(S1, h, 3600, 10, 10, 0, 10) for h in range(10)]
    m = measure(rows, list(range(10)), 5)
    assert m.delivered == Fraction(1, 5) and m.screens_delivered == 1


def test_each_hour_uses_the_bought_number_with_the_most_air():
    rows = [
        ScreenHour(S1, 9, 3600, 5, 5, 0, 5),
        ScreenHour(S2, 9, 3600, 5, 5, 0, 5),
        ScreenHour(S3, 9, 1800, 5, 0, 0, 0),
    ]
    m = measure(rows, [9], 2)
    assert m.delivered == 1 and m.loops == 10


def test_a_replacement_screen_counts():
    m = measure(
        [ScreenHour(S1, 9, 3600, 5, 5, 0, 5), ScreenHour(S2, 10, 3600, 5, 5, 0, 5)], [9, 10], 1
    )
    assert m.delivered == 1 and m.screens_delivered == 1


def test_no_finished_loop_counts_a_complete_play():
    assert measure([ScreenHour(S1, 9, 3600, 0, 0, 0, 1)], [9], 1).delivered == 1
    assert measure([ScreenHour(S1, 9, 3600, 0, 0, 0, 0)], [9], 1).delivered == 0


def test_nothing_to_measure_pays():
    assert measure([], [], 2).pays


def test_bought_hours_start_after_acceptance():
    at = datetime(2026, 12, 7, 3, 30, tzinfo=UTC)  # 12:30 in Tokyo
    assert bought_hours(date(2026, 12, 7), "Asia/Tokyo", [11, 12, 13, 14], at) == [13, 14]


def test_bought_hours_skip_an_hour_daylight_saving_removes():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    assert 2 not in bought_hours(date(2026, 3, 8), "America/New_York", [1, 2, 3], at)


# --- rollup: a line's day from what its screens stored ---------------------------------------

DAY = date(2026, 12, 7)  # a Monday
UP = datetime(2026, 12, 7, 15, tzinfo=UTC)  # 8 Dec 00:00 in Tokyo, when the screen uploads
TOKYO = ZoneInfo("Asia/Tokyo")


def local(day: date, h: int, m: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TOKYO)


def aired(start: datetime, seconds: int, up: datetime = UP) -> list[dict[str, Any]]:
    """Own-content progress signals that put [start, start + seconds) on air."""
    play, ages = uuid4(), [*range(5, seconds - 1, 5), seconds - 1]
    return [
        ev(play, "progress", (up - start).total_seconds() - s, None, position=float(5 * (i + 1)))
        for i, s in enumerate(ages)
    ]


def looped(
    booking: UUID, start: datetime, n: int, played: int, every: int = 144, up: datetime = UP
) -> list[dict[str, Any]]:
    """`n` finished loops from `start`, `every` s apart; the first `played` play the ad to its
    end."""
    out: list[dict[str, Any]] = []
    for i in range(n):
        t, loop = (up - start).total_seconds() - i * every, str(uuid4())
        out.append({"event": "loop_start", "loop": loop, "age": t})
        if i < played:
            p = uuid4()
            out += [
                ev(p, "impression", t - 1, booking, loop=loop),
                ev(p, "complete", t - 16, booking),
            ]
        out.append({"event": "loop_end", "loop": loop, "age": t - every + 1})
    return out


def cuelay_loop(
    booking: UUID, start: datetime, until: datetime, length: float, load: float = 0.2
) -> tuple[list[dict[str, Any]], datetime]:
    """Back-to-back plays of a `length`-s ad from `start`, each mounted as the last ends, until one
    mounts at `until` or later, uploaded at UP; returns the events and when the last ended. It
    mirrors Cuelay's `src/player/cuelay-video.ts` (branch feat/play-events): `progressAt` starts
    at mount (line 271) and the 100-ms tick (line 296) raises `progress` with the position once
    PROGRESS_MS (line 55) has passed since it, while playing (lines 291-293); playing starts
    `load` s after mount. At the end `finish()` raises a last `progress` at the end position if
    it moved, then `complete` (lines 203-204)."""
    out: list[dict[str, Any]] = []
    mount = start
    while mount < until:
        play, began = uuid4(), mount + timedelta(seconds=load)
        done, k = began + timedelta(seconds=length), 1
        position = -1.0
        while (t := mount + timedelta(seconds=5 * k)) < done:
            position = (t - began).total_seconds()
            out.append(ev(play, "progress", (UP - t).total_seconds(), booking, position=position))
            k += 1
        if length > position:
            out.append(ev(play, "progress", (UP - done).total_seconds(), booking, position=length))
        out.append(ev(play, "complete", (UP - done).total_seconds(), booking))
        mount = done
    return out, mount


async def evening(pool: AsyncConnectionPool) -> tuple[UUID, UUID, Screen]:
    """A line accepted on 1 Dec for DAY's Evening (17-18, Noon at 12), one screen bought;
    returns the line, its booking and the screen."""
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        screen, _ = await paired(conn, m.slot.id, "Till")
        kinds = await paint(
            conn, m.slot.id, {(0, 12): "Noon", (0, 17): "Evening", (0, 18): "Evening"}
        )
        io = await _sent(conn, m, [("day", DAY, 1)], daypart=kinds["Evening"])
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=PAY)
        line = (await io_lines(conn, io.id))[0]
        assert line.booking_id and line.screens == 1
        return line.id, line.booking_id, screen


async def day_row(conn: AsyncConnection, line: UUID) -> tuple[Any, ...] | None:
    cur = await conn.execute(
        "select bought_s, on_air_s, loops, plays, file_missed, delivered_pct, refund_pct,"
        " screens_delivered from delivery_days where line_id = %s and day = %s",
        (line, DAY),
    )
    return await cur.fetchone()


async def hour_rows(conn: AsyncConnection, line: UUID) -> list[tuple[Any, ...]]:
    cur = await conn.execute(
        "select hour, on_air_s, loops, plays, file_missed from delivery_hours"
        " where line_id = %s and day = %s order by hour, screen_id",
        (line, DAY),
    )
    return await cur.fetchall()


async def test_rollup_reads_air_loops_and_plays(pool: AsyncConnectionPool) -> None:
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        events = aired(local(DAY, 17), 6480) + looped(booking, local(DAY, 17), 50, 40)
        got = await record_upload(conn, screen, IP, UP, events)
        assert (got.accepted, got.rejected) == (len(events), {})
        m = await rollup(conn, line, DAY)
        assert (m.bought_s, m.on_air_s, m.loops, m.plays) == (7200, 6480, 50, 40)
        assert m.delivered == Fraction(72, 100) and not m.pays
        assert await day_row(conn, line) == (7200, 6480, 50, 40, 0, 72, 28, 0)
        assert await hour_rows(conn, line) == [(17, 3600, 25, 25, 0), (18, 2880, 25, 15, 0)]


async def test_an_unfinished_loop_counts_for_no_ad(pool: AsyncConnectionPool) -> None:
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        cut, p = str(uuid4()), uuid4()
        t = (UP - local(DAY, 17, 30)).total_seconds()
        events = [
            *aired(local(DAY, 17), 7200),
            {"event": "loop_start", "loop": cut, "age": t},  # cut off: never ends
            ev(p, "impression", t - 1, booking, loop=cut),
            ev(p, "complete", t - 16, booking),
            *looped(booking, local(DAY, 17, 40), 1, 0),
        ]
        await record_upload(conn, screen, IP, UP, events)
        m = await rollup(conn, line, DAY)
        assert (m.on_air_s, m.loops, m.plays) == (7200, 1, 0)
        assert m.delivered == 0 and m.refund_pct == 100


async def test_a_file_error_loop_is_credited_once(pool: AsyncConnectionPool) -> None:
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        events = aired(local(DAY, 17), 7200)
        loops = [str(uuid4()) for _ in range(4)]
        for i, loop in enumerate(loops):
            t = (UP - local(DAY, 17, 10 * i)).total_seconds()
            events.append({"event": "loop_start", "loop": loop, "age": t})
            a, b = uuid4(), uuid4()
            first, second = [("complete", "complete"), ("complete", None), ("file", "file"),
                             ("file", "complete")][i]  # fmt: skip
            for play, how, at in ((a, first, t - 1), (b, second, t - 30)):
                if how:
                    events.append(ev(play, "impression", at, booking, loop=loop))
                    events.append(
                        ev(play, "complete", at - 15, booking)
                        if how == "complete"
                        else ev(play, "error", at - 2, booking, reason="file")
                    )
            events.append({"event": "loop_end", "loop": loop, "age": t - 599})
        await record_upload(conn, screen, IP, UP, events)
        m = await rollup(conn, line, DAY)
        # two complete plays in loop 0 count once; loop 2's two file errors are one miss; loop 3
        # recovered from its file error, so it's a play, not a miss
        assert (m.loops, m.plays, m.file_missed) == (4, 3, 1)
        assert m.delivered == Fraction(3, 4) and m.credited == 1 and m.refund_pct == 0
        assert await day_row(conn, line) == (7200, 7200, 4, 3, 1, 75, 0, 1)


async def test_a_kind_counts_only_its_painted_hours(pool: AsyncConnectionPool) -> None:
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        events = [
            *aired(local(DAY, 12), 3600),  # Noon: another kind
            *aired(local(DAY, 15), 3600),  # own content
            *aired(local(DAY, 17), 3600),
            *looped(booking, local(DAY, 17), 25, 25),
        ]
        await record_upload(conn, screen, IP, UP, events)
        m = await rollup(conn, line, DAY)
        assert (m.bought_s, m.on_air_s, m.loops, m.plays) == (7200, 3600, 25, 25)
        assert m.delivered == Fraction(1, 2)
        assert [h for h, *_ in await hour_rows(conn, line)] == [17]


async def test_a_sold_day_keeps_its_hours_after_a_template_edit(
    pool: AsyncConnectionPool,
) -> None:
    line, _, screen = await evening(pool)
    async with pool.connection() as conn:
        cur = await conn.execute("select slot_id from io_lines where id = %s", (line,))
        row = await cur.fetchone()
        assert row
        slot = row[0]
        await paint(conn, slot, {(0, 9): "Evening"})  # the template moves Evening to 9
        await record_upload(conn, screen, IP, UP, [*aired(local(DAY, 17), 3600)])
        m = await rollup(conn, line, DAY)
        assert (m.bought_s, m.on_air_s) == (7200, 3600)
        assert [h for h, *_ in await hour_rows(conn, line)] == [17]


async def test_hours_before_acceptance_are_not_measured(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    today, up = date(2026, 12, 1), datetime(2026, 12, 1, 15, tzinfo=UTC)
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        assert house
        slot = await make_slot(conn, house, "House screen")  # All day, every hour
        await as_screen(conn, slot.id)
        screen, _ = await paired(conn, slot.id, "Till")
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative)"
            " select %s, creative from ad_versions where id = %s returning id",
            ((await create_ad(conn, house.id)).id, m.version),
        )
        row = await cur.fetchone()
        assert row
        draft = await add_line(conn, house.id, slot.id, row[0], "day", today, 1, None, False, AT)
        io = await send(
            conn, house.id, draft.io_id, "Test", "", "", {"price": "¥1"}, AT, stripe=PAY
        )
        await accept(
            conn, house.id, io.id, {}, AT + timedelta(minutes=30), stripe=PAY
        )  # 12:30 in Tokyo
        line = (await io_lines(conn, io.id))[0]
        assert line.booking_id
        events = aired(local(today, 11), 3 * 3600, up) + looped(
            line.booking_id, local(today, 11), 75, 75, up=up
        )
        await record_upload(conn, screen, IP, up, events)
        got = await rollup(conn, line.id, today)
        assert (got.bought_s, got.on_air_s, got.loops, got.plays) == (11 * 3600, 3600, 25, 25)


async def test_rollup_again_replaces_its_rows(pool: AsyncConnectionPool) -> None:
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        first = aired(local(DAY, 17), 3600) + looped(booking, local(DAY, 17), 25, 25)
        await record_upload(conn, screen, IP, UP, first)
        await rollup(conn, line, DAY)
        assert await day_row(conn, line) == (7200, 3600, 25, 25, 0, 50, 50, 0)
        up = UP + timedelta(hours=1)
        late = aired(local(DAY, 18), 3600, up) + looped(booking, local(DAY, 18), 25, 25, up=up)
        await record_upload(conn, screen, IP, up, late)
        m = await rollup(conn, line, DAY)
        assert m.pays
        assert await day_row(conn, line) == (7200, 7200, 50, 50, 0, 100, 0, 1)
        assert await hour_rows(conn, line) == [(17, 3600, 25, 25, 0), (18, 3600, 25, 25, 0)]
        cur = await conn.execute("select count(*) from delivery_days where line_id = %s", (line,))
        assert await cur.fetchone() == (1,)


async def counts(conn: AsyncConnection) -> tuple[int, int, int, int]:
    cur = await conn.execute(
        "select (select count(*) from plays), (select count(*) from play_loops),"
        " (select count(*) from delivery_days), (select count(*) from screen_air)"
    )
    row = await cur.fetchone()
    assert row
    return row


async def settle(conn: AsyncConnection, line: UUID, at: datetime, status: str = "paid") -> None:
    await conn.execute(
        "update io_days set status = %s, decided_at = %s where line_id = %s and day = %s",
        (status, at, line, DAY),
    )


async def a_played_day(pool: AsyncConnectionPool) -> tuple[UUID, Screen]:
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        events = aired(local(DAY, 17), 3600) + looped(booking, local(DAY, 17), 5, 5)
        await record_upload(conn, screen, IP, UP, events)
        await rollup(conn, line, DAY)
        c = await counts(conn)
        assert c[0] > 0 and c[1] == 5 and c[2:] == (1, 1)
    return line, screen


async def test_plays_go_90_days_after_their_day_settles(pool: AsyncConnectionPool) -> None:
    line, _ = await a_played_day(pool)
    async with pool.connection() as conn:
        await settle(conn, line, UP)
        before = await counts(conn)
        assert await purge(conn, UP + timedelta(days=89)) == 0
        assert await counts(conn) == before
        assert await purge(conn, UP + timedelta(days=91)) == before[0] + before[1]
        assert (await counts(conn))[:2] == (0, 0)


async def test_a_day_under_review_keeps_its_plays(pool: AsyncConnectionPool) -> None:
    line, _ = await a_played_day(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "update io_days set review_at = %s where line_id = %s and day = %s", (UP, line, DAY)
        )
        before = await counts(conn)
        assert await purge(conn, UP + timedelta(days=400)) == 0
        assert await counts(conn) == before


async def test_totals_survive_a_purge(pool: AsyncConnectionPool) -> None:
    line, screen = await a_played_day(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "insert into play_rejects (screen_id, day, reason, n) values (%s, %s, 'old', 2)",
            (screen.id, DAY),
        )
        await settle(conn, line, UP)
        assert await purge(conn, UP + timedelta(days=91)) > 0
        assert await counts(conn) == (0, 0, 1, 1)
        cur = await conn.execute("select count(*) from delivery_hours where line_id = %s", (line,))
        assert await cur.fetchone() == (1,)
        cur = await conn.execute("select count(*) from play_rejects")
        assert await cur.fetchone() == (1,)


async def test_old_refused_addresses_go(pool: AsyncConnectionPool) -> None:
    _, screen = await a_played_day(pool)
    async with pool.connection() as conn:
        for ip, last in (("198.51.100.1", UP - timedelta(days=100)), ("198.51.100.2", UP)):
            await conn.execute(
                "insert into screen_refused (screen_id, ip, last_at, tries)"
                " values (%s, %s, %s, 1)",
                (screen.id, ip, last),
            )
        await purge(conn, UP + timedelta(days=1))
        cur = await conn.execute("select host(ip) from screen_refused")
        assert await cur.fetchall() == [("198.51.100.2",)]


async def test_a_web_slots_plays_go_too(pool: AsyncConnectionPool) -> None:
    line, booking, _ = await evening(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "insert into plays (id, booking_id, day, hour, started_at, last_at, received_at)"
            " values (%s, %s, %s, 17, %s, %s, %s)",
            (uuid4(), booking, DAY, UP, UP, UP),
        )
        await settle(conn, line, UP)
        assert await purge(conn, UP + timedelta(days=89)) == 0
        assert await purge(conn, UP + timedelta(days=91)) == 1


async def test_a_day_never_sold_goes_90_days_after_the_day(pool: AsyncConnectionPool) -> None:
    line, _ = await a_played_day(pool)
    async with pool.connection() as conn:
        await conn.execute("delete from io_days where line_id = %s", (line,))
        assert await purge(conn, UP + timedelta(days=80)) == 0
        assert await purge(conn, UP + timedelta(days=92)) > 0


async def test_a_waiting_line_keeps_the_slots_plays_for_the_day(pool: AsyncConnectionPool) -> None:
    line, _ = await a_played_day(pool)
    async with pool.connection() as conn:
        cur = await conn.execute(
            "insert into io_lines (io_id, slot_id, version_id, kind, count, first_day, last_day,"
            " amount, booking_id, daypart_id, screens)"
            " select io_id, slot_id, version_id, kind, count, first_day, last_day, amount,"
            " booking_id, daypart_id, screens from io_lines where id = %s returning id",
            (line,),
        )
        row = await cur.fetchone()
        assert row
        await conn.execute(
            "insert into io_days (line_id, day, amount, fee) values (%s, %s, 1, 0)", (row[0], DAY)
        )
        await settle(conn, line, UP)
        before = await counts(conn)
        assert await purge(conn, UP + timedelta(days=200)) == 0
        assert await counts(conn) == before


async def test_back_to_back_ads_at_cuelays_cadence_are_on_air(pool: AsyncConnectionPool) -> None:
    """The final review's C2: 12-s ads for 17:00, then 14-s ads for 18:00, as a screen sends them,
    are on air for the whole bought time."""
    line, booking, screen = await evening(pool)
    async with pool.connection() as conn:
        twelve, then = cuelay_loop(booking, local(DAY, 17), local(DAY, 18), 12)
        fourteen, _ = cuelay_loop(booking, then, local(DAY, 19), 14)
        got = await record_upload(conn, screen, IP, UP, twelve + fourteen)
        assert set(got.rejected) <= {"outside_hours"}  # the last ad runs past 19:00
        m = await rollup(conn, line, DAY)
        on_air = {h: s for h, s, *_ in await hour_rows(conn, line)}
        assert on_air[17] >= 0.99 * 3600 and on_air[18] >= 0.99 * 3600, on_air
        assert m.on_air_s >= 0.99 * m.bought_s


async def test_rollup_counts_the_bought_screens_and_only_this_lines_plays(
    pool: AsyncConnectionPool,
) -> None:
    """Two screens bought and three paired; one removed after 17:30 and replaced for 18:00; a play
    stored against another screen's loop; another booking's play in a loop of this slot."""
    m = await market(pool)
    async with pool.connection() as conn:
        await as_screen(conn, m.slot.id)
        a, _ = await paired(conn, m.slot.id, "Till")
        b, _ = await paired(conn, m.slot.id, "Till")
        kinds = await paint(conn, m.slot.id, {(0, 17): "Evening", (0, 18): "Evening"})
        io = await _sent(conn, m, [("day", DAY, 1)] * 2, daypart=kinds["Evening"])
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, AT, stripe=PAY)
        mine, other = await io_lines(conn, io.id)
        assert mine.screens == 2 and mine.booking_id and other.booking_id
        booking = mine.booking_id
        # a third, never bought
        c, _ = await paired(conn, m.slot.id, "Till")
        on_c = looped(booking, local(DAY, 17), 10, 9)  # its last loop has no play of its own
        await record_upload(conn, c, IP, UP, aired(local(DAY, 17), 3600) + on_c)
        await record_upload(
            conn, b, IP, UP, aired(local(DAY, 17), 1800) + looped(booking, local(DAY, 17), 5, 5)
        )
        stray_loop = [e["loop"] for e in on_c if e["event"] == "loop_start"][-1]
        t, own, p, q = (UP - local(DAY, 17, 40)).total_seconds(), str(uuid4()), uuid4(), uuid4()
        events = [
            *aired(local(DAY, 17), 7200),
            *looped(booking, local(DAY, 17), 10, 10),
            *looped(booking, local(DAY, 18), 10, 10),
            # c's loop, played here on a: not a play of c's loop
            ev(p, "impression", t, booking, loop=stray_loop),
            ev(p, "complete", t - 15, booking),
            # a loop of a where only the other booking plays
            {"event": "loop_start", "loop": own, "age": t - 100},
            ev(q, "impression", t - 101, other.booking_id, loop=own),
            ev(q, "complete", t - 116, other.booking_id),
            {"event": "loop_end", "loop": own, "age": t - 243},
        ]
        got = await record_upload(conn, a, IP, UP, events)
        assert got.rejected == {}
        await remove(conn, m.slot.id, b.id)
        # b's replacement
        d, _ = await paired(conn, m.slot.id, "Till")
        await record_upload(
            conn, d, IP, UP, aired(local(DAY, 18), 3600) + looped(booking, local(DAY, 18), 10, 10)
        )
        got_m = await rollup(conn, mine.id, DAY)
        # 17:00 counts a and c (b had half the air), 18:00 a and d: never three screens' air
        assert (got_m.bought_s, got_m.on_air_s) == (14400, 14400)
        # a's 11 loops with 10 plays, c's 10 with 9, a's and d's 10 with 10 at 18:00
        assert (got_m.loops, got_m.plays) == (41, 39)
        assert got_m.delivered == Fraction(39, 41) and got_m.screens_delivered == 2


async def test_refused_sites_are_written_once_per_batch(pool: AsyncConnectionPool) -> None:
    from promoreel.sites import record_refused

    m = await market(pool)
    later = AT + timedelta(hours=1)
    rows = [(m.slot.id, "https://one.example", later + timedelta(seconds=i)) for i in range(30)]
    rows += [(m.slot.id, f"https://s{i}.example", AT + timedelta(minutes=i)) for i in range(25)]
    async with pool.connection() as conn:
        await record_refused(conn, rows)
        cur = await conn.execute(
            "select count(*), max(tries) filter (where origin = 'https://one.example')"
            " from slot_site_refused where slot_id = %s",
            (m.slot.id,),
        )
        assert await cur.fetchone() == (20, 30)


async def test_only_the_slots_verified_site_counts(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_app import ORIGIN, booked, booking_of, client
    from promoreel.media import Media

    media = Media(tmp_path / "media", ORIGIN)
    slot = (await booked(pool, tmp_path, media))[0]
    b = await booking_of(pool, slot)  # plays on example.com
    await plays_on(pool, slot, "localhost:8799")  # a test site: plays, never counts
    good, bad = uuid4(), uuid4()
    async with client(db_url, schema, media) as http:
        seen = await http.post(f"/v/{b}", headers={"Origin": "https://www.example.com"})
        assert seen.headers["access-control-allow-origin"] == "*"
        assert (
            await http.post(
                f"/p/{b}/{good}/impression", headers={"Origin": "https://www.example.com"}
            )
        ).status_code == 204
        for origin in ("https://other.example", "http://localhost:8799", "null", None):
            h = {} if origin is None else {"Origin": origin}
            assert (await http.post(f"/v/{b}", headers=h)).status_code == 204
            assert (await http.post(f"/p/{b}/{bad}/impression", headers=h)).status_code == 204
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from views")
        assert await cur.fetchone() == (1,)
        cur = await conn.execute("select id from plays")
        assert await cur.fetchall() == [(good,)]
