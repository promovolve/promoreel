import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fake_stripe import PAY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import assets
from promoreel.ads import create_ad, freeze
from promoreel.r2 import R2
from test_ads import _org  # pyright: ignore[reportPrivateUsage]
from test_assets import Stub
from promoreel.bookings import (
    BookingError,
    Offer,
    ads_today,
    book,
    cancel,
    check_options,
    merge_vars,
    today_in,
)
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.integrations import create_integration
from promoreel.slots import create_slot
from exports import creative, make_export, vast

D20, D22 = date(2026, 11, 20), date(2026, 11, 22)


async def a_creative(conn: AsyncConnection, tmp: Path, mp4: str = "https://cdn.example/a.mp4"):
    overlay, tag = make_export(tmp, vast_xml=vast(mp4=mp4))
    return await ingest(conn, Media(tmp / "media", "http://media.test"), overlay, tag)


def videos(ads: list[dict[str, Any]]) -> list[str]:
    return [a["video"] for a in ads]


async def test_booked_range_is_served_inclusive(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, D20, D22)
        ads = await ads_today(conn, slot.id, D20)
        assert ads == [
            {
                "booking": str(booking),
                "video": c.video_url,
                "clickThrough": c.click_through,
                "adParameters": c.ad_parameters,
                "creative": c.creative,
            }
        ]
        assert len(await ads_today(conn, slot.id, D22)) == 1
        assert await ads_today(conn, slot.id, date(2026, 11, 19)) == []
        assert await ads_today(conn, slot.id, date(2026, 11, 23)) == []
        assert ads[0]["creative"]["layers"][2] == creative()["layers"][2]


async def test_cancelled_is_not_served(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, D20, D22)
        await cancel(conn, booking)
        assert await ads_today(conn, slot.id, D20) == []
        with pytest.raises(BookingError):
            await cancel(conn, booking)


