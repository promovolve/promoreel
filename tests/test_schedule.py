"""An advertiser the owner pre-approved decides which of its ads plays on each day it bought."""

import asyncio
import html
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, bookings, creatives, ios, schedule
from promoreel.accounts import Org
from promoreel.ads import create_ad
from promoreel.answers import AnswerCount, Question, answer_counts
from promoreel.bookings import BookingError, Offer, ads_today
from promoreel.ios import Line
from promoreel.media import Media
from promoreel.push import CHANNEL
from promoreel.scans import claim, scan, scan_counts, with_short_links
from promoreel.schedule import ScheduleError
from promoreel.slots import Slot
from fake_stripe import PAY
from helpers import SITE, as_screen, house_hand, paint, paired, plays_on
from test_account_routes import login
from test_app import client
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import AT, MON, Market, make_slot, market
from test_ios import _sent  # pyright: ignore[reportPrivateUsage]
from test_scans import ORIGIN, code_of, qr_of, scan_id
from test_survey import FORM

USUAL = "https://v.example/a.mp4"  # the market's own version
BREAD, CAKE = "https://v.example/Bread.mp4", "https://v.example/Cake.mp4"
NOT_HERE = "Choose a day this IO still runs on."


def after(n: int) -> date:
    return MON + timedelta(n)


async def version(
    conn: AsyncConnection, org_id: UUID, name: str, *, seconds: float | None = None,
    text: str = "", layers: list[dict[str, Any]] | None = None, click: str | None = None,
    ad: UUID | None = None, video: str | None = None,
) -> UUID:  # fmt: skip
    """A version of a new ad called `name` (or of `ad`)."""
    creative: dict[str, Any] = {
        "layers": layers or [{"content": {"kind": "text", "text": text}}],
    }
    if seconds is not None:
        creative["duration"] = seconds
    url = video or f"https://v.example/{name}.mp4"
    c = await creatives.store(conn, url, click, "{}", creative)
    ad = ad or (await create_ad(conn, org_id, name)).id
    cur = await conn.execute(
        "insert into ad_versions (ad_id, creative) values (%s, %s) returning id",
        (ad, c.sha256),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


def asks(question: str) -> list[dict[str, Any]]:
    """The layers of an ad with a question card `q` and a QR code."""
    card = {"kind": "card", "question": question, "choices": ["Yes", "No"]}
    return [{"id": "q", "content": card}, {"id": "qr", "content": {"kind": "qr"}}]


SHOP = "https://shop.example/"


async def ad_of(conn: AsyncConnection, version_id: UUID) -> UUID:
    cur = await conn.execute("select ad_id from ad_versions where id = %s", (version_id,))
    row = await cur.fetchone()
    assert row
    return row[0]


async def bought(
    conn: AsyncConnection, m: Market, *lines: tuple[str, date, int], slot: Slot | None = None,
    owner: Org | None = None, advertiser: Org | None = None, usual: UUID | None = None,
    values: dict[str, str] | None = None, daypart: UUID | None = None, survey: bool = False,
    offer: Offer | None = None,
) -> list[Line]:  # fmt: skip
    """The lines of one accepted IO, in order."""
    advertiser, owner = advertiser or m.advertiser, owner or m.owner
    line = None
    for kind, first, count in lines:
        line = await ios.add_line(
            conn, advertiser.id, (slot or m.slot).id, usual or m.version,
            kind,  # pyright: ignore[reportArgumentType]
            first, count, offer, survey, AT, daypart_id=daypart,
        )  # fmt: skip
    assert line
    values = {"price": "¥198"} if values is None else values
    await ios.send(conn, advertiser.id, line.io_id, "Winter", "", "", values, AT, stripe=PAY)
    await ios.accept(conn, owner.id, line.io_id, values, AT, stripe=PAY)
    return await ios.io_lines(conn, line.io_id)


async def videos(conn: AsyncConnection, slot: Slot, day: date) -> list[str]:
    return [a["video"] for a in await ads_today(conn, slot.id, day)]


async def rows(conn: AsyncConnection) -> int:
    cur = await conn.execute("select count(*) from booking_ads")
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_a_date_beats_its_weekday_which_beats_the_usual_ad(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 3))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.toggle(conn, me, line, after(7), cake, AT)
        assert [await videos(conn, m.slot, after(d)) for d in (0, 1, 7, 14)] == [
            [BREAD], [USUAL], [CAKE], [BREAD],
        ]  # fmt: skip
        s = await schedule.load(conn, line, AT)
        assert s and [[c.name for c in s.on(after(d))] for d in (0, 1, 7)] == [
            ["Bread"], ["Untitled"], ["Cake"],
        ]  # fmt: skip
        assert [c.name for c in s.ads] == ["Bread", "Cake"] and s.runs[0] == MON
        # the usual ad on one date beats that weekday's; clearing the date brings the weekday back
        await schedule.toggle(conn, me, line, after(14), line.version_id, AT)
        assert await videos(conn, m.slot, after(14)) == [USUAL]
        await schedule.toggle(conn, me, line, after(14), None, AT)
        assert await videos(conn, m.slot, after(14)) == [BREAD]
        await schedule.toggle(conn, me, line, 0, bread, AT)  # a tap on a member takes it out
        await schedule.toggle(conn, me, line, 1, cake, AT)
        assert [await videos(conn, m.slot, after(d)) for d in (0, 1)] == [[USUAL], [CAKE]]


async def test_only_a_scheduled_ad_is_named(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 3))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        assert line.version_id
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.toggle(conn, me, line, 1, line.version_id, AT)
        [[mon], [tue], [wed]] = [await ads_today(conn, m.slot.id, after(d)) for d in range(3)]
        cur = await conn.execute("select creative from ad_versions where id = %s", (bread,))
        assert (mon["ad"],) == await cur.fetchone()
        assert "ad" not in tue and "ad" not in wed


