import hashlib
import re
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import bookings, dayparts, venues
from promoreel.app import GEOLONIA, from_env
from helpers import as_screen, pair_screen, plays_on
from test_account_routes import login
from test_assets import PNG
from test_io_routes import _cell, _user  # pyright: ignore[reportPrivateUsage]
from test_ios import FEB, JAN, MAR, MON, Market, bakery, by_the_month, make_slot, market
from test_ios import _sha  # pyright: ignore[reportPrivateUsage]
from test_venues import SHIBUYA, kind_id

FORM = {"name": "渋谷店", "prefecture": "13", "city": "渋谷区", "street": "1-2-3",
        "about": "駅前"}  # fmt: skip


async def _names(pool: AsyncConnectionPool, org_id: object) -> list[str]:
    async with pool.connection() as conn:
        return [s.name for s in await venues.org_venues(conn, org_id)]  # type: ignore[arg-type]


async def test_an_owner_admin_adds_edits_and_deletes_a_venue(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    async with pool.connection() as conn:
        school = await kind_id(conn, "School")
    r = await ui_at.post("/settings/venues", data={**FORM, "kind": school})
    assert (r.status_code, r.headers["location"]) == (303, "/settings/venues")
    page = (await ui_at.get("/settings/venues")).text
    assert "渋谷店" in page and "東京都" in page and "School" in page
    r = await ui_at.post("/settings/venues", data={**FORM, "kind": str(uuid4())})
    assert r.status_code == 400 and "Choose a venue type." in r.text
    async with pool.connection() as conn:
        (s,) = await venues.org_venues(conn, m.owner.id)
    r = await ui_at.post(f"/settings/venues/{s.id}", data={**FORM, "name": "渋谷駅前店"})
    assert r.status_code == 303 and await _names(pool, m.owner.id) == ["渋谷駅前店"]
    r = await ui_at.post(f"/settings/venues/{s.id}/delete")
    assert r.status_code == 303 and await _names(pool, m.owner.id) == []


async def test_a_venue_with_screens_is_not_deleted(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
        await as_screen(conn, m.slot.id)
        await pair_screen(conn, m.slot.id, s.id)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    r = await ui_at.post(f"/settings/venues/{s.id}/delete")
    assert r.status_code == 400 and "この設置場所にはスクリーンがあります: Test。" in r.text
    assert await _names(pool, m.owner.id) == [s.name]


async def test_a_bad_venue_keeps_the_form(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post("/settings/venues", data={**FORM, "name": ""})
    assert r.status_code == 400 and "A venue needs a name." in r.text and "1-2-3" in r.text
    assert await _names(pool, m.owner.id) == []


PIN = {"lat": "35.8713", "lng": "139.9262"}


async def test_a_pin_is_saved_moved_and_cleared(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))

    async def saved() -> venues.Venue:
        async with pool.connection() as conn:
            (s,) = await venues.org_venues(conn, m.owner.id)
        return s

    await ui_at.post("/settings/venues", data=FORM | PIN)
    s = await saved()
    assert (s.lat, s.lng) == (35.8713, 139.9262)
    for sent, kept in (
        ({**PIN, "lat": "35.9"}, (35.9, 139.9262)),
        ({"lat": "", "lng": ""}, (None, None)),
    ):
        await ui_at.post(f"/settings/venues/{s.id}", data=FORM | sent)
        s = await saved()
        assert (s.lat, s.lng) == kept


async def test_a_refused_save_keeps_the_pin(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post("/settings/venues", data={**FORM, **PIN, "name": ""})
    assert r.status_code == 400
    assert 'name="lat" value="35.8713"' in r.text and 'name="lng" value="139.9262"' in r.text


async def test_the_venue_form_has_a_map(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get("/settings/venues")).text
    assert 'class="map pin-map"' in page and "/static/design/map.js" in page
    assert 'data-addresses="https://japanese-addresses-v2.geoloniamaps.com/api/ja"' in page


def test_the_address_files_can_be_our_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://localhost:8140")
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", "postgresql://nowhere/x")
    for name in ("PROMOREEL_STRIPE_SECRET_KEY", "PROMOREEL_CLUSTER"):
        monkeypatch.delenv(name, raising=False)
    for value, used in (("/addresses/ja", "/addresses/ja"), ("", GEOLONIA)):
        monkeypatch.setenv("PROMOREEL_ADDRESS_DATA", value)
        assert from_env().state.address_data == used


async def test_an_advertiser_cannot_open_venue_settings(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.get("/settings/venues")).status_code == 403


async def test_a_forged_photo_is_refused(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    h = "a" * 64
    forged = ("https://evil.example/a.png", f"/media/assets/{h}.svg", f"/media/assets/{h}.png")
    for photo in forged:
        r = await ui_at.post("/settings/venues", data={**FORM, "photo": photo})
        assert r.status_code == 400 and "Upload the photo again." in r.text
    assert await _names(pool, m.owner.id) == []


async def test_an_uploaded_photo_is_kept(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    h = hashlib.sha256(PNG).hexdigest()
    assert (await ui_at.post(f"/api/assets/{h}.png", content=PNG)).status_code == 204
    r = await ui_at.post("/settings/venues", data={**FORM, "photo": f"/media/assets/{h}.png"})
    assert r.status_code == 303
    assert re.search(rf'<img [^>]*src="[^"]*{h}\.png"', (await ui_at.get("/settings/venues")).text)
    async with pool.connection() as conn:
        (s,) = await venues.org_venues(conn, m.owner.id)
    photo = {"photo": f"/media/assets/{h}.png", "remove_photo": "on"}
    await ui_at.post(f"/settings/venues/{s.id}", data={**FORM, **photo})
    async with pool.connection() as conn:
        assert (await venues.org_venues(conn, m.owner.id))[0].photo is None


async def _shop(pool: AsyncConnectionPool, m: Market, **values: object) -> venues.Venue:
    """A Mart venue holding m.slot, both slots paired screens, the advertiser signed in."""
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, {**SHIBUYA, **values})
        for slot in (m.slot, m.kiosk_slot):
            await as_screen(conn, slot.id)
        await pair_screen(conn, m.slot.id, s.id)
        await pair_screen(conn, m.kiosk_slot.id)
    return s


SEARCH = {"by": "day", "from": str(MON)}


async def test_book_limited_to_a_venue_shows_only_its_slots(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    s = await _shop(pool, m)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/book", params={"venue": str(s.id), **SEARCH})).text
    assert "Home" in page and "Door" not in page
    assert "渋谷店" in page and "東京都渋谷区1-2-3" in page and "駅前" in page
    assert f'name="venue" value="{s.id}"' in page  # the search and Add carry it


async def test_a_slot_names_every_place_it_plays_at(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    s = await _shop(pool, m)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
        other = await venues.create(conn, m.owner.id, {**SHIBUYA, "name": "柏店"})
        await pair_screen(conn, m.slot.id, other.id)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    for page in (
        (await ui_at.get("/book", params={"venue": str(s.id)})).text,  # what it sells
        (await ui_at.get("/book", params={"venue": str(s.id), **SEARCH})).text,  # by the day
    ):
        assert f'<a href="/book?venue={s.id}">渋谷店</a>' in page
        assert f'<a href="/book?venue={other.id}">柏店</a>' in page


async def test_add_from_a_venue_page_comes_back_to_it(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    s = await _shop(pool, m)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/book", params={"venue": str(s.id), **SEARCH})).text
    r = await ui_at.post("/book/lines", data=_cell(page, MON))
    assert r.status_code == 303 and f"venue={s.id}" in r.headers["location"]


async def _place(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> tuple[Market, str]:
    """Both slots on sale by the month, an advertiser with no ads signed in; Home's page."""
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id, m.kiosk_slot.id)
        await bakery(conn)
    await login(pool, ui_at, await _user(pool, "b2@example.com"))
    return m, f"/book?slot={m.slot.id}"


async def _lines(pool: AsyncConnectionPool) -> int:
    async with pool.connection() as conn:
        row = await (await conn.execute("select count(*) from io_lines")).fetchone()
    assert row
    return row[0]


async def test_a_place_sells_its_months_without_an_ad(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, url = await _place(pool, ui_at)
    async with pool.connection() as conn:
        await bookings.book(conn, m.slot.id, await _sha(conn, m), JAN, date(2027, 1, 31))
    r = await ui_at.get(url)
    assert r.status_code == 200 and "Home" in r.text and "Door" not in r.text
    assert "¥5,000" in r.text and "All day" in r.text and 'name="version_id"' not in r.text
    assert not _cell(r.text, JAN) and "Full" in r.text
    assert _cell(r.text, FEB) and _cell(r.text, MAR)
    added = await ui_at.post("/book/lines", data=_cell(r.text, FEB))
    assert added.status_code == 303
    back = await ui_at.get(added.headers["location"])  # the table again
    assert "In your application" in back.text and not _cell(back.text, FEB)
    again = await ui_at.post("/book/lines", data=_cell(r.text, FEB))  # pressed twice
    assert again.headers["location"] == added.headers["location"] and await _lines(pool) == 1


async def test_a_month_taken_meanwhile_is_refused_on_its_page(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, url = await _place(pool, ui_at)
    feb = _cell((await ui_at.get(url)).text, FEB)
    async with pool.connection() as conn:
        await bookings.book(conn, m.slot.id, await _sha(conn, m), FEB, date(2027, 2, 28))
    r = await ui_at.post("/book/lines", data=feb)
    assert r.status_code == 400 and "That month was just taken. Pick another." in r.text
    assert "2027-02-02" not in r.text and _cell(r.text, MAR) and await _lines(pool) == 0


async def test_a_bad_month_is_refused(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m, url = await _place(pool, ui_at)
    feb = _cell((await ui_at.get(url)).text, FEB)
    async with pool.connection() as conn:
        theirs = await dayparts.only(conn, m.kiosk_slot.id)
    for bad in (
        {"first": "2027-02-03"}, {"first": "x"}, {"slot_id": "x"}, {"slot_id": str(uuid4())},
        {"daypart_id": str(theirs.id)}, {"daypart_id": "x"},
    ):  # fmt: skip
        r = await ui_at.post("/book/lines", data={**feb, **bad})
        assert r.status_code == 400 and 'class="error"' in r.text, bad
    assert await _lines(pool) == 0


async def test_a_venues_page_shows_its_pin_on_our_own_map(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    s = await _shop(pool, m, lat=35.8713, lng=139.9262)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    url = f"/book?venue={s.id}"
    page = (await ui_at.get(url)).text
    assert 'class="map place-map"' in page and "/static/design/map.js" in page
    assert 'data-lat="35.8713" data-lng="139.9262"' in page and "google.com" not in page
    async with pool.connection() as conn:
        await venues.update(conn, m.owner.id, s.id, SHIBUYA)
    page = (await ui_at.get(url)).text
    assert "東京都渋谷区1-2-3" in page  # no pin: the address alone
    assert "place-map" not in page and "google.com" not in page


async def test_an_unknown_venue_is_404_and_an_empty_one_says_so(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    for bad in (str(uuid4()), "x"):
        assert (await ui_at.get("/book", params={"venue": bad})).status_code == 404
    r = await ui_at.get("/book", params={"venue": str(s.id)})
    assert r.status_code == 200 and "Nothing is on sale here." in r.text


async def test_book_limited_to_one_slot(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/book", params={"slot": str(m.kiosk_slot.id), **SEARCH})).text
    assert "Door" in page and "Home" not in page and "<iframe" not in page


async def _screen_venue(pool: AsyncConnectionPool, m: Market, slot_name: str,
                        paired: bool = True, **values: object) -> venues.Venue:  # fmt: skip
    """A Mart venue with one new screen slot of its own."""
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, {**SHIBUYA, **values})
        slot = await make_slot(conn, m.owner, slot_name)
        await as_screen(conn, slot.id)
        if paired:
            await pair_screen(conn, slot.id, s.id)
    return s


def _cards(page: str) -> list[str]:
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r'<li class="card"[^>]*>(.*?)</li>', page, re.S)]  # fmt: skip


async def test_the_directory_carries_its_pins(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _shop(pool, m, lat=35.8713, lng=139.9262)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/venues")).text
    assert 'data-lat="35.8713" data-lng="139.9262"' in page
    assert 'id="venue-map"' in page and "not on the map" not in page
    await _screen_venue(pool, m, "Register", name="柏店")  # no pin: counted, not mapped
    page = (await ui_at.get("/venues")).text
    assert "1 venue is not on the map." in page and page.count("data-lat") == 1


async def test_no_pins_no_map(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    m = await market(pool)
    await _shop(pool, m)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/venues")).text
    assert "渋谷店" in page and 'id="venue-map"' not in page and "not on the map" not in page


async def test_the_directory_lists_venues_then_slots_without_one(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)  # Home (Mart) and Door (Kiosk): web page slots
    async with pool.connection() as conn:
        retail = await kind_id(conn, "Retail")
    s = await _screen_venue(pool, m, "Register", kind=retail)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/venues")).text
    cards = _cards(page)
    assert len(cards) == 3
    assert "渋谷店" in cards[0] and "Mart" in cards[0] and "東京都渋谷区" in cards[0]
    assert "Retail" in cards[0] and "Not sold by the month" in cards[0]
    assert cards[1].startswith("Kiosk") and "Door" in cards[1]
    assert cards[2].startswith("Mart") and "Home" in cards[2]
    assert f'href="/book?venue={s.id}"' in page and f'href="/book?slot={m.slot.id}"' in page


async def test_directory_filters(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        school = await kind_id(conn, "School")
    await _screen_venue(pool, m, "Register")
    await _screen_venue(pool, m, "Gate", name="梅田店", prefecture=27, city="大阪市",
                        kind=school)  # fmt: skip
    await login(pool, ui_at, await _user(pool, "b@example.com"))

    async def names(**q: str) -> list[str]:
        return [c.split(" ")[0] for c in _cards((await ui_at.get("/venues", params=q)).text)]

    assert await names(kind=school) == ["梅田店"]
    everyone = ["渋谷店", "梅田店", "Kiosk", "Mart"]
    assert await names(kind="bank") == await names(kind=str(uuid4())) == everyone
    assert await names(placement="page") == ["Kiosk", "Mart"]
    assert await names(placement="screen") == ["渋谷店", "梅田店"]
    assert await names(prefecture="27", city="x") == everyone  # an old link's: no such filters now


async def test_a_venue_with_nothing_bookable_is_not_listed(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _screen_venue(pool, m, "Register", paired=False)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert not any("渋谷店" in c for c in _cards((await ui_at.get("/venues")).text))


async def test_advertiser_nav_book_goes_to_the_directory(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    home = (await ui_at.get("/")).text
    assert 'href="/venues"' in home and 'href="/book"' not in home
    page = await ui_at.get("/venues")
    assert page.status_code == 200 and 'href="/book"' not in page.text
    assert "All venues" not in page.text and "Find a slot" in page.text


async def test_a_failed_edit_keeps_the_new_photo(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    h = hashlib.sha256(PNG).hexdigest()
    assert (await ui_at.post(f"/api/assets/{h}.png", content=PNG)).status_code == 204
    photo = f"/media/assets/{h}.png"
    r = await ui_at.post(f"/settings/venues/{s.id}", data={**FORM, "name": "", "photo": photo})
    assert r.status_code == 400 and f'name="photo" value="{photo}"' in r.text


async def test_book_marks_the_book_nav_item(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/book")).text
    assert re.search(r'<a href="/venues" aria-current="true"><span>Book</span>', page)


async def test_a_bad_slot_is_404_and_an_unknown_one_says_so(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert (await ui_at.get("/book", params={"slot": "x"})).status_code == 404
    r = await ui_at.get("/book", params={"slot": str(uuid4())})
    assert r.status_code == 200 and "Nothing is on sale here." in r.text


async def test_a_forged_photo_on_an_edit_is_refused(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        s = await venues.create(conn, m.owner.id, SHIBUYA)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post(f"/settings/venues/{s.id}", data={**FORM, "name": "X",
                                                            "photo": "https://evil.example/a.png"})
    assert r.status_code == 400 and "Upload the photo again." in r.text
    assert await _names(pool, m.owner.id) == ["渋谷店"]


async def test_a_venue_whose_slot_was_rejected_is_not_listed(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _screen_venue(pool, m, "Register")
    async with pool.connection() as conn:
        await conn.execute("update slots set status = 'rejected' where name = 'Register'")
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    assert not any("渋谷店" in c for c in _cards((await ui_at.get("/venues")).text))


async def test_venue_settings_say_when_advertisers_cannot_see_a_venue(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _screen_venue(pool, m, "Register")  # 渋谷店, with a paired screen slot: listed
    async with pool.connection() as conn:
        await venues.create(conn, m.owner.id, {**SHIBUYA, "name": "空き店"})
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get("/settings/venues")).text
    hidden = "Advertisers do not see this venue: no slot on sale is in it."
    rows = re.findall(r'<div class="venue">.*?</div>', page, re.S)
    assert [hidden in r for r in rows] == [False, True]  # by name: 渋谷店, 空き店


async def test_advertisers_see_a_web_slots_sites_never_a_test_site(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await plays_on(pool, m.slot.id, "localhost:8799")
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    cards = _cards((await ui_at.get("/venues")).text)
    assert any("Web page example.com" in c for c in cards)
    assert not any("localhost" in c for c in cards)
    page = (await ui_at.get(f"/book?slot={m.slot.id}")).text
    flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
    assert "Web page example.com" in flat and "localhost" not in page


def _months(page: str) -> tuple[list[str], list[str]]:
    """The search's months, and the chosen one."""
    return (re.findall(r'<option value="(\d{4}-\d\d)"', page),
            re.findall(r'<option value="(\d{4}-\d\d)" selected', page))  # fmt: skip


async def test_the_search_offers_six_months(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list[datetime]
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    year = [f"2027-{n:02}" for n in range(1, 7)]
    assert _months((await ui_at.get("/venues")).text) == (year, ["2027-01"])
    for bad in ("2027-13", "x", "2026-11", "2030-01"):
        r = await ui_at.get("/venues", params={"month": bad})
        assert r.status_code == 200 and _months(r.text) == (year, ["2027-01"])
    clock[0] = datetime(2026, 12, 31, 3, tzinfo=UTC)  # the last day: tomorrow can still be booked
    assert _months((await ui_at.get("/venues")).text)[1] == ["2027-01"]
    clock[0] = datetime(2027, 1, 1, 3, tzinfo=UTC)  # begun: too late for a whole month
    months, chosen = _months((await ui_at.get("/venues")).text)
    assert (months[0], months[-1], chosen) == ("2027-02", "2027-07", ["2027-02"])
    clock[0] = datetime(2027, 10, 15, 3, tzinfo=UTC)  # over the year's end
    months, _ = _months((await ui_at.get("/venues")).text)
    assert months == ["2027-11", "2027-12", "2028-01", "2028-02", "2028-03", "2028-04"]


async def test_a_web_page_result_has_a_price_and_no_plays(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        await by_the_month(conn, m.kiosk_slot.id)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/venues")).text
    assert _cards(page)[0] == "Kiosk Door Web page example.com ¥5,000"
    assert f'href="/book?slot={m.kiosk_slot.id}&amp;by=month&amp;from=2027-01-01"' in page


async def _result(ui_at: httpx.AsyncClient, venue: venues.Venue, **q: str) -> tuple[str, str]:
    """The venue's result: its words, and its link's address after the venue."""
    page = (await ui_at.get("/venues", params=q)).text
    link = re.search(rf'href="/book\?venue={venue.id}([^"]*)"', page)
    assert link
    return next(c for c in _cards(page) if venue.name in c), link[1].replace("&amp;", "&")


async def test_a_result_says_its_price_and_opens_its_month(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    s = await _shop(pool, m)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    card, link = await _result(ui_at, s)
    assert "Not sold by the month" in card and link == ""
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
    card, link = await _result(ui_at, s)
    assert re.search(r"¥5,000 · At least \d+ plays an hour", card) and "From" not in card
    assert link == "&by=month&from=2027-01-01"
    opened = (await ui_at.get(f"/book?venue={s.id}{link}")).text
    assert _cell(opened, JAN)
    card, link = await _result(ui_at, s, month="2027-03")
    assert "¥5,000" in card and link == "&by=month&from=2027-03-01"
    async with pool.connection() as conn:
        dear = await make_slot(conn, m.owner, "Dear")
        await as_screen(conn, dear.id)
        await pair_screen(conn, dear.id, s.id)
        await by_the_month(conn, dear.id, price=8000)
    assert "From ¥5,000 ·" in (await _result(ui_at, s))[0]
    ui_at.headers["Accept-Language"] = "ja"
    assert "¥5,000から · 1時間に最低" in (await _result(ui_at, s))[0]


async def test_a_full_result_says_so_and_opens_when_free(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    s = await _shop(pool, m)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    async with pool.connection() as conn:
        await by_the_month(conn, m.slot.id)
        await bookings.book(conn, m.slot.id, await _sha(conn, m), JAN, date(2027, 1, 31))
    card, link = await _result(ui_at, s)
    assert "Full · free from 2/2027" in card and link == "&by=month&from=2027-02-01"
    ui_at.headers["Accept-Language"] = "ja"
    assert "満枠 · 2月から空きあり" in (await _result(ui_at, s))[0]
    async with pool.connection() as conn:
        await bookings.book(conn, m.slot.id, await _sha(conn, m), FEB, date(2027, 3, 31))
    card, link = await _result(ui_at, s)
    assert card.endswith("満枠") and link == "&by=month&from=2027-01-01"


async def test_the_place_typed_stays_in_the_browser(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/venues")).text
    box = re.search(r'<input[^>]*id="near"[^>]*>', page)
    assert box and "name=" not in box[0]  # a form sends only what has a name
    assert 'name="prefecture"' not in page and 'name="city"' not in page
    assert page.index('id="search"') < page.index('id="find"')  # a search never swaps the box away
    assert re.search(rf'id="near-says"[^>]*data-addresses="{re.escape(GEOLONIA)}"', page, re.S)


async def test_a_result_carries_its_group(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    await _screen_venue(pool, m, "Free", name="A店")
    await _screen_venue(pool, m, "Taken", name="B店")
    async with pool.connection() as conn:
        for name in ("Free", "Taken"):
            cur = await conn.execute("select id from slots where name = %s", (name,))
            row = await cur.fetchone()
            assert row
            await by_the_month(conn, row[0])
        await bookings.book(conn, row[0], await _sha(conn, m), JAN, date(2027, 1, 31))
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = (await ui_at.get("/venues")).text
    assert re.findall(r'<li class="card" data-group="(\d)"', page) == ["0", "1", "1", "2"]
