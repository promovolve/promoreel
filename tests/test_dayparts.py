import asyncio
import re
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import psycopg.errors
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, dayparts, ios
from promoreel.dayparts import Daypart, DaypartError, Week, in_force, live, next_change
from promoreel.dayparts import day_hours, hours_text, running_days, week
from promoreel.ios import IoError, add_line, send
from promoreel.screens import remove
from helpers import paired
from promoreel.slots import SlotError, Terms, create_org_slot
from helpers import days_of, paint
from test_playlist import _ad, _old_org, _org  # pyright: ignore[reportPrivateUsage]
from test_push import listening
from fake_stripe import PAY

if TYPE_CHECKING:  # test_ios imports this module
    from test_ios import Market

R, D = uuid4(), uuid4()
# Mon–Fri: hours 6–8 and 17–18 are R, 9–16 are D; the rest (and the weekend) is own content.
W: Week = {(wd, h): R if h in (6, 7, 8, 17, 18) else D for wd in range(5) for h in range(6, 19)}
THU = date(2026, 12, 3)


def test_week_maths() -> None:
    d = days_of(W, THU, date(2026, 12, 6))
    assert running_days(d, R) == [THU, date(2026, 12, 4)]
    assert in_force(d, datetime(2026, 12, 3, 7, 30)) == R
    assert in_force(d, datetime(2026, 12, 3, 23)) is None
    assert next_change(d, datetime(2026, 12, 3, 7, 30)) == time(9)
    assert next_change(d, datetime(2026, 12, 3, 20)) is None
    assert next_change(d, datetime(2026, 12, 3, 16, 10)) == time(17)


def test_hours_text() -> None:
    w = {**W, **{(5, h): R for h in range(11, 20)}}
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert hours_text(w, R, days) == "Mon–Fri 6–9, 17–19; Sat 11–20"


async def test_a_new_slot_is_all_day_from_its_terms(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "r@example.com")
    async with pool.connection() as conn:
        terms = Terms("Checkout", "Asia/Tokyo", 3, 5000, None, 100000)
        s = await create_org_slot(conn, org, terms)
        [dp] = await live(conn, s.id)
        assert (dp.name, dp.positions, dp.price_day, dp.price_month) == (
            "All day", 3, 5000, 100000,
        )  # fmt: skip
        w = await week(conn, s.id)
        assert len(w) == 168 and set(w.values()) == {dp.id}