async def test_without_preapproval_only_the_usual_ad_plays(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 3))
        bread = await version(conn, me, "Bread")
        for change in (
            lambda: schedule.toggle(conn, me, line, 0, bread, AT),
            lambda: schedule.toggle(conn, me, line, MON, bread, AT),
        ):
            with pytest.raises(ScheduleError, match="hasn't let you"):
                await change()
        assert await rows(conn) == 0
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.allow(conn, m.owner.id, me, True)  # twice is once
        assert await schedule.allowed(conn, m.owner.id, me)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.allow(conn, m.owner.id, me, False)
        assert await videos(conn, m.slot, MON) == [USUAL] and await rows(conn) == 1
        s = await schedule.load(conn, line, AT)
        assert s and not s.allowed and [c.name for c in s.on(MON)] == ["Untitled"]
        await schedule.allow(conn, m.owner.id, me, True)
        assert await videos(conn, m.slot, MON) == [BREAD]


async def test_preapproval_is_between_one_owner_and_one_advertiser(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 1), slot=m.kiosk_slot, owner=m.kiosk)
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        with pytest.raises(ScheduleError, match="hasn't let you"):
            await schedule.toggle(conn, me, line, MON, bread, AT)
        assert not await schedule.allowed(conn, m.kiosk.id, me)


async def test_an_own_line_needs_no_preapproval(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.owner.id
    async with pool.connection() as conn:
        usual = await version(conn, me, "Ours")
        [line] = await bought(
            conn, m, ("day", MON, 2), advertiser=m.owner, usual=usual, values={}
        )  # fmt: skip
        await schedule.toggle(conn, me, line, MON, await version(conn, me, "Bread"), AT)
        assert await videos(conn, m.slot, MON) == [BREAD]


async def test_refused_ads_save_nothing(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        usual = await version(conn, me, "Usual", seconds=15, text="Now {price}")
        [line] = await bought(conn, m, ("day", MON, 3), usual=usual)
        await schedule.allow(conn, m.owner.id, me, True)
        good = await version(conn, me, "Good", seconds=15.4, text="Only {price}")
        for bad, why in (
            (await version(conn, m.kiosk.id, "Theirs"), "Choose one of your ads."),
            (
                await version(conn, me, "Long", seconds=20),
                "Long is longer than the usual ad (15 s).",
            ),
            (
                await version(conn, me, "Sale", seconds=10, text="{sale} {price}"),
                "Sale uses values this IO doesn't have: sale.",
            ),
        ):
            with pytest.raises(ScheduleError) as e:
                await schedule.toggle(conn, me, line, 1, bad, AT)
            assert str(e.value) == why
            with pytest.raises(ScheduleError) as e:
                await schedule.toggle(conn, me, line, MON, bad, AT)
            assert str(e.value) == why
        assert await rows(conn) == 0
        await schedule.toggle(conn, me, line, 0, good, AT)
        assert await rows(conn) == 1


async def test_another_advertisers_line_is_refused(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 1))
        await schedule.allow(conn, m.owner.id, m.kiosk.id, True)
        theirs = await version(conn, m.kiosk.id, "Theirs")
        with pytest.raises(ScheduleError, match="No such IO."):
            await schedule.toggle(conn, m.kiosk.id, line, MON, theirs, AT)


async def test_a_survey_line_refuses_an_ad_with_no_question(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        usual = await version(conn, me, "Asks", layers=asks("Tried it?"), click=SHOP)
        [line] = await bought(
            conn, m, ("day", MON, 2), slot=m.kiosk_slot, owner=m.kiosk, usual=usual, values={},
            survey=True,
        )  # fmt: skip
        await schedule.allow(conn, m.kiosk.id, me, True)
        with pytest.raises(BookingError, match="needs a question card"):
            await schedule.toggle(conn, me, line, MON, await version(conn, me, "Mute"), AT)
        also = await version(conn, me, "Also asks", layers=asks("Tried it?"), click=SHOP)
        await schedule.toggle(conn, me, line, MON, also, AT)


async def test_days_it_doesnt_run_on_are_refused(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        kind = (await paint(conn, m.slot.id, {(0, 9): "Rush", (2, 9): "Rush"}))["Rush"]
        [line] = await bought(conn, m, ("day", MON, 14), daypart=kind)
        assert line.booking_id
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)

        async def refused(day: date) -> None:
            with pytest.raises(ScheduleError, match=NOT_HERE):
                await schedule.toggle(conn, me, line, day, bread, AT)

        with pytest.raises(ScheduleError, match=NOT_HERE):
            await schedule.toggle(conn, me, line, 1, bread, AT)
        for day in (after(1), after(-7), after(14)):
            await refused(day)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.toggle(conn, me, line, 2, bread, AT)
        s = await schedule.load(conn, line, AT)
        assert s and s.runs == [MON, after(2), after(7), after(9)]
        await bookings.end_before(conn, line.booking_id, after(7))  # the operator ends it early
        await refused(after(7))
        s = await schedule.load(conn, line, AT)
        assert s and s.runs == [MON, after(2)]


async def test_today_is_the_slots_day(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    now = datetime(2026, 12, 8, 15, 30, tzinfo=UTC)  # Wed 9 Dec, 00:30 in Tokyo
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 7))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        with pytest.raises(ScheduleError, match=NOT_HERE):
            await schedule.toggle(conn, me, line, date(2026, 12, 8), bread, now)
        await schedule.toggle(conn, me, line, date(2026, 12, 9), bread, now)
        s = await schedule.load(conn, line, now)
        assert s and s.runs[0] == date(2026, 12, 9)
        assert await schedule.load(conn, line, now + timedelta(days=5)) is None  # it has ended


async def test_stop_takes_the_ad_off_and_keeps_it_off(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 7))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        ad = await ad_of(conn, bread)
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.toggle(conn, me, line, 1, cake, AT)
        await schedule.toggle(conn, me, line, after(2), bread, AT)
        with pytest.raises(ScheduleError, match="No such IO."):
            await schedule.stop(conn, m.kiosk.id, line, ad, AT)
        await schedule.stop(conn, m.owner.id, line, ad, AT)
        assert [await videos(conn, m.slot, after(d)) for d in (0, 1, 2)] == [
            [USUAL], [CAKE], [USUAL],
        ]  # fmt: skip
        s = await schedule.load(conn, line, AT)
        assert s and list(s.stopped.values()) == ["Bread"] and [c.name for c in s.ads] == ["Cake"]
        newer = await version(conn, me, "Bread", ad=ad, video="https://v.example/b2.mp4")
        for again in (bread, newer):
            with pytest.raises(ScheduleError, match="The owner stopped Bread."):
                await schedule.toggle(conn, me, line, MON, again, AT)


