from datetime import date
from uuid import UUID

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, ios, screens, venues
from promoreel.venues import VenueError
from helpers import as_screen, pair_screen, paired, plays_on
from test_ios import AT, FEB, JAN, Market, by_the_month, make_slot, market
from test_ios import _sha  # pyright: ignore[reportPrivateUsage]

SHIBUYA = {
    "name": "渋谷店", "prefecture": 13, "city": "渋谷区", "street": "1-2-3", "kind": None,
    "about": "駅前", "photo": None, "lat": None, "lng": None,
}  # fmt: skip


async def kind_id(conn: AsyncConnection, en: str) -> str:
    return {k.en: k.id for k in await venues.venue_kinds(conn)}[en]


async def test_a_fresh_db_has_the_general_venue_kinds(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        kinds = await venues.venue_kinds(conn)
        assert [k.ja for k in kinds] == [
            "小売店", "飲食店", "学校", "公共施設", "交通・駅", "オフィス", "その他"]  # fmt: skip
        assert await venues.kind_names(conn, "en") == {k.id: k.en for k in kinds}
        assert (await venues.kind_names(conn, "ja"))[kinds[2].id] == "学校"


async def test_a_venue_is_made_edited_and_listed(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
        assert s.address == "東京都渋谷区1-2-3"
        s = await venues.update(conn, m.owner.id, s.id, {**SHIBUYA, "name": "渋谷駅前店"})
        assert s.name == "渋谷駅前店"
        assert [x.id for x in await venues.org_venues(conn, m.owner.id)] == [s.id]
        with pytest.raises(VenueError, match="No such venue."):
            await venues.update(conn, m.kiosk.id, s.id, SHIBUYA)


def test_parse_refuses_bad_values() -> None:
    for bad in (
        {"name": ""}, {"name": "A", "prefecture": "48"}, {"name": "A", "prefecture": "0"},
        {"name": "A", "prefecture": "x"}, {"name": "A", "about": "x" * 401},
    ):  # fmt: skip
        with pytest.raises(VenueError):
            venues.parse(bad, {"k"})
    with pytest.raises(VenueError, match="Choose a venue type."):
        venues.parse({"name": "A", "kind": "bank"}, {"k"})
    assert venues.parse({"name": " A "}, {"k"}) == {
        "name": "A", "prefecture": None, "city": "", "street": "", "kind": None, "about": "",
        "photo": None, "lat": None, "lng": None,
    }  # fmt: skip
    assert venues.parse({"name": "A", "prefecture": "13", "kind": "k"}, {"k"})["kind"] == "k"


def test_parse_reads_a_pin() -> None:
    v = venues.parse({"name": "A", "lat": "35.8713", "lng": "139.9262"}, set())
    assert (v["lat"], v["lng"]) == (35.8713, 139.9262)


@pytest.mark.parametrize(
    ("lat", "lng"),
    [("35.8", ""), ("", "139.9"), ("x", "139.9"), ("nan", "139.9"), ("inf", "139.9"),
     ("51.5", "-0.1"), ("139.9", "35.8")],
)  # fmt: skip
def test_parse_refuses_half_a_pin_or_one_outside_japan(lat: str, lng: str) -> None:
    with pytest.raises(VenueError, match="Put the pin in Japan."):
        venues.parse({"name": "A", "lat": lat, "lng": lng}, set())


async def _two_places(conn: AsyncConnection, slot_id: UUID, org_id: UUID) -> tuple[UUID, UUID]:
    """流山店 and 柏店 of the org, with a screen of the slot at each."""
    a = await venues.create(conn, org_id, {**SHIBUYA, "name": "流山店"})
    b = await venues.create(conn, org_id, {**SHIBUYA, "name": "柏店"})
    await as_screen(conn, slot_id)
    for place in (a, b):
        await pair_screen(conn, slot_id, place.id)
    return a.id, b.id


async def test_a_slot_at_two_places_is_found_at_both(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        nagareyama, kashiwa = await _two_places(conn, m.slot.id, m.owner.id)
        await by_the_month(conn, m.slot.id, m.kiosk_slot.id)
        for place in (nagareyama, kashiwa):
            sold = await ios.periods(conn, m.advertiser.id, "month", JAN, AT, venue_id=place)
            assert [next(c for c in row if c).slot.id for row in sold] == [m.slot.id]
        cards = await venues.directory(conn, m.advertiser.id, JAN, None, "", None, None, AT)
        assert {c.venue.id for c in cards if c.venue} == {nagareyama, kashiwa}
        assert [p.name for p in (await venues.places(conn, [m.slot.id]))[m.slot.id]] == [
            "柏店", "流山店",
        ]  # fmt: skip
        assert await venues.listed(conn, m.owner.id) == {nagareyama, kashiwa}


async def test_a_removed_screens_place_no_longer_lists_the_slot(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        nagareyama, kashiwa = await _two_places(conn, m.slot.id, m.owner.id)
        cur = await conn.execute("select id from screens where venue_id = %s", (kashiwa,))
        row = await cur.fetchone()
        assert row
        await screens.remove(conn, m.slot.id, row[0])
        await by_the_month(conn, m.slot.id)
        assert await ios.periods(conn, m.advertiser.id, "month", JAN, AT, venue_id=kashiwa) == []
        assert [p.id for p in (await venues.places(conn, [m.slot.id]))[m.slot.id]] == [nagareyama]
        assert await venues.listed(conn, m.owner.id) == {nagareyama}


async def test_deleting_another_orgs_place_names_none_of_its_screens(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
        await as_screen(conn, m.slot.id)
        await pair_screen(conn, m.slot.id, s.id)
        await venues.delete(conn, m.kiosk.id, s.id)  # not theirs: nothing said, nothing done
        assert [x.id for x in await venues.org_venues(conn, m.owner.id)] == [s.id]


async def test_a_place_with_screens_is_not_deleted(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
        await as_screen(conn, m.slot.id)
        screen, _ = await paired(conn, m.slot.id, "入口")
        await conn.execute("update screens set venue_id = %s where id = %s", (s.id, screen.id))
        with pytest.raises(VenueError, match="Screens are at this venue: 入口."):
            await venues.delete(conn, m.owner.id, s.id)
        await screens.remove(conn, m.slot.id, screen.id)
        await venues.delete(conn, m.owner.id, s.id)  # only removed screens were there
        assert await venues.org_venues(conn, m.owner.id) == []


async def test_deleting_a_venue_kind_leaves_its_venues_without_one(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        office = await kind_id(conn, "Office")
        s = await venues.create(conn, m.owner.id, {**SHIBUYA, "kind": office})
        assert s.kind == office
        await venues.delete_kind(conn, office)
        gone = await venues.get(conn, s.id)
        assert gone and gone.kind is None


async def test_the_directory_card_of_a_page_slot_has_its_verified_sites(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    await plays_on(pool, m.slot.id, "localhost:8799")
    async with pool.connection() as conn:
        cards = await venues.directory(
            conn, m.advertiser.id, JAN, None, "", None, "page", AT
        )
        assert {c.slot.id: c.sites for c in cards if c.slot} == {
            m.slot.id: ["example.com"], m.kiosk_slot.id: ["example.com"]}  # fmt: skip


JAN_END, MAR_END = date(2027, 1, 31), date(2027, 3, 31)


async def _place(conn: AsyncConnection, m: Market, name: str, *prices: int | None) -> list[UUID]:
    """A venue with a paired screen slot at each monthly price: its id, then theirs."""
    v = await venues.create(conn, m.owner.id, {**SHIBUYA, "name": name})
    out = [v.id]
    for i, price in enumerate(prices):
        s = await make_slot(conn, m.owner, f"{name}{i}")
        await as_screen(conn, s.id)
        await pair_screen(conn, s.id, v.id)
        if price is not None:
            await by_the_month(conn, s.id, price=price)
        out.append(s.id)
    return out


async def _card(conn: AsyncConnection, m: Market, place: UUID) -> venues.Card:
    cards = await venues.directory(conn, m.advertiser.id, JAN, None, "", None, "screen", AT)
    return next(c for c in cards if c.venue and c.venue.id == place)


async def _taken(conn: AsyncConnection, m: Market, slot_id: UUID, last: date = JAN_END) -> None:
    await bookings.book(conn, slot_id, await _sha(conn, m), JAN, last)


async def test_a_card_has_the_months_lowest_free_price(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        place, _, cheap = await _place(conn, m, "流山店", 5000, 3000)
        c = await _card(conn, m, place)
        assert c.offer and c.offer.quote.amount == 3000
        assert (c.varies, c.full, c.opens) == (True, False, JAN)
        await _taken(conn, m, cheap)  # a full kind's price is no use to anyone
        c = await _card(conn, m, place)
        assert c.offer and c.offer.quote.amount == 5000
        assert (c.varies, c.full, c.opens) == (False, False, JAN)


async def test_at_one_price_the_card_shows_more_plays(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        place, crowded, _ = await _place(conn, m, "流山店", 5000, 5000)
        await conn.execute("update dayparts set positions = 3 where slot_id = %s", (crowded,))
        c = await _card(conn, m, place)
        assert c.offer and c.offer.daypart.positions == 1 and not c.varies


async def test_a_full_card_says_when_it_is_free(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        place, slot = await _place(conn, m, "流山店", 5000)
        await _taken(conn, m, slot)
        c = await _card(conn, m, place)
        assert (c.offer, c.full, c.free_from, c.opens) == (None, True, FEB, FEB)


async def test_a_card_full_for_three_months_opens_at_the_chosen_one(
    pool: AsyncConnectionPool,
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        place, slot = await _place(conn, m, "流山店", 5000)
        await _taken(conn, m, slot, MAR_END)
        c = await _card(conn, m, place)
        assert (c.offer, c.full, c.free_from, c.opens) == (None, True, None, JAN)


async def test_a_card_not_sold_by_the_month(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        weekly, _ = await _place(conn, m, "流山店", None)
        c = await _card(conn, m, weekly)
        assert (c.offer, c.full, c.opens) == (None, False, None)
        both, slot, _ = await _place(conn, m, "柏店", 5000, None)
        await _taken(conn, m, slot)  # all that is sold by the month is taken: full
        assert (await _card(conn, m, both)).full


async def test_closed_and_held_kinds_do_not_count(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        place, closed, held = await _place(conn, m, "流山店", 5000, 5000)
        await conn.execute("update dayparts set closed = true where slot_id = %s", (closed,))
        await conn.execute("update dayparts set positions = null where slot_id = %s", (held,))
        c = await _card(conn, m, place)
        assert (c.offer, c.full, c.opens) == (None, False, None)


async def test_a_slot_at_two_places_prices_both(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        for place in await _two_places(conn, m.slot.id, m.owner.id):
            await by_the_month(conn, m.slot.id)
            c = await _card(conn, m, place)
            assert c.offer and c.offer.quote.amount == 5000


async def test_cards_come_free_then_unsold_then_full(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        _, slot = await _place(conn, m, "A店", 5000)
        await _taken(conn, m, slot)
        await _place(conn, m, "B店", None)
        await _place(conn, m, "C店", 5000)
        cards = await venues.directory(conn, m.advertiser.id, JAN, None, "", None, "screen", AT)
        assert [c.venue.name for c in cards if c.venue] == ["C店", "B店", "A店"]


async def test_a_page_slot_has_its_price(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.kiosk_slot.id)
        cards = await venues.directory(conn, m.advertiser.id, JAN, None, "", None, "page", AT)
        got = {c.slot.id: c.offer and c.offer.quote.amount for c in cards if c.slot}
        assert got == {m.kiosk_slot.id: 5000, m.slot.id: None}