async def test_0017_makes_every_slot_all_day(
    db_url: str, bare_schema: str, tmp_path: Path
) -> None:
    from promoreel.db import migrate, open_pool

    src = Path(migrate.__code__.co_filename).parent / "migrations"
    for f in src.glob("*.sql"):
        if f.name < "0017":
            shutil.copy(f, tmp_path)
    p = await open_pool(db_url, schema=bare_schema)
    try:
        await migrate(p, tmp_path)
        org = await _old_org(p, "old@example.com")
        async with p.connection() as conn:
            ad = await _ad(conn, org)
            cur = await conn.execute(
                "select v.id, v.creative from ad_versions v where v.ad_id = %s", (ad,)
            )
            version, sha = await cur.fetchone()  # type: ignore[misc]

            async def one(sql: str, *args: object) -> UUID:
                c = await conn.execute(sql, args)
                row = await c.fetchone()
                assert row
                return row[0]

            shop = await one(
                "insert into slots (name, org_id, capacity, price_day, price_week, price_month)"
                " values ('Checkout', %s, 3, 5000, null, 100000) returning id",
                org.id,
            )
            op = await one("insert into slots (name) values ('Kiosk') returning id")
            booking = await one(
                "insert into bookings (slot_id, creative, first_day, last_day)"
                " values (%s, %s, '2026-12-07', '2026-12-08') returning id",
                shop, sha,
            )  # fmt: skip
            io = await one(
                "insert into ios (brand_id, retailer_org_id) values (%s, %s) returning id",
                org.id, org.id,
            )  # fmt: skip
            line = await one(
                "insert into io_lines (io_id, slot_id, version_id, kind, count, first_day,"
                " last_day, amount) values (%s, %s, %s, 'day', 2, '2026-12-07', '2026-12-08',"
                " 10000) returning id",
                io, shop, version,
            )  # fmt: skip
        shutil.copy(src / "0017_dayparts.sql", tmp_path)
        assert await migrate(p, tmp_path) == ["0017_dayparts.sql"]
        async with p.connection() as conn:

            async def kind(slot: UUID) -> tuple[Any, ...]:
                """The slot's one kind as 0017 made it (live() reads later columns too)."""
                cur = await conn.execute(
                    "select id, name, color, positions, price_day, price_week, price_month"
                    " from dayparts where slot_id = %s",
                    (slot,),
                )
                [row] = await cur.fetchall()
                return row

            a, b = await kind(shop), await kind(op)
            assert a[1:] == ("All day", "#6fa8dc", 3, 5000, None, 100000)
            assert (b[1], *b[3:]) == ("All day", 1, None, None, None)
            for slot, dp in ((shop, a), (op, b)):
                w = await week(conn, slot)
                assert len(w) == 168 and set(w.values()) == {dp[0]}
            cur = await conn.execute("select daypart_id from bookings where id = %s", (booking,))
            assert await cur.fetchone() == (a[0],)
            cur = await conn.execute("select daypart_id from io_lines where id = %s", (line,))
            assert await cur.fetchone() == (a[0],)
            with pytest.raises(psycopg.errors.UndefinedColumn):
                await conn.execute("select capacity from slots")
    finally:
        await p.close()


def test_parse() -> None:
    f = {"name": " Rush ", "color": "#F2994A", "positions": "２", "price_day": "5,000"}
    assert dayparts.parse(f) == dayparts.Terms("Rush", "#f2994a", 2, 5000, None, None)
    assert dayparts.parse(f | {"positions": " "}).positions is None  # held until set
    for bad, msg in (
        ({"name": ""}, "A kind needs a name."),
        ({"color": "red"}, "Not a colour."),
        ({"positions": "17"}, "Advertisers are 1 to 16."),
        ({"positions": "11", "own_every": "1"}, "Advertisers are 1 to 10."),
        ({"own_every": "5"}, "Yours plays after every 1 to 4 ads."),
        ({"price_day": ""}, "Set at least one price."),
    ):
        with pytest.raises(DaypartError, match=re.escape(msg)):
            dayparts.parse(f | bad)


RUSH = dayparts.Terms("Rush", "#f2994a", 2, 5000, None, None)
DAY = dayparts.Terms("Day", "#56ccf2", 6, 1500, None, None, 2)


def _today() -> date:
    return bookings.today_in("Asia/Tokyo", datetime.now(UTC))


def _painted(rush: UUID, day: UUID) -> Week:
    """Rush Mon–Fri 6–8, Day Mon–Fri 9–16; the rest own content."""
    return {(wd, h): rush if h < 9 else day for wd in range(5) for h in range(6, 17)}


async def _shop(conn: AsyncConnection, org: UUID, slot: UUID) -> tuple[Daypart, Daypart]:
    [all_day] = await live(conn, slot)
    rush = await dayparts.create(conn, org, slot, RUSH)
    day = await dayparts.create(conn, org, slot, DAY)
    await dayparts.save_week(conn, org, slot, _painted(rush.id, day.id))
    await dayparts.archive(conn, org, all_day.id)
    return rush, day


async def _market(pool: AsyncConnectionPool):  # noqa: ANN202
    from test_ios import market

    return await market(pool)


async def _sha(conn: AsyncConnection, version: UUID) -> str:
    cur = await conn.execute("select creative from ad_versions where id = %s", (version,))
    row = await cur.fetchone()
    assert row
    return row[0]


def _moved(w: Week, dp: UUID) -> Week:
    """`w` with Monday 6:00 of `dp` moved to 5:00."""
    return {(0, 5) if c == (0, 6) else c: v for c, v in w.items()} | {(0, 5): dp}