async def test_two_lines_of_one_io_have_their_own_schedules(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        one, two = await bought(conn, m, ("day", MON, 7), ("day", after(7), 7))
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, one, 0, await version(conn, me, "Bread"), AT)
        s = await schedule.load(conn, two, AT)
        assert s and s.week == {} and await videos(conn, m.slot, after(7)) == [USUAL]


async def test_every_change_tells_the_slot(pool: AsyncConnectionPool, db_url: str) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 7))
        bread = await version(conn, me, "Bread")
        ad = await ad_of(conn, bread)
    async with await AsyncConnection.connect(db_url, autocommit=True) as lc:
        await lc.execute(f"listen {CHANNEL}")
        for change in (
            lambda c: schedule.allow(c, m.owner.id, me, True),  # pyright: ignore
            lambda c: schedule.toggle(c, me, line, 0, bread, AT),  # pyright: ignore
            lambda c: schedule.toggle(c, me, line, after(1), bread, AT),  # pyright: ignore
            lambda c: schedule.stop(c, m.owner.id, line, ad, AT),  # pyright: ignore
            lambda c: schedule.allow(c, m.owner.id, me, False),  # pyright: ignore
        ):
            async with pool.connection() as conn:
                await change(conn)
            got = await asyncio.wait_for(anext(lc.notifies()), 2)
            assert got.payload == str(m.slot.id)


async def scans_of(conn: AsyncConnection, ad: dict[str, Any], screen: UUID, n: int) -> list[str]:
    """Scans the QR `screen` shows for `ad`, n times; where each phone was sent."""
    served = await with_short_links(conn, ad, ORIGIN, screen)
    code = code_of(qr_of(served)["click"]["url"])
    return [await scan(conn, code) or "" for _ in range(n)]


async def surveyed(
    conn: AsyncConnection, m: Market, slot: Slot, owner: Org, offer: Offer | None
) -> tuple[Line, UUID, UUID]:
    """A survey line whose usual ad asks "Tried it?" and whose Monday ad, Bread, "Sourdough?":
    the line, its screen and Bread."""
    me = m.advertiser.id
    await as_screen(conn, slot.id)
    screen, _ = await paired(conn, slot.id, "Till")
    usual = await version(conn, me, "Usual", layers=asks("Tried it?"), click=SHOP)
    bread = await version(conn, me, "Bread", layers=asks("Sourdough?"), click=SHOP)
    [line] = await bought(
        conn, m, ("day", MON, 3), slot=slot, owner=owner, usual=usual, values={}, survey=True,
        offer=offer,
    )  # fmt: skip
    await schedule.allow(conn, owner.id, me, True)
    await schedule.toggle(conn, me, line, MON, bread, AT)
    return line, screen.id, bread


