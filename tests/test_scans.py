import asyncio
import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel.bookings import Offer, ads_today, book, cancel
from promoreel.creatives import get_creative, ingest
from promoreel.media import Media
from promoreel.push import Scanned
from promoreel.coupons import record_uses
from promoreel.integrations import Integration, create_integration
from promoreel.scans import (
    AnswersError,
    Claim,
    ScanClaimedError,
    ScanExpiredError,
    ScanNotClaimedError,
    ScanNotFoundError,
    answer_scan,
    claim,
    lookup,
    scan,
    scan_counts,
    with_short_links,
)
from helpers import paired
from promoreel.slots import create_slot
from exports import creative, make_export, vast
from helpers import as_screen
from test_push import listening

ORIGIN = "http://promoreel.test"
DAY = date(2026, 11, 21)
QR: dict[str, Any] = {
    "id": "qr",
    "content": {"kind": "qr", "color": "#000000", "background": "#ffffff"},
}


def qr_creative(**qr: Any) -> dict[str, Any]:
    c = creative()
    c["layers"].append({**QR, **qr})
    return c


def qr_of(ad: dict[str, Any]) -> dict[str, Any]:
    return next(layer for layer in ad["creative"]["layers"] if layer["id"] == "qr")


async def booked(
    conn: AsyncConnection, tmp: Path, c: dict[str, Any], click: str = "https://advertiser.example/"
) -> tuple[UUID, dict[str, Any]]:
    """A slot with one booking of `c` today; returns the slot and today's ad."""
    slot = await create_slot(conn, "Checkout")
    overlay, tag = make_export(tmp, c, vast_xml=vast(click=click))
    cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
    await book(conn, slot.id, cr.sha256, DAY, DAY)
    return slot.id, (await ads_today(conn, slot.id, DAY))[0]


async def a_screen(conn: AsyncConnection, slot: UUID) -> UUID:
    await as_screen(conn, slot)
    screen, _ = await paired(conn, slot, "Till")
    return screen.id


OFFER = Offer("10% off Pocky", "POCKY10")


async def member_slot(
    conn: AsyncConnection,
    tmp: Path,
    scan_page: str = "https://shop.example/scan",
    offer: Offer | None = OFFER,
) -> tuple[UUID, UUID, dict[str, Any]]:
    """An owner's slot with one screen and a QR booking with an offer: (owner, screen, ad)."""
    r, _ = await create_integration(conn, "Maruetsu", scan_page)
    slot = await create_slot(conn, "Checkout", integration_id=r.id)
    overlay, tag = make_export(tmp, qr_creative(), vast_xml=vast(click="https://advertiser.example/"))
    cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
    await book(conn, slot.id, cr.sha256, DAY, DAY, offer)
    return r.id, await a_screen(conn, slot.id), (await ads_today(conn, slot.id, DAY))[0]


async def scanned_at(
    conn: AsyncConnection, ad: dict[str, Any], screen: UUID, at: datetime | None = None
) -> str:
    """Scans the QR the screen is served, at `at` if given; returns where the phone is sent."""
    served = await with_short_links(conn, ad, ORIGIN, screen)
    location = await scan(conn, code_of(qr_of(served)["click"]["url"]), at)
    assert location
    return location


def scan_id(location: str) -> str:
    return parse_qs(urlsplit(location).query)["scan"][0]


def code_of(url: str) -> str:
    assert url.startswith(f"{ORIGIN}/q/")
    return url.removeprefix(f"{ORIGIN}/q/")