async def test_kinds_are_checked(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        rush, _ = await _shop(conn, org, slot)
        with pytest.raises(DaypartError, match="There is already a kind called Rush."):
            await dayparts.create(conn, org, slot, RUSH)
        for n in range(6):
            await dayparts.create(conn, org, slot, replace(DAY, name=f"K{n}"))
        with pytest.raises(DaypartError, match="A slot has at most 8 kinds."):
            await dayparts.create(conn, org, slot, replace(DAY, name="K9"))
        await dayparts.archive(conn, org, rush.id)
        again = await dayparts.create(conn, org, slot, RUSH)
        assert again.id != rush.id and again.name == "Rush"
        with pytest.raises(DaypartError, match="No such kind."):
            await dayparts.archive(conn, m.kiosk.id, again.id)  # another org's
        for dp in (await live(conn, slot))[1:]:
            await dayparts.archive(conn, org, dp.id)
        [last] = await live(conn, slot)
        with pytest.raises(DaypartError, match="A slot needs at least one kind."):
            await dayparts.archive(conn, org, last.id)


async def test_save_week_changes_a_sold_kind_but_not_its_sold_days(
    pool: AsyncConnectionPool,
) -> None:
    from test_ios import AT, MON, _sent  # pyright: ignore[reportPrivateUsage]

    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        [all_day] = await live(conn, slot)
        io = await _sent(conn, m, [("day", MON, 2)])
        await conn.execute("update ios set held = 0 where id = %s", (io.id,))
        await ios.accept(conn, org, io.id, {}, AT, stripe=PAY)
        morning = await dayparts.create(conn, org, slot, replace(RUSH, name="Morning"))
        await dayparts.save_week(
            conn, org, slot, {(wd, h): morning.id for wd in range(7) for h in (7, 8, 9)}
        )
        d = await dayparts.days(conn, slot, MON, MON + timedelta(2))
        assert set(d[MON].values()) == {all_day.id} and len(d[MON]) == 24
        assert set(d[MON + timedelta(2)]) == {7, 8, 9}
        assert set(d[MON + timedelta(2)].values()) == {morning.id}


async def test_a_sold_kind_is_locked(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        rush, day = await _shop(conn, org, slot)
        today = _today()
        b = await bookings.book(
            conn, slot, await _sha(conn, m.version), today, today + timedelta(1),
            daypart_id=rush.id,
        )  # fmt: skip
        w = await week(conn, slot)
        with pytest.raises(DaypartError, match="Rush is sold until .*: it can't be removed."):
            await dayparts.archive(conn, org, rush.id)
        down = replace(RUSH, positions=1)
        for down in (down, replace(RUSH, positions=None)):  # held is fewer too
            with pytest.raises(DaypartError, match="Rush is sold until .*: its advertisers can't"):
                await dayparts.edit(conn, org, rush.id, down)
        up = await dayparts.edit(
            conn, org, rush.id, replace(RUSH, name="Morning", positions=3, price_day=6000)
        )
        assert (up.name, up.positions, up.price_day) == ("Morning", 3, 6000)
        await dayparts.save_week(conn, org, slot, w | {(5, 12): day.id})  # Day isn't sold
        w = await week(conn, slot)
        yesterday = today - timedelta(1)
        await conn.execute(
            "update bookings set first_day = %s, last_day = %s where id = %s",
            (yesterday, yesterday, b),
        )
        await dayparts.edit(conn, org, rush.id, down)
        await dayparts.save_week(conn, org, slot, _moved(w, rush.id))
        await dayparts.save_week(conn, org, slot, w | {(0, 6): day.id})
        await dayparts.archive(conn, org, rush.id)
        assert [d.name for d in await live(conn, slot)] == ["Day"]


async def _lines(conn: AsyncConnection, *ids: UUID) -> int:
    cur = await conn.execute("select count(*) from io_lines where id = any(%s)", (list(ids),))
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_a_pending_line_locks_but_a_draft_does_not(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        rush, day = await _shop(conn, org, slot)
        first = _today() + timedelta(1)

        async def line(dp: Daypart):  # noqa: ANN202
            return await add_line(
                conn, m.advertiser.id, slot, m.version, "day", first, 7, None, False,
                daypart_id=dp.id,
            )  # fmt: skip

        sent = await line(rush)
        await send(
            conn, m.advertiser.id, sent.io_id, "Winter", "PO-1", "", {"price": "¥198"}, stripe=PAY
        )
        w = await week(conn, slot)
        with pytest.raises(DaypartError, match="it can't be removed"):
            await dayparts.archive(conn, org, rush.id)
        draft = await line(day)
        await dayparts.save_week(conn, org, slot, w | {(5, 12): day.id})
        assert await _lines(conn, draft.id) == 0
        assert await _lines(conn, sent.id) == 1
        draft = await line(day)
        await dayparts.archive(conn, org, day.id)
        assert await _lines(conn, draft.id) == 0


async def test_close_and_reopen(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        rush, _ = await _shop(conn, org, slot)
        w = await week(conn, slot)
        closed = await dayparts.set_closed(conn, org, rush.id, True)
        assert closed.closed and await week(conn, slot) == w

        async def add():  # noqa: ANN202
            first = _today() + timedelta(1)
            return await add_line(
                conn, m.advertiser.id, slot, m.version, "day", first, 7, None, False,
                daypart_id=rush.id,
            )  # fmt: skip

        with pytest.raises(IoError, match="Rush isn't on sale."):
            await add()
        assert not (await dayparts.set_closed(conn, org, rush.id, False)).closed
        assert (await add()).daypart_id == rush.id


def test_least_plays() -> None:
    """Every place sold, every item 30 s: 3600 ÷ (30 s × the loop's places)."""
    assert [dayparts.least_plays(n) for n in (1, 2, 3, 20)] == [120, 60, 40, 6]


async def test_the_owners_places_count_in_the_plays_promised(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        eight = replace(RUSH, positions=8)
        rush = await dayparts.create(conn, org, slot, eight)
        assert (rush.own_every, rush.loop, rush.least_plays) == (4, 10, 12)
        rush = await dayparts.edit(conn, org, rush.id, replace(eight, own_every=1))
        assert (rush.own_every, rush.loop, rush.least_plays) == (1, 16, 7)


async def test_a_sold_screen_kinds_loop_cant_get_longer(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        await conn.execute("update slots set placement = 'screen' where id = %s", (slot,))
        eight = replace(RUSH, positions=8, own_every=2)
        rush = await dayparts.create(conn, org, slot, eight)
        today = _today()
        await bookings.book(
            conn, slot, await _sha(conn, m.version), today, today, daypart_id=rush.id
        )
        for longer in (replace(eight, positions=9), replace(eight, own_every=1)):
            with pytest.raises(DaypartError, match="Rush is sold until .*: its ads can't"):
                await dayparts.edit(conn, org, rush.id, longer)
        assert (await dayparts.edit(conn, org, rush.id, replace(eight, own_every=4))).loop == 10
        # a web page promises no plays
        await conn.execute("update slots set placement = 'page' where id = %s", (slot,))
        up = await dayparts.edit(conn, org, rush.id, replace(eight, positions=9))
        assert up.positions == 9


async def test_a_held_kind_sells_once_its_advertisers_are_set(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    first = _today() + timedelta(1)
    async with pool.connection() as conn:
        rush, _ = await _shop(conn, org, slot)
        held = await dayparts.edit(conn, org, rush.id, replace(RUSH, positions=None))
        assert held.least_plays is None

        async def add():  # noqa: ANN202
            return await add_line(
                conn, m.advertiser.id, slot, m.version, "day", first, 7, None, False,
                daypart_id=rush.id,
            )  # fmt: skip

        async def found() -> set[str]:
            return {
                o.daypart.name
                for o in await ios.find_slots(conn, m.advertiser.id, first, "day", 7)
            }

        with pytest.raises(IoError, match="Rush isn't on sale."):
            await add()
        assert "Rush" not in await found()
        await dayparts.edit(conn, org, rush.id, RUSH)
        assert "Rush" in await found()
        assert (await add()).daypart_id == rush.id


async def _kinds(conn: AsyncConnection, slot: UUID) -> list[tuple[object, ...]]:
    return [
        (d.name, d.color, d.positions, d.price_day, d.price_week, d.price_month, d.own_every)
        for d in await live(conn, slot)
    ]


async def _named(conn: AsyncConnection, slot: UUID) -> dict[tuple[int, int], str]:
    names = {d.id: d.name for d in await live(conn, slot)}
    return {c: names[dp] for c, dp in (await week(conn, slot)).items()}


async def test_copy_to_all(pool: AsyncConnectionPool) -> None:
    from test_ios import make_slot

    m = await _market(pool)
    org, a = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        await _shop(conn, org, a)
        b = (await make_slot(conn, m.owner, "B", approve=False)).id
        c = (await make_slot(conn, m.owner, "C")).id
        [b_all] = await live(conn, b)
        [c_all] = await live(conn, c)
        today = _today()
        await bookings.book(
            conn, c, await _sha(conn, m.version), today, today + timedelta(1),
            daypart_id=c_all.id,
        )  # fmt: skip
        c_before = (await live(conn, c), await week(conn, c))
        assert await dayparts.copy_to_all(conn, org, a) == (1, ["C"])
        assert await _kinds(conn, b) == await _kinds(conn, a)
        assert not {d.id for d in await live(conn, b)} & {d.id for d in await live(conn, a)}
        assert await _named(conn, b) == await _named(conn, a)
        assert set((await week(conn, b)).values()) <= {d.id for d in await live(conn, b)}
        cur = await conn.execute("select archived_at from dayparts where id = %s", (b_all.id,))
        assert (await cur.fetchone())[0] is not None  # type: ignore[index]
        assert (await live(conn, c), await week(conn, c)) == c_before
        cur = await conn.execute("select status from slots where id = %s", (b,))
        assert await cur.fetchone() == ("pending",)
        with pytest.raises(DaypartError, match="No such kind."):
            await dayparts.copy_to_all(conn, m.kiosk.id, a)


async def test_edits_tell_the_screens(pool: AsyncConnectionPool, db_url: str) -> None:
    from test_ios import make_slot

    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        rush, day = await _shop(conn, org, slot)
        other = (await make_slot(conn, m.owner, "B")).id
    async with listening(db_url) as q:

        async def told(*slots: UUID) -> None:
            got = {await asyncio.wait_for(q.get(), 2) for _ in slots}
            assert got == set(slots)

        async with pool.connection() as conn:
            await dayparts.save_week(conn, org, slot, (await week(conn, slot)) | {(6, 0): day.id})
        await told(slot)
        async with pool.connection() as conn:
            await dayparts.set_closed(conn, org, day.id, True)
        await told(slot)
        async with pool.connection() as conn:
            await dayparts.edit(conn, org, rush.id, replace(RUSH, color="#000000"))
        await told(slot)
        async with pool.connection() as conn:
            await dayparts.archive(conn, org, day.id)
        await told(slot)
        async with pool.connection() as conn:
            await dayparts.copy_to_all(conn, org, slot)
        await told(other)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 0.3)


async def test_type_is_locked_while_sold(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        rush, _ = await _shop(conn, org, slot)
        today = _today()
        assert (await dayparts.set_placement(conn, org, slot, "screen")).placement == "screen"
        await bookings.book(
            conn, slot, await _sha(conn, m.version), today, today + timedelta(1),
            daypart_id=rush.id,
        )  # fmt: skip
        with pytest.raises(SlotError, match="locked"):
            await dayparts.set_placement(conn, org, slot, "page")
        with pytest.raises(SlotError, match="locked"):
            await dayparts.set_placement(conn, org, slot, "screen")


async def test_a_page_type_needs_its_screens_removed(pool: AsyncConnectionPool) -> None:
    m = await _market(pool)
    org, slot = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        await dayparts.set_placement(conn, org, slot, "screen")
        screen, _ = await paired(conn, slot, "Till")
        with pytest.raises(SlotError, match="Remove its screens first"):
            await dayparts.set_placement(conn, org, slot, "page")
        await remove(conn, slot, screen.id)
        assert (await dayparts.set_placement(conn, org, slot, "page")).placement == "page"
        with pytest.raises(SlotError, match="Choose Screen or Web page"):
            await dayparts.set_placement(conn, org, slot, "kiosk")
        with pytest.raises(DaypartError, match="No such kind"):
            await dayparts.set_placement(conn, uuid4(), slot, "screen")


def test_day_hours() -> None:
    k = uuid4()
    w = {(wd, h): k for wd in range(5) for h in range(9, 17)} | {(5, h): k for h in range(11, 20)}
    thu, fri, sat, sun = (date(2026, 12, 3) + timedelta(i) for i in range(4))
    assert day_hours(days_of(w, thu, sun), k, [thu, fri, sat, sun]) == [8, 8, 9, 0]


async def _frozen_market(pool: AsyncConnectionPool):  # noqa: ANN202
    from test_ios import AT, MON, _sent, market  # pyright: ignore

    m = await market(pool)
    async with pool.connection() as conn:
        every = {(wd, h): "All day" for wd in range(7) for h in range(24)}
        kinds = await paint(conn, m.slot.id, every)
        io = await _sent(conn, m, [("day", MON, 2)], daypart=kinds["All day"])
    return m, kinds["All day"], io, MON, AT


async def _repaint(conn: AsyncConnection, m: "Market", kind: str = "Morning") -> dict[str, UUID]:
    return await paint(conn, m.slot.id, {(wd, h): kind for wd in range(7) for h in (7, 8, 9)})


async def test_a_sent_io_freezes_its_days(pool: AsyncConnectionPool) -> None:
    m, all_day, _, mon, _ = await _frozen_market(pool)
    async with pool.connection() as conn:
        await _repaint(conn, m)
        got = await dayparts.days(conn, m.slot.id, mon, mon + timedelta(days=2))
        assert set(got[mon].values()) == {all_day} and len(got[mon]) == 24
        assert set(got[mon + timedelta(days=2)]) == {7, 8, 9}
        assert await dayparts.frozen_ahead(conn, m.slot.id, mon) == [mon, mon + timedelta(days=1)]


async def test_a_released_day_follows_the_template(pool: AsyncConnectionPool) -> None:
    from promoreel.ios import withdraw

    m, _, io, mon, at = await _frozen_market(pool)
    async with pool.connection() as conn:
        await _repaint(conn, m)
        await withdraw(conn, m.advertiser.id, io.id, at, stripe=PAY)
        assert set((await dayparts.days(conn, m.slot.id, mon, mon))[mon]) == {7, 8, 9}
        assert await dayparts.frozen_ahead(conn, m.slot.id, mon) == []


async def test_a_day_held_twice_stays_frozen_when_one_lets_go(pool: AsyncConnectionPool) -> None:
    from promoreel.ios import withdraw
    from test_ios import _sent  # pyright: ignore

    m, all_day, io, mon, at = await _frozen_market(pool)
    async with pool.connection() as conn:
        await _repaint(conn, m)  # Morning isn't offered on a held MON: its hours are All day's
        second = await _sent(conn, m, [("day", mon, 1)], daypart=all_day)
        await withdraw(conn, m.advertiser.id, io.id, at, stripe=PAY)
        got = await dayparts.days(conn, m.slot.id, mon, mon)
        assert set(got[mon].values()) == {all_day} and len(got[mon]) == 24  # kept by the first
        assert second.status == "pending"


async def test_a_refrozen_day_takes_todays_template(pool: AsyncConnectionPool) -> None:
    from promoreel.ios import withdraw
    from test_ios import _sent  # pyright: ignore

    m, _, io, mon, at = await _frozen_market(pool)
    async with pool.connection() as conn:
        await withdraw(
            conn, m.advertiser.id, io.id, at, stripe=PAY
        )  # MON released, stale rows remain
        morning = (await _repaint(conn, m))["Morning"]
        await _sent(conn, m, [("day", mon, 1)], daypart=morning)
        got = await dayparts.days(conn, m.slot.id, mon, mon)
        assert set(got[mon]) == {7, 8, 9}


async def test_a_booking_made_without_an_io_freezes_its_days(pool: AsyncConnectionPool) -> None:
    from promoreel.ios import withdraw

    m, _, io, mon, at = await _frozen_market(pool)
    async with pool.connection() as conn:
        await withdraw(conn, m.advertiser.id, io.id, at, stripe=PAY)  # stale All day rows remain
        a = (await _repaint(conn, m, "Morning"))["Morning"]
        sha = await _sha(conn, m.version)
        await bookings.book(conn, mon_slot := m.slot.id, sha, mon, mon, daypart_id=a)
        await paint(conn, mon_slot, {(wd, h): "Morning" for wd in range(7) for h in (12, 13)})
        got = await dayparts.days(conn, mon_slot, mon, mon)
        assert set(got[mon]) == {7, 8, 9}  # template A at booking time, not B or the stale rows


async def test_stale_rows_dont_wake_on_a_non_running_day(pool: AsyncConnectionPool) -> None:
    from promoreel.ios import withdraw
    from test_ios import AT, MON, _sent, market  # pyright: ignore

    m = await market(pool)
    async with pool.connection() as conn:
        every = {(wd, h): "All day" for wd in range(7) for h in range(24)}
        k = (await paint(conn, m.slot.id, every))["All day"]
        a = await _sent(conn, m, [("day", MON, 2)], daypart=k)  # freezes MON, TUE
        await withdraw(conn, m.advertiser.id, a.id, AT, stripe=PAY)  # their stale rows stay
        await paint(conn, m.slot.id, {(wd, h): "All day" for wd in range(2, 7) for h in range(24)})
        await _sent(conn, m, [("day", MON, 7)], daypart=k)  # 5 running days, WED–SUN
        d = await dayparts.days(conn, m.slot.id, MON, MON + timedelta(6))
        assert running_days(d, k) == [MON + timedelta(i) for i in range(2, 7)]


async def test_a_sent_ios_dark_days_stay_dark(pool: AsyncConnectionPool) -> None:
    from test_ios import MON, _sent, market  # pyright: ignore

    m = await market(pool)
    async with pool.connection() as conn:
        weekdays = {(wd, h): "K" for wd in range(5) for h in range(24)}
        k = (await paint(conn, m.slot.id, weekdays))["K"]
        await _sent(conn, m, [("day", MON, 7)], daypart=k)
        await paint(conn, m.slot.id, {(wd, h): "K" for wd in range(7) for h in range(24)})
        d = await dayparts.days(conn, m.slot.id, MON, MON + timedelta(6))
        assert running_days(d, k) == [MON + timedelta(i) for i in range(5)]


async def test_a_bookings_dark_weekend_stays_dark(pool: AsyncConnectionPool) -> None:
    from test_ios import MON, market

    m = await market(pool)
    async with pool.connection() as conn:
        weekdays = {(wd, h): "K" for wd in range(5) for h in range(24)}
        k = (await paint(conn, m.slot.id, weekdays))["K"]
        await bookings.book(
            conn, m.slot.id, await _sha(conn, m.version), MON, MON + timedelta(6),
            daypart_id=k,
        )  # fmt: skip
        await paint(conn, m.slot.id, {(wd, h): "K" for wd in range(7) for h in range(24)})
        d = await dayparts.days(conn, m.slot.id, MON, MON + timedelta(6))
        assert running_days(d, k) == [MON + timedelta(i) for i in range(5)]
        assert d[MON + timedelta(5)] == {} and len(d[MON]) == 24


async def test_two_first_freezes_of_a_day_dont_collide(pool: AsyncConnectionPool) -> None:
    from test_ios import MON, market

    m = await market(pool)
    async with pool.connection() as a, pool.connection() as b:
        await dayparts.freeze(a, m.slot.id, [MON])  # uncommitted: b's insert waits on it
        second = asyncio.create_task(dayparts.freeze(b, m.slot.id, [MON]))
        pid = b.info.backend_pid
        while True:
            async with pool.connection() as c:
                cur = await c.execute(
                    "select wait_event_type from pg_stat_activity where pid = %s", (pid,)
                )
                if await cur.fetchone() == ("Lock",):
                    break
            await asyncio.sleep(0.01)  # the test timeout bounds it
        await a.commit()
        await second  # a no-op, not a primary key violation
        cur = await b.execute(
            "select count(*) from timetable_days where slot_id = %s and day = %s", (m.slot.id, MON)
        )
        assert await cur.fetchone() == (24,)


async def test_0025_freezes_days_sold_before_0024(
    db_url: str, bare_schema: str, tmp_path: Path
) -> None:
    from promoreel.db import migrate, open_pool
    from test_ios import MON, _sent, market  # pyright: ignore

    src = Path(migrate.__code__.co_filename).parent / "migrations"
    for f in src.glob("*.sql"):
        if f.name < "0025" or f.name >= "0027":  # 0027: the settings column `_sent` reads
            shutil.copy(f, tmp_path)
    p = await open_pool(db_url, schema=bare_schema)
    try:
        await migrate(p, tmp_path)
        m = await market(p)
        wed = MON + timedelta(2)
        async with p.connection() as conn:
            [k] = await live(conn, m.slot.id)  # All day, every hour: nothing to freeze as null
            await _sent(conn, m, [("day", MON, 1)], daypart=k.id)
            sha = await _sha(conn, m.version)
            await bookings.book(conn, m.slot.id, sha, wed, wed, daypart_id=k.id)
            await conn.execute("delete from timetable_days")  # as sold before 0024
            day = {(wd, h): k.name for wd in range(7) for h in range(6, 22)}
            await paint(conn, m.slot.id, day)
        shutil.copy(src / "0025_timetable_days_backfill.sql", tmp_path)
        assert await migrate(p, tmp_path) == ["0025_timetable_days_backfill.sql"]
        async with p.connection() as conn:
            await paint(conn, m.slot.id, {(wd, h): k.name for wd in range(7) for h in (7, 8, 9)})
            d = await dayparts.days(conn, m.slot.id, MON, wed)
            for x in (MON, wed):
                assert set(d[x]) == set(range(6, 22)) and set(d[x].values()) == {k.id}
            assert set(d[MON + timedelta(1)]) == {7, 8, 9}  # not sold: the template
            cur = await conn.execute(
                "select count(*), count(daypart_id) from timetable_days where day = %s", (MON,)
            )
            assert await cur.fetchone() == (24, 16)
    finally:
        await p.close()


async def test_copy_to_all_leaves_reel_hours(pool: AsyncConnectionPool) -> None:
    from promoreel.playlist import create_reel, reel_week, save_reel_week
    from test_ios import make_slot

    m = await _market(pool)
    org, a = m.owner.id, m.slot.id
    async with pool.connection() as conn:
        await _shop(conn, org, a)
        b = (await make_slot(conn, m.owner, "B", approve=False)).id
        r = await create_reel(conn, org, b, "ランチ", "#ff8800")
        every = {(wd, h): r.id for wd in range(7) for h in range(24)}
        await save_reel_week(conn, org, b, every)
        assert await dayparts.copy_to_all(conn, org, a) == (1, [])
        assert await reel_week(conn, b) == every