async def test_two_ads_with_one_destination_count_their_scans_apart(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        line, screen, bread = await surveyed(conn, m, m.kiosk_slot, m.kiosk, None)
        [mon] = await ads_today(conn, m.kiosk_slot.id, MON)
        [tue] = await ads_today(conn, m.kiosk_slot.id, after(1))
        await scans_of(conn, mon, screen, 2)
        await scans_of(conn, tue, screen, 1)
        assert line.booking_id
        assert await schedule.scans_by_ad(conn, line.booking_id) == [("Usual", 1), ("Bread", 2)]
        [c] = await scan_counts(conn, bookings=[line.booking_id])
        assert c.scans == 3
        # a newer version of an ad is the same ad; one shown and never scanned is there with 0
        newer = await version(
            conn, me, "Bread", ad=await ad_of(conn, bread), layers=asks("Rye?"), click=SHOP,
            video="https://v.example/b2.mp4",
        )  # fmt: skip
        cake = await version(conn, me, "Cake", layers=asks("Cake?"), click=SHOP)
        for v, n in ((newer, 1), (cake, 0)):  # each alone on Monday in turn
            await schedule.toggle(conn, me, line, MON, None, AT)
            await schedule.toggle(conn, me, line, MON, v, AT)
            await scans_of(conn, (await ads_today(conn, m.kiosk_slot.id, MON))[0], screen, n)
        assert await schedule.scans_by_ad(conn, line.booking_id) == [
            ("Usual", 1), ("Bread", 3), ("Cake", 0),
        ]  # fmt: skip


async def test_a_scan_asks_its_own_ads_questions_after_the_day_changes(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line, screen, _ = await surveyed(conn, m, m.kiosk_slot, m.kiosk, None)
        [ad] = await ads_today(conn, m.kiosk_slot.id, MON)
        [to] = await scans_of(conn, ad, screen, 1)
        await conn.execute("update scans set at = now()")
        await schedule.toggle(conn, m.advertiser.id, line, MON, None, AT)
    path = urlsplit(to).path
    assert path.startswith("/s/")
    page = await ui_at.get(path)
    assert "Sourdough?" in page.text and "Tried it?" not in page.text
    await ui_at.post(path, content="q=1", headers=FORM)
    async with pool.connection() as conn:
        assert line.booking_id
        [count] = await answer_counts(conn, bookings=[line.booking_id])
    assert count.questions == [
        Question("Tried it?", [("Yes", 0), ("No", 0)], 0, None, 0),
        Question("Sourdough?", [("Yes", 1), ("No", 0)], 0, None, 1, "Bread"),
    ]


async def test_a_claim_asks_the_scanned_ads_questions(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        offer = Offer("10% off", "BREAD")
        _, screen, _ = await surveyed(conn, m, m.slot, m.owner, offer)
        [ad] = await ads_today(conn, m.slot.id, MON)
        [to] = await scans_of(conn, ad, screen, 1)
        assert m.slot.integration_id
        got = await claim(conn, m.slot.integration_id, scan_id(to), "member-1")
        assert got.questions and [q.text for q in got.questions] == ["Sourdough?"]


def links(ad: dict[str, Any], choice: str) -> tuple[str, str]:
    """The answer and view links the page's player calls for an ad, as paths."""
    to = json.loads(ad["adParameters"])["answers"].format(card="q", choice=choice)
    a, v = urlsplit(to), urlsplit(ad["views"])
    return f"{a.path}?{a.query}", v.path + (f"?{v.query}" if v.query else "")


async def test_a_page_left_open_answers_for_the_ad_it_showed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    media = Media(tmp_path / "media", ORIGIN)
    async with pool.connection() as conn:
        usual = await version(conn, me, "Usual", layers=asks("Tried it?"))
        bread = await version(conn, me, "Bread", layers=asks("Sourdough?"))
        theirs = await version(conn, m.kiosk.id, "Theirs", layers=asks("Rude?"))
        [line] = await bought(conn, m, ("day", MON, 2), usual=usual, values={})
        assert (b := line.booking_id)
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, MON, bread, AT)
        [mon] = await ads_today(conn, m.slot.id, MON, media)
        [tue] = await ads_today(conn, m.slot.id, after(1), media)
        await schedule.toggle(conn, me, line, MON, None, AT)  # changed while the page is open
        cur = await conn.execute("select creative from ad_versions where id = %s", (theirs,))
        foreign = (await cur.fetchone() or [""])[0]
    await plays_on(pool, m.slot.id)
    async with client(db_url, schema, media) as http:
        for ad, choice, views in ((mon, "2", 2), (tue, "1", 4)):
            answer, view = links(ad, choice)
            assert (await http.get(answer, headers=SITE)).status_code == 204
            for _ in range(views):
                assert (await http.post(view, headers=SITE)).status_code == 204
        # a link with an ad nobody has, or another organisation's, counts under no question
        for junk in (foreign, "0" * 64):
            r = await http.get(f"/a/{b}?card=q&choice=1&ad={junk}", headers=SITE)
            assert r.status_code == 204
            assert (await http.post(f"/v/{uuid4()}?ad={junk}", headers=SITE)).status_code == 204
    async with pool.connection() as conn:
        assert await answer_counts(conn, bookings=[b]) == [
            AnswerCount(
                b, MON, after(1), 6,
                [
                    Question("Tried it?", [("Yes", 1), ("No", 0)], 0, None, 4),
                    Question("Sourdough?", [("Yes", 0), ("No", 1)], 0, None, 2, "Bread"),
                ],
            )
        ]  # fmt: skip


async def test_a_malformed_ad_in_a_link_is_dropped(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 2))
    await plays_on(pool, m.slot.id)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        for ad in ("x", "%00", "A" * 64):
            r = await http.get(f"/a/{line.booking_id}?card=q&choice=1&ad={ad}", headers=SITE)
            assert r.status_code == 204
            p = f"/v/{line.booking_id}?ad={ad}"
            assert (await http.post(p, headers=SITE)).status_code == 204
    async with pool.connection() as conn:
        for table in ("answers", "views"):
            cur = await conn.execute(f"select count(*), count(creative) from {table}")
            assert await cur.fetchone() == (3, 0)


async def see(http: httpx.AsyncClient, path: str) -> str:
    r = await http.get(path)
    assert r.status_code == 200
    return html.unescape(r.text)


async def as_user(pool: AsyncConnectionPool, http: httpx.AsyncClient, email: str) -> None:
    http.cookies.clear()
    await login(pool, http, await _user(pool, email))


def offered(text: str, weekday: int) -> dict[str, bool]:
    """A weekday heading's picks: {text: the one on now}."""
    found = re.search(
        rf'action="[^"]*/week"[^>]*><input type="hidden" name="weekday" value="{weekday}">'
        r"(.*?)</form>", text, re.S,
    )  # fmt: skip
    assert found, weekday
    picks = re.findall(r'<button([^>]*name="version_id"[^>]*)>(.*?)</button>', found[1])
    return {label: 'aria-pressed="true"' in attrs for attrs, label in picks}


async def test_the_advertiser_sets_a_week_and_a_date(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 2))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
    path = f"/ios/{line.io_id}"
    await as_user(pool, ui_at, "b@example.com")
    assert '<h2 id="schedule">Schedule</h2>' in await see(ui_at, path)
    to = f"{path}/lines/{line.id}"
    for n, v in ((0, str(bread)), (1, str(cake)), (1, "")):  # one weekday at a time
        r = await ui_at.post(f"{to}/week", data={"weekday": n, "version_id": v})
        assert r.status_code == 303 and r.headers["location"] == path
    r = await ui_at.post(f"{to}/date", data={"day": str(after(7)), "version_id": str(cake)})
    assert r.status_code == 303 and r.headers["location"] == path
    text = html.unescape((await ui_at.get(path)).text)
    assert offered(text, 0) == {"Usual ad": False, "Bread": True, "Cake": False}
    assert offered(text, 1) == {"Usual ad": True, "Bread": False, "Cake": False}
    that = re.search(rf'popovertarget="day-[^"]+-{after(7)}">(.*?)</button>', text, re.S)
    assert that and '<span class="sr">Cake</span>' in that[1]  # that date: Cake's colour
    async with pool.connection() as conn:
        assert await videos(conn, m.slot, MON) == [BREAD]
        assert await videos(conn, m.slot, after(7)) == [CAKE]
    r = await ui_at.post(f"{to}/date", data={"day": str(after(7)), "version_id": ""})
    assert r.status_code == 303
    async with pool.connection() as conn:
        assert await videos(conn, m.slot, after(7)) == [BREAD]