async def test_two_bookings_both_served_in_order(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        a = await a_creative(conn, tmp_path / "a", "https://cdn.example/a.mp4")
        b = await a_creative(conn, tmp_path / "b", "https://cdn.example/b.mp4")
        await book(conn, slot.id, a.sha256, D20, D22)
        await book(conn, slot.id, b.sha256, D20, D20)
        assert videos(await ads_today(conn, slot.id, D20)) == [a.video_url, b.video_url]
        other = await create_slot(conn, "Drinks")
        assert await ads_today(conn, other.id, D20) == []


def test_today_in_the_slots_timezone() -> None:
    late = datetime(2026, 11, 21, 23, 0, tzinfo=UTC)
    assert today_in("Asia/Tokyo", late) == date(2026, 11, 22)
    assert today_in("UTC", late) == date(2026, 11, 21)


async def test_book_refuses_unknown_slot_creative_and_reversed_dates(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        with pytest.raises(BookingError, match="slot"):
            await book(conn, uuid4(), c.sha256, D20, D22)
        with pytest.raises(BookingError, match="creative"):
            await book(conn, slot.id, "0" * 64, D20, D22)
        with pytest.raises(BookingError, match="before"):
            await book(conn, slot.id, c.sha256, D22, D20)


async def test_offer_is_stored_and_never_served(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout")
        c = await a_creative(conn, tmp_path)
        day = date(2026, 11, 21)
        b = await book(conn, slot.id, c.sha256, day, day, offer=Offer("10% off Pocky", "POCKY10"))
        cur = await conn.execute(
            "select offer_title, offer_code from bookings where id = %s", (b,)
        )
        assert await cur.fetchone() == ("10% off Pocky", "POCKY10")
        served = json.dumps(await ads_today(conn, slot.id, day))
        assert "offer" not in served and "POCKY10" not in served
        with pytest.raises(BookingError):
            await book(conn, slot.id, c.sha256, day, day, offer=Offer("  "))
        blank = await book(conn, slot.id, c.sha256, day, day, offer=Offer("Free gift", "  "))
        cur = await conn.execute("select offer_code from bookings where id = %s", (blank,))
        assert await cur.fetchone() == (None,)


async def test_offer_code_is_till_safe(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot = (await create_slot(conn, "Checkout")).id
        sha = (await a_creative(conn, tmp_path)).sha256
        b = await book(conn, slot, sha, D20, D20, Offer("10% off", "pocky-10", 30))
        cur = await conn.execute(
            "select offer_code, coupon_days from bookings where id = %s", (b,)
        )
        assert await cur.fetchone() == ("POCKY-10", 30)
        for code in ("POCKY 10", "ポッキー", "A" * 17, "P_10"):
            with pytest.raises(BookingError):
                await book(conn, slot, sha, D20, D20, Offer("10% off", code))
        for days in (0, 366):
            with pytest.raises(BookingError):
                await book(conn, slot, sha, D20, D20, Offer("10% off", None, days))


async def test_ads_today_carry_promoreel_answer_and_views_links(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, D20, D22)
        [ad] = await ads_today(conn, slot.id, D20, Media(tmp_path, "http://promoreel.test/"))
        params = json.loads(ad["adParameters"])
        link = f"http://promoreel.test/a/{booking}?card={{card}}&choice={{choice}}"
        assert params["answers"] == link
        assert params["skipOffset"] == 5  # the tag's own keys stay
        assert ad["views"] == f"http://promoreel.test/v/{booking}"
        assert ad["track"] == f"http://promoreel.test/p/{booking}"


async def test_ads_today_replace_a_tags_own_answer_link_and_survive_bad_json(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, D20, D22)
        media = Media(tmp_path, "http://promoreel.test")
        link = f"http://promoreel.test/a/{booking}?card={{card}}&choice={{choice}}"
        for stored, want in [
            (
                '{"answers":"https://vendor.example/x?c={choice}","vars":{"n":"ü"}}',
                {"answers": link, "vars": {"n": "ü"}},
            ),
            ("not json", {"answers": link}),
            ("[1]", {"answers": link}),
        ]:
            await conn.execute(
                "update creatives set ad_parameters = %s where sha256 = %s", (stored, c.sha256)
            )
            [ad] = await ads_today(conn, slot.id, D20, media)
            assert json.loads(ad["adParameters"]) == want


async def test_ads_today_without_an_origin_add_no_links(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        await book(conn, slot.id, c.sha256, D20, D22)
        for media in [None, Media(tmp_path, "")]:
            [ad] = await ads_today(conn, slot.id, D20, media)
            assert "views" not in ad and "track" not in ad
            assert ad["adParameters"] == c.ad_parameters


async def test_a_bookings_vars_override_the_ads_defaults(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        await conn.execute(
            "update creatives set ad_parameters = %s where sha256 = %s",
            ('{"vars":{"price":"¥250","until":"12/31"}}', c.sha256),
        )
        await book(conn, slot.id, c.sha256, D20, D22, vars={"price": "¥198"})
        for media in [None, Media(tmp_path, "http://promoreel.test")]:
            [ad] = await ads_today(conn, slot.id, D20, media)
            want = {"price": "¥198", "until": "12/31"}
            assert json.loads(ad["adParameters"])["vars"] == want


def test_merge_vars() -> None:
    assert merge_vars("not json", {}) == "not json"
    assert json.loads(merge_vars('{"vars":[1],"k":1}', {"a": "b"})) == {"vars": {"a": "b"}, "k": 1}
    assert json.loads(merge_vars("[1]", {"a": "b"})) == {"vars": {"a": "b"}}


async def test_check_options_refuses_a_coupon_without_an_owner_only_when_strict(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        c = await a_creative(conn, tmp_path)
        await check_options(conn, None, c.sha256, Offer("10% off"), False)
        with pytest.raises(BookingError, match="member integration"):
            await check_options(conn, None, c.sha256, Offer("10% off"), False, strict=True)


CARD = {"id": "q", "content": {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}}
QR = {"id": "qr", "content": {"kind": "qr", "color": "#000000", "background": "#ffffff"}}


async def survey_creative(
    conn: AsyncConnection,
    tmp: Path,
    *layers: dict[str, Any],
    click: str = "https://advertiser.example/",
) -> str:
    """The sha of an ingested creative with `layers` added to the sample's."""
    tmp.mkdir(parents=True, exist_ok=True)
    c = creative()
    overlay, tag = make_export(
        tmp, creative(layers=[*c["layers"], *layers]), vast_xml=vast(click=click)
    )
    return (await ingest(conn, Media(tmp / "media", "http://media.test"), overlay, tag)).sha256


async def test_a_survey_booking_is_stored(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot = (await create_slot(conn, "Checkout")).id
        sha = await survey_creative(conn, tmp_path, CARD, QR)
        survey = await book(conn, slot, sha, D20, D22, survey=True)
        plain = await book(conn, slot, sha, D20, D22)
        cur = await conn.execute("select id, survey from bookings")
        assert dict(await cur.fetchall()) == {survey: True, plain: False}


async def test_survey_refusals(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot = (await create_slot(conn, "Checkout")).id
        both = await survey_creative(conn, tmp_path / "both", CARD, QR)
        with pytest.raises(BookingError, match="survey or an offer"):
            await book(conn, slot, both, D20, D22, Offer("10% off"), survey=True)
        r, _ = await create_integration(conn, "Maruetsu", "https://shop.example/scan")
        theirs = (await create_slot(conn, "Till", integration_id=r.id)).id
        with pytest.raises(BookingError, match="needs an offer"):
            await book(conn, theirs, both, D20, D22, survey=True)
        await book(conn, theirs, both, D20, D22, Offer("10% off"), survey=True)
        empty = {"id": "e", "content": {"kind": "card", "question": "Nothing?"}}
        unaskable = await survey_creative(conn, tmp_path / "unaskable", empty, QR)
        with pytest.raises(BookingError, match="question card"):
            await book(conn, slot, unaskable, D20, D22, survey=True)
        no_card = await survey_creative(conn, tmp_path / "no-card", QR)
        with pytest.raises(BookingError, match="question card"):
            await book(conn, slot, no_card, D20, D22, survey=True)
        no_qr = await survey_creative(conn, tmp_path / "no-qr", CARD)
        with pytest.raises(BookingError, match="QR code"):
            await book(conn, slot, no_qr, D20, D22, survey=True)
        nowhere = await survey_creative(conn, tmp_path / "nowhere", CARD, QR, click="")
        with pytest.raises(BookingError, match="QR code"):
            await book(conn, slot, nowhere, D20, D22, survey=True)
        own = await survey_creative(
            conn, tmp_path / "own", CARD, {**QR, "click": {"url": "https://x.example/"}}, click=""
        )
        await book(conn, slot, own, D20, D22, survey=True)  # the QR's own link is enough


async def test_ads_today_serves_the_video(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    v = "a" * 64
    org = await _org(pool, "a@example.com")
    text = _json_ad(f"http://promoreel.test/media/assets/{v}.mp4")
    r2 = Media(tmp_path, "http://promoreel.test", r2=R2(Stub(), "bkt", "https://cdn.example"))
    async with pool.connection() as conn:
        await assets.register(conn, v, "mp4")
        slot = await create_slot(conn, "Snacks grid")
        ad = await create_ad(conn, org.id)
        disk = Media(tmp_path, "http://promoreel.test")
        got = await freeze(conn, disk, org.id, ad.id, text, {}, {})
        assert got
        await book(conn, slot.id, got[0].creative, D20, D22)
        [served] = await ads_today(conn, slot.id, D20, disk)
        assert served["video"] == f"http://promoreel.test/media/assets/{v}.mp4"
        [served] = await ads_today(conn, slot.id, D20, r2)
        assert served["video"] == f"https://cdn.example/assets/{v}.mp4"
        [served] = await ads_today(conn, slot.id, D20)  # no media: as stored
        assert served["video"] == f"/media/assets/{v}.mp4"
        # a tag-era creative's http video is unchanged
        c = await a_creative(conn, tmp_path)
        slot2 = await create_slot(conn, "Other")
        await book(conn, slot2.id, c.sha256, D20, D22)
        assert videos(await ads_today(conn, slot2.id, D20, disk)) == ["https://cdn.example/a.mp4"]


def _json_ad(video: str) -> str:
    return json.dumps(
        {"video": video, "creative": creative(fonts=[], layers=[]), "adParameters": "{}"}
    )


async def test_cancel_refuses_an_io_booking(pool: AsyncConnectionPool) -> None:
    from test_ios import MON, _sent, market  # pyright: ignore
    from promoreel.ios import accept

    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)])
        await accept(
            conn,
            m.owner.id,
            io.id,
            {"price": "¥1"},
            datetime(2026, 12, 1, 3, tzinfo=UTC),
            stripe=PAY,
        )
        cur = await conn.execute("select booking_id from io_lines")
        row = await cur.fetchone()
        assert row
        with pytest.raises(BookingError, match="came from an IO"):
            await cancel(conn, row[0])
        await cancel(conn, row[0], from_io=True)


async def test_end_before_the_first_day_is_refused(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    from promoreel.bookings import end_before

    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        c = await a_creative(conn, tmp_path)
        booking = await book(conn, slot.id, c.sha256, D20, D22)
        with pytest.raises(BookingError, match="after its first day"):
            await end_before(conn, booking, D20)
        await end_before(conn, booking, D22)