async def test_qr_gets_a_short_link_to_the_click_through(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(conn, tmp_path, qr_creative())
        served = await with_short_links(conn, ad, ORIGIN, await a_screen(conn, slot))
        assert await scan(conn, code_of(qr_of(served)["click"]["url"])) == "https://advertiser.example/"


async def test_qr_with_its_own_url_links_there(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(
            conn, tmp_path, qr_creative(click={"url": "https://advertiser.example/qr"})
        )
        served = await with_short_links(conn, ad, ORIGIN, await a_screen(conn, slot))
        assert (
            await scan(conn, code_of(qr_of(served)["click"]["url"])) == "https://advertiser.example/qr"
        )


async def test_short_links_are_stable(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(conn, tmp_path, qr_creative())
        screen = await a_screen(conn, slot)
        a = await with_short_links(conn, ad, ORIGIN, screen)
        b = await with_short_links(conn, ad, ORIGIN, screen)
        assert qr_of(a)["click"]["url"] == qr_of(b)["click"]["url"]
        cur = await conn.execute("select count(*) from short_links")
        assert await cur.fetchone() == (1,)
        cur = await conn.execute("select creative from bookings")
        row = await cur.fetchone()
        assert row
        stored = await get_creative(conn, row[0])
        assert stored
        assert "click" not in next(lr for lr in stored.creative["layers"] if lr["id"] == "qr")
        assert "click" not in qr_of(ad)  # the input is not changed either


async def test_qr_without_destination_is_untouched(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(conn, tmp_path, qr_creative())
        ad = {**ad, "clickThrough": None}
        served = await with_short_links(conn, ad, ORIGIN, await a_screen(conn, slot))
        assert qr_of(served) == qr_of(ad)


async def test_scan_counts_per_booking(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(conn, tmp_path / "a", qr_creative())
        cur = await conn.execute("select creative from bookings")
        row = await cur.fetchone()
        assert row
        second = await book(conn, slot, row[0], DAY, DAY)
        served = await with_short_links(conn, ad, ORIGIN, await a_screen(conn, slot))
        await scan(conn, code_of(qr_of(served)["click"]["url"]))
        counts = await scan_counts(conn, slot)
        assert [(c.booking, c.scans) for c in counts] == [(UUID(ad["booking"]), 1), (second, 0)]
        assert (counts[0].first, counts[0].last) == (DAY, DAY)
        assert await scan(conn, "nope") is None


async def test_links_are_per_screen(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(conn, tmp_path, qr_creative())
        one, two = await a_screen(conn, slot), await a_screen(conn, slot)
        a = qr_of(await with_short_links(conn, ad, ORIGIN, one))["click"]["url"]
        b = qr_of(await with_short_links(conn, ad, ORIGIN, two))["click"]["url"]
        assert a != b
        assert qr_of(await with_short_links(conn, ad, ORIGIN, one))["click"]["url"] == a
        cur = await conn.execute("select count(*) from short_links")
        assert await cur.fetchone() == (2,)


async def test_owner_scan_goes_to_the_scan_page(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        _, screen, ad = await member_slot(conn, tmp_path / "a")
        location = await scanned_at(conn, ad, screen)
        assert location == f"https://shop.example/scan?scan={scan_id(location)}"
        assert len(scan_id(location)) == 22
        _, screen, ad = await member_slot(
            conn, tmp_path / "b", "https://shop.example/scan?src=promoreel"
        )
        location = await scanned_at(conn, ad, screen)
        assert location == f"https://shop.example/scan?src=promoreel&scan={scan_id(location)}"


async def test_scan_without_owner_or_screen_goes_to_the_advertiser(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, ad = await booked(conn, tmp_path, qr_creative())
        assert await scanned_at(conn, ad, await a_screen(conn, slot)) == "https://advertiser.example/"
        await conn.execute(
            "insert into short_links (code, booking_id, destination) "
            "values ('m2link', %s, 'https://advertiser.example/m2')",
            (ad["booking"],),
        )
        assert await scan(conn, "m2link") == "https://advertiser.example/m2"
        assert [c.scans for c in await scan_counts(conn, slot)] == [2]


async def test_claim_returns_the_offer_and_notifies_once(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        # Claimed two minutes after the scan: the screen hears how long ago, to tell the play.
        await conn.execute(
            "update scans set at = now() - interval '120 seconds' where public_id = %s", (sid,)
        )
    expected = (UUID(ad["booking"]), OFFER, "https://advertiser.example/")

    def fields(c: Claim) -> tuple[UUID, Offer | None, str]:
        return c.booking, c.offer, c.destination

    async with listening(db_url) as q:
        async with pool.connection() as conn:
            assert fields(await claim(conn, owner, sid, "m-1")) == expected
        got = await asyncio.wait_for(q.get(), 2)
        assert isinstance(got, Scanned)
        assert (got.screen_id, got.booking_id) == (screen, UUID(ad["booking"]))
        assert 120 <= got.age < 125
        async with pool.connection() as conn:
            assert fields(await claim(conn, owner, sid, "m-1")) == expected
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 0.3)
        async with pool.connection() as conn:
            with pytest.raises(ScanClaimedError):
                await claim(conn, owner, sid, "m-2")


async def test_rolled_back_claim_notifies_nothing(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            async with conn.transaction(force_rollback=True):
                await claim(conn, owner, sid, "m-1")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 0.3)


async def test_claim_refuses_other_owners_and_old_scans(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path / "a")
        other, _, _ = await member_slot(conn, tmp_path / "b")
        sid = scan_id(await scanned_at(conn, ad, screen))
        with pytest.raises(ScanNotFoundError):
            await claim(conn, other, sid, "m-1")
        with pytest.raises(ScanNotFoundError):
            await claim(conn, owner, "nope", "m-1")
        await cancel(conn, UUID(ad["booking"]))
        assert (await claim(conn, owner, sid, "m-1")).offer == OFFER
        old = scan_id(await scanned_at(conn, ad, screen))
        await conn.execute(
            "update scans set at = now() - interval '16 minutes' where public_id = %s", (old,)
        )
        with pytest.raises(ScanExpiredError):
            await claim(conn, owner, old, "m-2")


async def test_lookup(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path / "a")
        other, _, _ = await member_slot(conn, tmp_path / "b")
        sid = scan_id(await scanned_at(conn, ad, screen))
        assert await lookup(conn, owner, sid) == (UUID(ad["booking"]), "https://advertiser.example/")
        assert await lookup(conn, other, sid) is None


async def test_scan_counts_members(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        await scanned_at(conn, ad, screen)
        one = await claim(conn, owner, sid, "m-1")
        cur = await conn.execute("select slot_id from bookings where id = %s", (ad["booking"],))
        row = await cur.fetchone()
        assert row
        [c] = await scan_counts(conn, row[0])
        assert (c.scans, c.members, c.used, c.amount) == (2, 1, 0, None)
        two = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-2")
        assert one.coupon and two.coupon
        r = Integration(owner, "Maruetsu", "https://shop.example/scan")
        at = datetime.now(UTC).isoformat()
        uses: list[object] = [
            {"code": one.coupon.code, "at": at, "amount": 480},
            {"code": two.coupon.code, "at": at},
        ]
        await record_uses(conn, r, uses)
        [c] = await scan_counts(conn, row[0])
        assert (c.scans, c.members, c.used, c.amount) == (3, 2, 2, 480)


COUPON = "[2-9A-HJ-NP-Z]{6}"


async def test_claim_issues_one_coupon(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        c = await claim(conn, owner, sid, "m-1")
        assert c.coupon and re.fullmatch(f"POCKY10-{COUPON}", c.coupon.code)
        assert (await claim(conn, owner, sid, "m-1")).coupon == c.coupon
        cur = await conn.execute(
            "select coupon_until - member_at from scans where public_id = %s", (sid,)
        )
        assert await cur.fetchone() == (timedelta(days=14),)
        other = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-2")
        assert other.coupon and other.coupon.code != c.coupon.code


async def test_a_drawn_code_in_use_is_drawn_again(
    pool: AsyncConnectionPool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    draws = iter(["AAAAAA", "AAAAAA", "BBBBBB"])
    monkeypatch.setattr("promoreel.coupons.draw", lambda: next(draws))
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        one = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        two = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-2")
        assert one.coupon and one.coupon.code == "POCKY10-AAAAAA"
        assert two.coupon and two.coupon.code == "POCKY10-BBBBBB"


async def test_no_offer_no_coupon_and_no_code_suffix_alone(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path / "a", offer=None)
        sid = scan_id(await scanned_at(conn, ad, screen))
        assert (await claim(conn, owner, sid, "m-1")).coupon is None
        owner, screen, ad = await member_slot(conn, tmp_path / "b", offer=Offer("10% off"))
        c = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        assert c.coupon and re.fullmatch(COUPON, c.coupon.code)


async def members_of(conn: AsyncConnection, ad: dict[str, Any]) -> tuple[int, int]:
    """The booking's (scans, members) from the report."""
    cur = await conn.execute("select slot_id from bookings where id = %s", (ad["booking"],))
    row = await cur.fetchone()
    assert row
    [c] = [c for c in await scan_counts(conn, row[0]) if str(c.booking) == ad["booking"]]
    return c.scans, c.members


async def test_a_members_repeat_scan_gets_their_first_coupon(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        a = scan_id(await scanned_at(conn, ad, screen))
        first = await claim(conn, owner, a, "m-1")
        again = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        assert first.coupon and again.coupon == first.coupon
        assert await members_of(conn, ad) == (2, 1)
        other = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-2")
        assert other.coupon and other.coupon.code != first.coupon.code
        assert await members_of(conn, ad) == (3, 2)
        cur = await conn.execute("select member_token from scans where public_id = %s", (a,))
        key = hashlib.sha256(f"{ad['booking']}:m-1".encode()).hexdigest()
        assert await cur.fetchone() == (key,)


async def test_a_repeat_claim_tells_the_screen(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        again = scan_id(await scanned_at(conn, ad, screen))
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            await claim(conn, owner, again, "m-1")
        got = await asyncio.wait_for(q.get(), 2)
        assert isinstance(got, Scanned) and got.booking_id == UUID(ad["booking"])


async def test_one_token_on_two_bookings_gets_two_coupons(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path / "a")
        cur = await conn.execute("select slot_id from bookings where id = %s", (ad["booking"],))
        row = await cur.fetchone()
        assert row
        overlay, tag = make_export(
            tmp_path / "b", qr_creative(), vast_xml=vast(mp4="https://cdn.example/b.mp4")
        )
        cr = await ingest(conn, Media(tmp_path / "media", ORIGIN), overlay, tag)
        await book(conn, row[0], cr.sha256, DAY, DAY, OFFER)
        [_, ad2] = await ads_today(conn, row[0], DAY)
        one = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        two = await claim(conn, owner, scan_id(await scanned_at(conn, ad2, screen)), "m-1")
        assert one.coupon and two.coupon and one.coupon.code != two.coupon.code
        assert await members_of(conn, ad) == (1, 1)
        assert await members_of(conn, ad2) == (1, 1)


async def test_a_repeat_claim_without_an_offer_has_no_coupon(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path, offer=None)
        for _ in range(2):
            c = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
            assert c.coupon is None
        assert await members_of(conn, ad) == (2, 1)


async def test_a_stale_repeat_claim_is_expired(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        old = scan_id(await scanned_at(conn, ad, screen))
        await conn.execute(
            "update scans set at = now() - interval '16 minutes' where public_id = %s", (old,)
        )
        with pytest.raises(ScanExpiredError):
            await claim(conn, owner, old, "m-1")


async def test_concurrent_claims_by_one_member_issue_one_coupon(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        ids = [scan_id(await scanned_at(conn, ad, screen)) for _ in range(2)]

    async def claimed(sid: str) -> Claim:
        async with pool.connection() as conn:
            c = await claim(conn, owner, sid, "m-1")
            await asyncio.sleep(0.2)  # hold the transaction open, as a slow commit would
            return c

    a, b = await asyncio.gather(*(claimed(i) for i in ids))
    assert a.coupon and a.coupon == b.coupon
    async with pool.connection() as conn:
        cur = await conn.execute("select count(distinct coupon_code) from scans")
        assert await cur.fetchone() == (1,)


async def test_a_retry_of_a_repeat_claim_answers_the_first_coupon(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        first = await claim(conn, owner, scan_id(await scanned_at(conn, ad, screen)), "m-1")
        repeat = scan_id(await scanned_at(conn, ad, screen))
        await claim(conn, owner, repeat, "m-1")
        assert first.coupon and (await claim(conn, owner, repeat, "m-1")).coupon == first.coupon


async def test_a_repeat_from_an_earlier_transaction_still_finds_the_coupon(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        s1, s2, s3 = [scan_id(await scanned_at(conn, ad, screen)) for _ in range(3)]
    async with pool.connection() as early:
        await early.execute("select 1")  # its transaction, and so its now(), starts first
        async with pool.connection() as late:
            first = await claim(late, owner, s1, "m-1")
        await claim(early, owner, s2, "m-1")
    async with pool.connection() as conn:
        assert first.coupon and (await claim(conn, owner, s3, "m-1")).coupon == first.coupon


async def test_a_survey_scan_goes_to_the_survey_page(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout")
        card = {
            "id": "q",
            "content": {"kind": "card", "question": "Tried it?", "choices": ["A", "B"]},
        }
        c = qr_creative()
        c["layers"].append(card)
        overlay, tag = make_export(tmp_path, c, vast_xml=vast(click="https://advertiser.example/"))
        cr = await ingest(conn, Media(tmp_path / "media", ORIGIN), overlay, tag)
        await book(conn, slot.id, cr.sha256, DAY, DAY, survey=True)
        ad = (await ads_today(conn, slot.id, DAY))[0]
        location = await scanned_at(conn, ad, await a_screen(conn, slot.id))
        cur = await conn.execute("select public_id from scans")
        assert location == f"/s/{(await cur.fetchone() or [''])[0]}"


CARD = {"id": "q", "content": {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}}


async def survey_member_slot(
    conn: AsyncConnection, tmp: Path, offer: Offer = OFFER
) -> tuple[UUID, UUID, dict[str, Any]]:
    """`member_slot`'s, with a question card and booked as a survey: (owner, screen, ad)."""
    r, _ = await create_integration(conn, "Maruetsu", "https://shop.example/scan")
    slot = await create_slot(conn, "Checkout", integration_id=r.id)
    c = qr_creative()
    c["layers"].append(CARD)
    overlay, tag = make_export(tmp, c, vast_xml=vast(click="https://advertiser.example/"))
    cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
    await book(conn, slot.id, cr.sha256, DAY, DAY, offer, survey=True)
    return r.id, await a_screen(conn, slot.id), (await ads_today(conn, slot.id, DAY))[0]


async def test_an_owner_survey_scan_goes_to_the_scan_page(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        _, screen, ad = await survey_member_slot(conn, tmp_path)
        location = await scanned_at(conn, ad, screen)
    assert location.startswith("https://shop.example/scan?scan=")


async def answer_rows(conn: AsyncConnection) -> list[tuple[Any, ...]]:
    cur = await conn.execute("select booking_id, card, choice, scan_id from answers order by id")
    return await cur.fetchall()


async def row_of(conn: AsyncConnection, sid: str) -> int:
    cur = await conn.execute("select id from scans where public_id = %s", (sid,))
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_a_first_claim_asks_and_issues_nothing(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            c = await claim(conn, owner, sid, "m-1")
        assert c.coupon is None and c.offer == OFFER
        assert [(x.card, x.text, x.choices) for x in c.questions or []] == [
            ("q", "Tried it?", ["Yes", "No"])
        ]
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 0.3)
    async with pool.connection() as conn:
        cur = await conn.execute("select count(coupon_code), count(member_token) from scans")
        assert await cur.fetchone() == (0, 1)


async def test_the_answer_issues_the_coupon_and_tells_the_screen(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        await claim(conn, owner, sid, "m-1")
    async with listening(db_url) as q:
        async with pool.connection() as conn:
            c = await answer_scan(conn, owner, sid, "m-1", {"q": "1"})
        assert c.coupon and c.coupon.code.startswith("POCKY10-") and c.questions == []
        got = await asyncio.wait_for(q.get(), 2)
        assert isinstance(got, Scanned) and got.screen_id == screen
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(q.get(), 0.3)
    async with pool.connection() as conn:
        assert await answer_rows(conn) == [
            (UUID(ad["booking"]), "q", "1", await row_of(conn, sid))
        ]


async def test_a_retry_returns_the_same_coupon(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        await claim(conn, owner, sid, "m-1")
        first = await answer_scan(conn, owner, sid, "m-1", {"q": "1"})
        again = await answer_scan(conn, owner, sid, "m-1", {"q": "2"})
        assert first.coupon and again.coupon == first.coupon
        await conn.execute("update scans set at = now() - interval '16 minutes'")
        late = await answer_scan(conn, owner, sid, "m-1", {})
        assert late.coupon == first.coupon and late.questions == []
        assert [r[2] for r in await answer_rows(conn)] == ["1"]


async def test_answering_on_a_later_scan(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        a, b = [scan_id(await scanned_at(conn, ad, screen)) for _ in range(2)]
        assert (await claim(conn, owner, a, "m-1")).questions
        assert (await claim(conn, owner, b, "m-1")).questions
        on_b = await answer_scan(conn, owner, b, "m-1", {"q": "2"})
        assert on_b.coupon
        again = await claim(conn, owner, a, "m-1")
        assert again.coupon == on_b.coupon and again.questions == []
        assert [r[3] for r in await answer_rows(conn)] == [await row_of(conn, b)]
        assert await members_of(conn, ad) == (2, 1)


async def test_answer_refusals(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path / "survey")
        other, _ = await create_integration(conn, "Other mart", "https://other.example/scan")
        sid = scan_id(await scanned_at(conn, ad, screen))
        with pytest.raises(ScanNotFoundError):
            await answer_scan(conn, owner, "nope", "m-1", {"q": "1"})
        with pytest.raises(ScanNotClaimedError):
            await answer_scan(conn, owner, sid, "m-1", {"q": "1"})
        await claim(conn, owner, sid, "m-1")
        with pytest.raises(ScanNotFoundError):
            await answer_scan(conn, other.id, sid, "m-1", {"q": "1"})
        with pytest.raises(ScanNotClaimedError):
            await answer_scan(conn, owner, sid, "m-2", {"q": "1"})
        await conn.execute("update scans set at = now() - interval '16 minutes'")
        with pytest.raises(ScanExpiredError):
            await answer_scan(conn, owner, sid, "m-1", {"q": "1"})
        plain_r, plain_screen, plain_ad = await member_slot(conn, tmp_path / "plain")
        plain = scan_id(await scanned_at(conn, plain_ad, plain_screen))
        await claim(conn, plain_r, plain, "m-1")
        with pytest.raises(ScanNotClaimedError, match="asks no question"):
            await answer_scan(conn, plain_r, plain, "m-1", {"q": "1"})
        assert await answer_rows(conn) == []


async def test_bad_answers_are_400_and_store_nothing(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        await claim(conn, owner, sid, "m-1")
        bads: list[object] = [{}, {"q": "1", "x": "1"}, {"q": "0"}, {"q": "3"}, {"q": "skip"}]
        bads += [{"q": 1}, {"q": "01"}, [], None]
        for bad in bads:
            with pytest.raises(AnswersError):
                await answer_scan(conn, owner, sid, "m-1", bad)
        cur = await conn.execute("select count(coupon_code) from scans")
        assert await answer_rows(conn) == [] and await cur.fetchone() == (0,)
        assert (await answer_scan(conn, owner, sid, "m-1", {"q": "2"})).coupon


async def test_concurrent_answers_issue_one_coupon(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        ids = [scan_id(await scanned_at(conn, ad, screen)) for _ in range(2)]
        for i in ids:
            await claim(conn, owner, i, "m-1")

    async def answered(sid: str) -> Claim:
        async with pool.connection() as conn:
            c = await answer_scan(conn, owner, sid, "m-1", {"q": "1"})
            await asyncio.sleep(0.2)  # hold the transaction open, as a slow commit would
            return c

    a, b = await asyncio.gather(*(answered(i) for i in ids))
    assert a.coupon and a.coupon == b.coupon
    async with pool.connection() as conn:
        assert len(await answer_rows(conn)) == 1
        cur = await conn.execute("select count(distinct coupon_code) from scans")
        assert await cur.fetchone() == (1,)


async def test_a_stale_retry_is_expired_until_answered(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    """A reload 20 minutes later must not ask a question whose answer would be refused."""
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen))
        assert (await claim(conn, owner, sid, "m-1")).questions
        await conn.execute("update scans set at = now() - interval '20 minutes'")
        with pytest.raises(ScanExpiredError):
            await claim(conn, owner, sid, "m-1")


PAST = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)


async def test_a_scan_claimed_at_its_own_past_time_is_fresh(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen, PAST))
        later = PAST + timedelta(minutes=1)
        c = await claim(conn, owner, sid, "m-1", later)
        assert c.coupon and c.coupon.until == later + timedelta(days=OFFER.days)
        cur = await conn.execute("select at, member_at from scans where public_id = %s", (sid,))
        assert await cur.fetchone() == (PAST, later)


async def test_a_claim_16_minutes_after_a_past_scan_has_expired(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen, PAST))
        with pytest.raises(ScanExpiredError):
            await claim(conn, owner, sid, "m-1", PAST + timedelta(minutes=16))


async def test_answers_given_at_a_past_time_issue_the_coupon_then(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        owner, screen, ad = await survey_member_slot(conn, tmp_path)
        sid = scan_id(await scanned_at(conn, ad, screen, PAST))
        at = PAST + timedelta(minutes=2)
        await claim(conn, owner, sid, "m-1", at)
        c = await answer_scan(conn, owner, sid, "m-1", {"q": "1"}, at)
        assert c.coupon and c.coupon.until == at + timedelta(days=OFFER.days)
        cur = await conn.execute("select at from answers")
        assert await cur.fetchall() == [(at,)]