async def test_the_calendar_is_where_the_schedule_is_set(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        cake = await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, after(2), cake, AT)
    await as_user(pool, ui_at, "b@example.com")
    text = await see(ui_at, f"/ios/{line.io_id}")
    assert "Usual ad: Untitled" in text
    assert "Every week" not in text and "On one date" not in text
    plan = re.search(r'<table class="sales plan".*?</table>', text, re.S)
    assert plan and 'name="weekday" value="0"' in plan[0] and 'name="weekday" value="6"' in plan[0]
    assert "<select" not in plan[0] and "Save every week" not in text
    # each pick redraws only the schedule, in place
    forms = re.findall(r"<form ([^>]*)>", plan[0])
    assert len(forms) == 14
    for f in forms:
        action = re.search(r'action="([^"]+)"', f)
        assert action and f'hx-post="{action[1]}"' in f, f
        assert 'hx-select="section[aria-labelledby=schedule]"' in f, f
        assert 'hx-swap="outerMorph"' in f, f  # kept in place: an open picker stays open
    assert '<section class="part" aria-labelledby="schedule">' in text
    # every picker closes from a button too, not only by Esc or a tap outside
    pops = re.findall(r'<div popover class="choose" id="([^"]+)">', plan[0])
    assert len(pops) == 14
    for p in pops:
        close = f'<button type="button" class="link" popovertarget="{p}" popovertargetaction="hide">'
        assert close + "Close</button>" in plan[0], p
    to = f"/ios/{line.io_id}/lines/{line.id}/date"
    days = re.findall(
        rf'<form method="post" action="{to}"[^>]*><input type="hidden" name="day" value="([^"]+)">'
        r'(.*?)</form>', plan[0], re.S,
    )  # fmt: skip
    assert [d for d, _ in days] == [str(after(n)) for n in range(7)]
    picks = dict(days)
    pick = r'name="version_id" value="([^"]*)"'
    # the usual ad, the others, then (a date set on its own) back to its weekday's
    assert re.findall(pick, picks[str(after(2))]) == [str(m.version), str(cake), ""]
    assert re.findall(pick, picks[str(after(3))]) == [str(m.version), str(cake)]


