from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from psycopg_pool import AsyncConnectionPool

from promoreel.bookings import ads_today, book
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.slots import create_slot
from exports import creative, make_export, vast
from test_app import client
from test_scans import DAY, ORIGIN, QR, a_screen, scanned_at

FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def card(id: str, question: str = "Tried it?", orientation: str = "landscape") -> dict[str, Any]:
    return {
        "id": id,
        "orientation": orientation,
        "content": {"kind": "card", "question": question, "choices": ["Yes", "No"]},
    }


async def surveyed(
    pool: AsyncConnectionPool, tmp: Path, *cards: dict[str, Any], survey: bool = True
) -> tuple[UUID, str]:
    """A survey booking of an ad with `cards` (default: card q) and a QR, scanned once:
    (booking, the scan's id)."""
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout")
        c = creative()
        layers = [*c["layers"], QR, *(cards or [card("q")])]
        overlay, tag = make_export(
            tmp, creative(layers=layers), vast_xml=vast(click="https://advertiser.example/")
        )
        cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
        b = await book(conn, slot.id, cr.sha256, DAY, DAY, survey=survey)
        ad = (await ads_today(conn, slot.id, DAY))[0]
        await scanned_at(conn, ad, await a_screen(conn, slot.id))
        cur = await conn.execute("select public_id from scans")
        row = await cur.fetchone()
        assert row
        return b, row[0]


async def rows(pool: AsyncConnectionPool) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select booking_id, card, choice, scan_id is not null from answers"
        )
        return await cur.fetchall()


async def post(http: httpx.AsyncClient, scan: str, body: str) -> httpx.Response:
    return await http.post(f"/s/{scan}", content=body, headers=FORM)