async def test_a_refused_pick_says_why_in_the_schedule(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        long = await version(conn, me, "Long", seconds=60)
        await schedule.allow(conn, m.owner.id, me, True)
    await as_user(pool, ui_at, "b@example.com")
    to = f"/ios/{line.io_id}/lines/{line.id}/week"
    assert (await ui_at.post(to, data={"weekday": 0, "version_id": str(bread)})).status_code == 303
    r = await ui_at.post(to, data={"weekday": 4, "version_id": str(long)})
    assert r.status_code == 400
    # where an in-place answer shows it, once
    part = re.search(
        r'<section class="part" aria-labelledby="schedule">.*?</section>', r.text, re.S
    )
    assert part and r.text.count("Long is longer than the usual ad") == 1
    assert "Long is longer than the usual ad" in part[0] and offered(r.text, 0)["Bread"]
    async with pool.connection() as conn:
        assert await rows(conn) == 1


async def test_saving_after_the_owner_turned_it_off_is_refused(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
    await as_user(pool, ui_at, "b@example.com")
    async with pool.connection() as conn:
        await schedule.allow(conn, m.owner.id, me, False)
    to = f"/ios/{line.io_id}/lines/{line.id}"
    for path, f in (
        ("week", {"weekday": "0"}),
        ("date", {"day": str(MON), "version_id": str(bread)}),
    ):
        r = await ui_at.post(f"{to}/{path}", data=f)
        assert r.status_code == 400
        assert "The owner hasn't let you schedule ads here." in html.unescape(r.text)
    async with pool.connection() as conn:
        assert await rows(conn) == 1


async def test_junk_and_other_peoples_lines(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 3))
        [other] = await bought(conn, m, ("day", MON, 1), slot=m.kiosk_slot, owner=m.kiosk)
        await schedule.allow(conn, m.owner.id, m.advertiser.id, True)
    to = f"/ios/{line.io_id}/lines/{line.id}"
    await as_user(pool, ui_at, "b@example.com")
    v = str(m.version)
    for path, f, why in (
        ("week", {"weekday": "0", "version_id": "junk"}, "Choose one of your ads."),
        ("week", {"weekday": "x"}, NOT_HERE),
        ("week", {"weekday": "5", "version_id": v}, NOT_HERE),
        ("date", {"day": str(MON), "version_id": "junk"}, "Choose one of your ads."),
        ("date", {"day": "soon", "version_id": v}, NOT_HERE),
        ("date", {"version_id": v}, NOT_HERE),
        ("date", {"day": str(after(9)), "version_id": v}, NOT_HERE),
    ):
        r = await ui_at.post(f"{to}/{path}", data=f)
        assert r.status_code == 400 and why in r.text, f
    for bad in (f"/ios/{line.io_id}/lines/{other.id}", f"/ios/{line.io_id}/lines/{uuid4()}"):
        assert (await ui_at.post(f"{bad}/week", data={})).status_code == 404
        assert (await ui_at.post(f"{bad}/date", data={"day": str(MON)})).status_code == 404
    await as_user(pool, ui_at, "r@example.com")
    assert (await ui_at.post(f"{to}/week", data={})).status_code in (403, 404)
    async with pool.connection() as conn:
        assert await rows(conn) == 0


async def test_the_schedule_shows_only_where_it_applies(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        line, screen, _ = await surveyed(conn, m, m.slot, m.owner, Offer("10% off", "BREAD"))
        for day in (MON, after(1)):
            [ad] = await ads_today(conn, m.slot.id, day)
            await scans_of(conn, ad, screen, 1)
    path, off = f"/ios/{line.io_id}", "The owner has turned your schedule off"
    await as_user(pool, ui_at, "b@example.com")
    text = await see(ui_at, path)
    assert 'name="weekday"' in text and off not in text
    async with pool.connection() as conn:
        await schedule.allow(conn, m.owner.id, m.advertiser.id, False)
    text = await see(ui_at, path)
    assert off in text and 'name="weekday"' not in text
    async with pool.connection() as conn:
        await conn.execute("delete from booking_ads")
    assert 'id="schedule"' not in await see(ui_at, path)
    async with pool.connection() as conn:
        await schedule.allow(conn, m.owner.id, m.advertiser.id, True)
    clock[0] = datetime(2027, 3, 1, tzinfo=UTC)
    text = await see(ui_at, path)
    assert 'id="schedule"' not in text and "Scans by ad" in text


async def test_stopped_ads_are_named_and_not_offered(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.stop(conn, m.owner.id, line, await ad_of(conn, bread), AT)
    await as_user(pool, ui_at, "b@example.com")
    text = await see(ui_at, f"/ios/{line.io_id}")
    assert "Stopped by the owner: Bread" in text
    assert offered(text, 0) == {"Usual ad": True, "Cake": False}


async def test_an_ad_the_owner_stops_is_announced_to_its_advertiser(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
    path, said = f"/ios/{line.io_id}", "Stopped by the owner: Bread"
    row = f'<a href="{path}">Ads the owner stopped in the last 7 days</a>'
    await as_user(pool, ui_at, "b@example.com")
    before = await see(ui_at, "/")
    assert said not in await see(ui_at, "/ios") and row not in before and "1 need" not in before
    async with pool.connection() as conn:
        await schedule.stop(conn, m.owner.id, line, await ad_of(conn, bread), AT)
    page = await see(ui_at, path)
    assert page.count(said) == 1 and page.index(said) < page.index('id="schedule"')  # said first
    assert said in await see(ui_at, "/ios")
    home = await see(ui_at, "/")
    assert row in home
    menu = re.search(r'<a href="/ios"[^>]*>.*?</a>', home, re.S)
    assert menu and "1" in menu[0]  # the menu's number counts it
    clock[0] = datetime(2026, 12, 9, 3, tzinfo=UTC)  # 8 days on: old news, though it still runs
    assert row not in await see(ui_at, "/") and said in await see(ui_at, "/ios")
    clock[0] = datetime(2026, 12, 20, 3, tzinfo=UTC)  # the week is over
    assert said not in await see(ui_at, "/ios")


async def test_an_ad_stopped_with_no_time_is_not_news(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.stop(conn, m.owner.id, line, await ad_of(conn, bread), AT)
        await conn.execute("update bookings set stopped_at = null")  # the column allows it
    await as_user(pool, ui_at, "b@example.com")
    home = await see(ui_at, "/")
    assert "Ads the owner stopped in the last 7 days" not in home
    assert "Stopped by the owner: Bread" in await see(ui_at, f"/ios/{line.io_id}")


TICKED = re.compile(r'<input type="checkbox" name="schedule"([^>]*)>')


def box(text: str) -> bool | None:
    """Whether the pre-approval box is ticked; None: there is none."""
    found = TICKED.search(text)
    return " checked" in found[1] if found else None


async def approved(pool: AsyncConnectionPool, m: Market) -> bool:
    async with pool.connection() as conn:
        return await schedule.allowed(conn, m.owner.id, m.advertiser.id)


async def test_accepting_with_the_box_ticked_preapproves(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        one = await _sent(conn, m, [("day", MON, 1)])
        two = await _sent(conn, m, [("day", after(1), 1)])
        three = await _sent(conn, m, [("day", after(2), 1)])
        four = await _sent(conn, m, [("day", after(3), 1)])
    await as_user(pool, ui_at, "r@example.com")
    assert box(await see(ui_at, f"/inbox/{one.id}")) is False
    f = {"var:price": "¥198"}
    r = await ui_at.post(f"/inbox/{one.id}/accept", data=f)
    assert r.status_code == 303 and not await approved(pool, m)
    r = await ui_at.post(f"/inbox/{two.id}/accept", data={**f, "schedule": "on"})
    assert r.status_code == 303 and await approved(pool, m)
    # the next one shows it is on, in the inbox's list as on its page
    assert box(await see(ui_at, f"/inbox/{three.id}")) is True
    listed = await ui_at.get(f"/inbox/{three.id}", headers={"HX-Request": "true"})
    assert box(listed.text) is True
    # another refusal leaves the box as it is, not unticked
    r = await ui_at.post(f"/inbox/{three.id}/decline", data={})
    assert r.status_code == 400 and box(r.text) is True
    r = await ui_at.post(f"/inbox/{three.id}/accept", data=f)
    assert r.status_code == 303 and not await approved(pool, m)
    assert box(await see(ui_at, f"/inbox/{four.id}")) is False


async def test_a_refused_accept_changes_no_preapproval_and_keeps_the_tick(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
    await as_user(pool, ui_at, "r@example.com")
    f = {"var:price": "", "schedule": "on"}
    r = await ui_at.post(f"/inbox/{io.id}/accept", data=f)
    assert r.status_code == 400 and box(r.text) is True and not await approved(pool, m)
    async with pool.connection() as conn:
        await schedule.allow(conn, m.owner.id, m.advertiser.id, True)
    r = await ui_at.post(f"/inbox/{io.id}/accept", data={"var:price": ""})
    assert r.status_code == 400 and box(r.text) is False and await approved(pool, m)


async def test_an_own_io_has_no_box(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    await market(pool)
    hand = await house_hand(pool)
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        assert house
        slot = await make_slot(conn, house, "Front")
        ours = await version(conn, house.id, "Ours")
        line = await ios.add_line(conn, house.id, slot.id, ours, "day", MON, 1, None, False, AT)
        await ios.send(conn, house.id, line.io_id, "Ours", "", "", {}, AT, stripe=PAY)
    await login(pool, ui_at, hand)
    await ui_at.post("/account/side", data={"side": "owner"})
    assert box(await see(ui_at, f"/inbox/{line.io_id}")) is None
    r = await ui_at.post(f"/inbox/{line.io_id}/accept", data={"schedule": "on"})
    assert r.status_code == 303
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from preapprovals")
        assert await cur.fetchone() == (0,)
    r = await ui_at.post(f"/inbox/{line.io_id}/schedule", data={"on": "0"})
    assert r.status_code == 404
    await ui_at.post("/account/side", data={"side": "advertiser"})
    assert 'id="schedule"' in await see(ui_at, f"/ios/{line.io_id}")


async def test_the_owner_turns_it_off_and_on_from_the_deal_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 2))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, MON, bread, AT)
    path = f"/inbox/{line.io_id}"
    off, on = "Turn the schedule off", "Let this advertiser schedule its own ads"
    await as_user(pool, ui_at, "r@example.com")
    text = await see(ui_at, path)
    assert off in text and on not in text and "</span> Bread</b>" in text
    r = await ui_at.post(f"{path}/schedule", data={"on": "0"})
    assert r.status_code == 303 and r.headers["location"] == path
    text = await see(ui_at, path)
    assert on in text and off not in text and "Bread" not in text
    async with pool.connection() as conn:
        assert await videos(conn, m.slot, MON) == [USUAL]
    await ui_at.post(f"{path}/schedule", data={"on": "1"})
    async with pool.connection() as conn:
        assert await videos(conn, m.slot, MON) == [BREAD]


async def test_the_owner_plays_and_stops_a_scheduled_ad(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 2))
        bread = await version(conn, me, "Bread", text="{price}")
        cake = await version(conn, me, "Cake")
        ad = await ad_of(conn, bread)
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, MON, bread, AT)
    path = f"/inbox/{line.io_id}"
    to = f"{path}/lines/{line.id}"
    await as_user(pool, ui_at, "r@example.com")
    text = await see(ui_at, path)
    assert f'src="{to}/ad.json?version={bread}"' in text and "Stop this ad" in text
    # the usual ad's preview is labelled with its grey mark; each scheduled ad's title has its colour
    sched = text[text.index('id="schedule"'):]
    assert "The ad, as it will play" in sched and re.search(r'<p><b><span class="swatch"></span> Usual ad</b></p>\s*<cuelay-video src="[^"?]+/ad.json">', sched)
    assert text.count("The ad, as it will play") == 1
    assert re.search(r'<p><b><span class="swatch" style="background:#\w+"></span> Bread</b></p>', text)
    played =await ui_at.get(f"{to}/ad.json?version={bread}")
    assert played.json()["video"] == BREAD
    assert json.loads(played.json()["adParameters"])["vars"] == {"price": "¥198"}
    assert (await ui_at.get(f"{to}/ad.json")).json()["video"] == USUAL
    for other in (cake, uuid4()):  # the advertiser's, but not on this line's schedule
        assert (await ui_at.get(f"{to}/ad.json?version={other}")).status_code == 404
    assert (await ui_at.post(f"{to}/stop", data={"ad_id": "junk"})).status_code == 404
    r = await ui_at.post(f"{to}/stop", data={"ad_id": str(ad)})
    assert r.status_code == 303 and r.headers["location"] == path
    text = await see(ui_at, path)
    assert "Stopped by the owner: Bread" in text and "Stop this ad" not in text
    async with pool.connection() as conn:
        assert await videos(conn, m.slot, MON) == [USUAL]


async def test_only_the_slots_owner_can(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 2))
        pending = await _sent(conn, m, [("day", after(3), 1)])
        bread = await version(conn, me, "Bread")
        ad = await ad_of(conn, bread)
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, MON, bread, AT)
    path = f"/inbox/{line.io_id}"
    for email in ("k@example.com", "b@example.com"):
        await as_user(pool, ui_at, email)
        for post, f in (
            (f"{path}/schedule", {"on": "0"}),
            (f"{path}/lines/{line.id}/stop", {"ad_id": str(ad)}),
            (f"/inbox/{pending.id}/accept", {"var:price": "¥198"}),
        ):
            assert (await ui_at.post(post, data=f)).status_code in (403, 404), (email, post)
    assert await approved(pool, m)
    async with pool.connection() as conn:
        assert await videos(conn, m.slot, MON) == [BREAD]


async def test_the_version_offered_is_the_ads_current_one(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        first = await version(conn, me, "Bread")
        ad = await ad_of(conn, first)
        await schedule.allow(conn, m.owner.id, me, True)
    async with pool.connection() as conn:  # made later
        await version(conn, me, "Bread", ad=ad, video="https://v.example/typo.mp4")
        # the first design put back: freezing it again makes the version already there current
        await conn.execute("update ads set current_version = %s where id = %s", (first, ad))
    await as_user(pool, ui_at, "b@example.com")
    text = await see(ui_at, f"/ios/{line.io_id}")
    assert offered(text, 0) == {"Usual ad": True, "Bread": False}
    assert f'value="{first}">Bread</button>' in text


async def test_an_older_version_still_set_is_told_from_the_new_one(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
    async with pool.connection() as conn:  # made later
        newer = await version(conn, me, "Bread", ad=await ad_of(conn, bread), video=CAKE)
    await as_user(pool, ui_at, "b@example.com")
    assert offered(await see(ui_at, f"/ios/{line.io_id}"), 0) == {
        "Usual ad": False, "Bread (older version)": True, "Bread": False,
    }  # fmt: skip
    async with pool.connection() as conn:  # both take turns: the older one can still be taken out
        await schedule.toggle(conn, me, line, 0, newer, AT)
    assert offered(await see(ui_at, f"/ios/{line.io_id}"), 0) == {
        "Usual ad": False, "Bread (older version)": True, "Bread": True,
    }  # fmt: skip


@pytest.mark.parametrize("status", ["closing", "suspended"])
async def test_nothing_new_goes_up_while_the_owner_cant_stop_it(
    pool: AsyncConnectionPool, status: str
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        await schedule.toggle(conn, me, line, 0, bread, AT)
        await conn.execute("update orgs set status = %s where id = %s", (status, m.owner.id))
        for change in (
            schedule.toggle(conn, me, line, 0, cake, AT),
            schedule.toggle(conn, me, line, MON, cake, AT),
        ):
            with pytest.raises(ScheduleError, match="isn't taking changes"):
                await change
        assert await videos(conn, m.slot, MON) == [BREAD]  # what was set plays on


async def test_a_stop_holds_though_the_advertiser_had_just_taken_the_ad_off(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread = await version(conn, me, "Bread")
        theirs = await ad_of(conn, await version(conn, m.kiosk.id, "Theirs"))
        await schedule.allow(conn, m.owner.id, me, True)
        for _ in range(2):  # a double click
            await schedule.stop(conn, m.owner.id, line, await ad_of(conn, bread), AT)
        with pytest.raises(ScheduleError, match="The owner stopped Bread."):
            await schedule.toggle(conn, me, line, 0, bread, AT)
        await schedule.stop(conn, m.owner.id, line, theirs, AT)  # another organisation's: nothing
        cur = await conn.execute(
            "select stopped_ads from bookings where id = %s", (line.booking_id,)
        )
        assert await cur.fetchone() == ([await ad_of(conn, bread)],)


async def test_a_set_takes_turns_usual_first_then_by_name(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        assert line.version_id
        for v in (cake, bread, line.version_id):
            await schedule.toggle(conn, me, line, 0, v, AT)
        s = await schedule.load(conn, line, AT)
        assert s and [c.name for c in s.on(MON)] == ["Untitled", "Bread", "Cake"]
        await schedule.toggle(conn, me, line, 0, bread, AT)  # a tap on a member takes it out
        s = await schedule.load(conn, line, AT)
        assert s and [c.name for c in s.on(MON)] == ["Untitled", "Cake"]
        await schedule.toggle(conn, me, line, 0, None, AT)
        s = await schedule.load(conn, line, AT)
        assert s and s.on(MON) == (s.usual,) and s.week == {}


async def test_a_dates_own_set_beats_its_weekdays_and_emptied_goes_back(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        for v in (bread, cake):
            await schedule.toggle(conn, me, line, 0, v, AT)
        # the date shows its weekday's set; a tap on Cake takes Cake out for that date only
        await schedule.toggle(conn, me, line, MON, cake, AT)
        s = await schedule.load(conn, line, AT)
        assert s and [c.name for c in s.on(MON)] == ["Bread"]
        assert [c.name for c in s.week[0]] == ["Bread", "Cake"]  # the weekday's is untouched
        await schedule.toggle(conn, me, line, MON, bread, AT)  # its own last one out
        s = await schedule.load(conn, line, AT)
        assert s and MON not in s.dates and [c.name for c in s.on(MON)] == ["Bread", "Cake"]
        # a weekday's only ad taken out of one date: that date plays the usual ad
        await schedule.toggle(conn, me, line, 1, bread, AT)
        await schedule.toggle(conn, me, line, after(1), bread, AT)
        s = await schedule.load(conn, line, AT)
        assert s and s.on(after(1)) == (s.usual,) and after(1) in s.dates
        # with no set on its weekday, a date's first tap starts its own, as a weekday's does
        await schedule.toggle(conn, me, line, after(2), cake, AT)
        s = await schedule.load(conn, line, AT)
        assert s and [c.name for c in s.on(after(2))] == ["Cake"]


async def test_a_stop_takes_the_ad_out_of_every_set(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        for when, v in ((0, bread), (0, cake), (after(1), bread)):
            await schedule.toggle(conn, me, line, when, v, AT)
        await schedule.stop(conn, m.owner.id, line, await ad_of(conn, bread), AT)
        s = await schedule.load(conn, line, AT)
        assert s and [c.name for c in s.on(MON)] == ["Cake"] and after(1) not in s.dates


async def test_several_chosen_show_as_taking_turns(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 1))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
    await as_user(pool, ui_at, "b@example.com")
    to = f"/ios/{line.io_id}/lines/{line.id}/week"
    for v in (bread, cake):
        assert (await ui_at.post(to, data={"weekday": 0, "version_id": str(v)})).status_code == 303
    text = await see(ui_at, f"/ios/{line.io_id}")
    assert offered(text, 0) == {"Usual ad": False, "Bread": True, "Cake": True}
    plan = re.search(r'<table class="sales plan".*?</table>', text, re.S)
    assert plan
    # a day shows a colour per ad, not names; the legend names the colours
    cell = re.search(r'<button type="button" class="day" popovertarget="day-[^"]+">(.*?)<span class="sr">', plan[0], re.S)  # noqa: E501
    assert cell and "Bread" not in cell[1]
    assert cell[1].count('class="swatch" style="background:') == 2
    legend = re.search(r'<ul class="legend">(.*?)</ul>', text, re.S)
    assert legend and [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<li>(.*?)</li>", legend[1], re.S)] == ["Usual ad", "Bread", "Cake"]  # noqa: E501


async def test_a_days_set_plays_in_turns(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("week", MON, 2))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        assert line.version_id
        await schedule.toggle(conn, me, line, after(7), cake, AT)  # before Mondays had a set
        for v in (cake, bread, line.version_id):
            await schedule.toggle(conn, me, line, 0, v, AT)
        [ad] = await ads_today(conn, m.slot.id, MON)
        assert [t["video"] for t in ad["turns"]] == [USUAL, BREAD, CAKE]
        assert ad["video"] == USUAL and "ad" not in ad["turns"][0] and "ad" in ad["turns"][1]
        assert all(t["booking"] == ad["booking"] for t in ad["turns"])
        [one] = await ads_today(conn, m.slot.id, after(7))  # the date's own set: one, no turns
        assert one["video"] == CAKE and "turns" not in one


async def test_a_page_slot_plays_a_sets_first(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    m = await market(pool)
    me = m.advertiser.id
    async with pool.connection() as conn:
        [line] = await bought(conn, m, ("day", MON, 1))
        bread, cake = await version(conn, me, "Bread"), await version(conn, me, "Cake")
        await schedule.allow(conn, m.owner.id, me, True)
        for v in (cake, bread):
            await schedule.toggle(conn, me, line, 0, v, AT)
    noon = datetime(2026, 12, 7, 3, tzinfo=UTC)  # Monday, 12:00 in Tokyo
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN), now=noon) as http:
        [ad] = (await http.get(f"/slot/{m.slot.id}")).json()["ads"]
    assert ad["video"] == BREAD and "turns" not in ad