async def test_the_page_asks_the_question(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        r = await http.get(f"/s/{scan}")
    assert r.status_code == 200
    assert "Tried it?" in r.text
    assert '<form method="post">' in r.text
    assert '<button name="q" value="1">Yes</button>' in r.text
    assert '<button name="q" value="2">No</button>' in r.text


async def test_answering_shows_thanks_and_the_advertiser(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    b, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        r = await post(http, scan, "q=1")
        assert r.status_code == 303
        assert r.headers["location"] == f"/s/{scan}"
        page = (await http.get(f"/s/{scan}")).text
    assert "Thanks!" in page
    assert (
        '<a href="https://advertiser.example/" rel="noreferrer">Visit advertiser.example →</a>'
        in page
    )
    assert "Tried it?" not in page
    assert await rows(pool) == [(b, "q", "1", True)]


async def test_answering_twice_keeps_the_first(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    b, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        assert (await post(http, scan, "q=1")).status_code == 303
        assert (await post(http, scan, "q=2")).status_code == 303
    assert await rows(pool) == [(b, "q", "1", True)]


async def test_junk_answers_store_nothing(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        for body in ("q=3", "q=0", "q=01", "q=skip", "x=1", "", "%%%"):
            assert (await post(http, scan, body)).status_code == 303, body
    assert await rows(pool) == []


async def test_same_question_cards_are_asked_once(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, b, c = card("a"), card("b", orientation="portrait"), card("c", "Again?")
    _, scan = await surveyed(pool, tmp_path, a, b, c)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        page = (await http.get(f"/s/{scan}")).text
        assert page.count("<form") == 2 and 'name="b"' not in page
        await post(http, scan, "a=1")
        page = (await http.get(f"/s/{scan}")).text
        assert page.count("<form") == 1 and "Again?" in page and "Tried it?" not in page
        await post(http, scan, "b=2")  # the portrait card of the answered question: nothing
        await post(http, scan, "c=2")
        assert "Thanks!" in (await http.get(f"/s/{scan}")).text
    assert [r[1:3] for r in await rows(pool)] == [("a", "1"), ("c", "2")]


async def test_survey_page_escapes_the_creatives_text(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path, card("q", '<script>x</script>"'))
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        page = (await http.get(f"/s/{scan}")).text
    assert "&lt;script&gt;x&lt;/script&gt;&quot;" in page
    assert "<script" not in page


async def test_an_old_scan_is_closed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path)
    async with pool.connection() as conn:
        await conn.execute("update scans set at = now() - interval '16 minutes'")
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        r = await http.get(f"/s/{scan}")
        assert r.status_code == 410 and "This survey has closed" in r.text
        r = await post(http, scan, "q=1")
        assert r.status_code == 410 and "This survey has closed" in r.text
    assert await rows(pool) == []


async def test_unknown_or_not_a_survey(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path, survey=False)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        for s in ("nope", scan):
            r = await http.get(f"/s/{s}")
            assert r.status_code == 404 and "No such survey" in r.text
            assert (await post(http, s, "q=1")).status_code == 404
    assert await rows(pool) == []


async def test_survey_page_headers(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        for r in (await http.get(f"/s/{scan}"), await http.get("/s/nope")):
            assert r.headers["cache-control"] == "no-store"
            assert r.headers["referrer-policy"] == "no-referrer"
            assert r.headers["content-security-policy"] == (
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"
            )
            assert r.headers["content-type"] == "text/html; charset=utf-8"
            assert "set-cookie" not in r.headers


async def test_a_link_that_isnt_http_is_not_shown(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout")
        c = creative()
        qr = {**QR, "click": {"url": "javascript:alert(1)"}}
        overlay, tag = make_export(tmp_path, creative(layers=[*c["layers"], qr, card("q")]))
        cr = await ingest(conn, Media(tmp_path / "media", ORIGIN), overlay, tag)
        await book(conn, slot.id, cr.sha256, DAY, DAY, survey=True)
        ad = (await ads_today(conn, slot.id, DAY))[0]
        await scanned_at(conn, ad, await a_screen(conn, slot.id))
        scan = (await (await conn.execute("select public_id from scans")).fetchone() or [""])[0]
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        await post(http, scan, "q=1")
        page = (await http.get(f"/s/{scan}")).text
    assert "Thanks!" in page and "javascript" not in page and "<a " not in page


async def test_cards_sharing_an_id_dont_break_the_page(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path, card("a", "First?"), card("a", "Second?"))
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        r = await http.get(f"/s/{scan}")
    assert r.status_code == 200 and "Second?" in r.text


async def test_a_card_without_choices_is_not_asked(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    empty = {"id": "e", "content": {"kind": "card", "question": "Nothing?"}}
    _, scan = await surveyed(pool, tmp_path, empty, card("q"))
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        assert "Nothing?" not in (await http.get(f"/s/{scan}")).text
        await post(http, scan, "q=1")
        assert "Thanks!" in (await http.get(f"/s/{scan}")).text


async def another_scan(pool: AsyncConnectionPool) -> str:
    """A second scan of the same short link, as the same QR scanned again."""
    async with pool.connection() as conn:
        await conn.execute(
            "insert into scans (short_code, public_id) "
            "select short_code, 'again' from scans limit 1"
        )
    return "again"


async def test_answering_sets_the_booking_cookie(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    b, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        assert "set-cookie" not in (await http.get(f"/s/{scan}")).headers
        cookie = (await post(http, scan, "q=1")).headers["set-cookie"]
    assert cookie.startswith(f"answered-{b}=1;")
    for part in ("Path=/s/", "HttpOnly", "Secure", "SameSite=lax", "expires="):
        assert part in cookie, part


async def test_junk_or_closed_sets_no_cookie(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        assert "set-cookie" not in (await post(http, scan, "q=9")).headers
        async with pool.connection() as conn:
            await conn.execute("update scans set at = now() - interval '16 minutes'")
        assert "set-cookie" not in (await post(http, scan, "q=1")).headers


async def test_a_later_scan_from_that_browser_is_thanked(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    b, scan = await surveyed(pool, tmp_path)
    again = await another_scan(pool)
    seen = {"Cookie": f"answered-{b}=1"}
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        await post(http, scan, "q=1")
        page = (await http.get(f"/s/{again}", headers=seen)).text
        assert "Thanks!" in page and "<form" not in page
        r = await http.post(f"/s/{again}", content="q=2", headers={**FORM, **seen})
        assert r.status_code == 303 and "set-cookie" not in r.headers
        assert "Tried it?" in (await http.get(f"/s/{again}")).text  # another browser is asked
    assert await rows(pool) == [(b, "q", "1", True)]


async def test_the_same_scan_with_the_cookie_still_asks_whats_left(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    b, scan = await surveyed(pool, tmp_path, card("a"), card("c", "Again?"))
    seen = {"Cookie": f"answered-{b}=1"}
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        await post(http, scan, "a=1")
        assert "Again?" in (await http.get(f"/s/{scan}", headers=seen)).text
        await http.post(f"/s/{scan}", content="c=2", headers={**FORM, **seen})
    assert [r[1:3] for r in await rows(pool)] == [("a", "1"), ("c", "2")]


async def test_a_double_tap_still_sets_the_cookie(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """The first tap's response (and its cookie) is dropped when the second tap starts."""
    b, scan = await surveyed(pool, tmp_path)
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        await post(http, scan, "q=1")
        cookie = (await post(http, scan, "q=2")).headers.get("set-cookie", "")
    assert cookie.startswith(f"answered-{b}=1;")
    assert await rows(pool) == [(b, "q", "1", True)]


async def test_an_owner_slots_scan_has_no_anonymous_page(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_scans import scan_id, survey_member_slot

    async with pool.connection() as conn:
        _, screen, ad = await survey_member_slot(conn, tmp_path)
        scan = scan_id(await scanned_at(conn, ad, screen))
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        r = await http.get(f"/s/{scan}")
        assert r.status_code == 404 and "No such survey" in r.text
        assert (await post(http, scan, "q=1")).status_code == 404
    assert await rows(pool) == []
