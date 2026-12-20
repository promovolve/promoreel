from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from promoreel.scans import answer_scan, claim
from promoreel.answers import K_ANONYMITY, AnswerCount, Question, answer_counts
from promoreel.bookings import book
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.slots import create_slot
from exports import creative, make_export
from helpers import plays_on

D20, D22 = date(2026, 11, 20), date(2026, 11, 22)


def card(id: str, orientation: str, question: str = "Tried it?") -> dict[str, Any]:
    return {
        "id": id,
        "orientation": orientation,
        "content": {
            "kind": "card",
            "question": question,
            "choices": ["Yes", "No"],
            "skip": "Skip",
        },
    }


async def slot_with(
    conn: AsyncConnection, tmp: Path, *layers: dict[str, Any]
) -> tuple[UUID, UUID]:
    slot = await create_slot(conn, "Snacks grid")
    c = creative()
    overlay, tag = make_export(tmp, creative(layers=[*c["layers"], *layers]))
    cr = await ingest(conn, Media(tmp / "media", "http://promoreel.test"), overlay, tag)
    return slot.id, await book(conn, slot.id, cr.sha256, D20, D22)


async def add(
    conn: AsyncConnection, booking: UUID, answers: list[tuple[str, str]], views: int
) -> None:
    for c, ch in answers:
        await conn.execute(
            "insert into answers (booking_id, card, choice) values (%s, %s, %s)", (booking, c, ch)
        )
    for _ in range(views):
        await conn.execute("insert into views (booking_id) values (%s)", (booking,))


async def test_same_question_cards_are_one_row(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot, b = await slot_with(conn, tmp_path, card("L", "landscape"), card("P", "portrait"))
        await add(conn, b, [("L", "1"), ("P", "1"), ("P", "2"), ("L", "skip")], 10)
        assert await answer_counts(conn, slot) == [
            AnswerCount(
                b, D20, D22, 10, [Question("Tried it?", [("Yes", 2), ("No", 1)], 1, seen=10)]
            )
        ]


async def test_different_questions_are_their_own_rows(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, b = await slot_with(
            conn, tmp_path, card("A", "landscape"), card("B", "portrait", "Again?")
        )
        await add(conn, b, [("B", "2")], 1)
        [count] = await answer_counts(conn, slot)
        assert count.questions == [
            Question("Tried it?", [("Yes", 0), ("No", 0)], 0, seen=1),
            Question("Again?", [("Yes", 0), ("No", 1)], 0, seen=1),
        ]


async def test_unknown_cards_and_choices_are_left_out(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, b = await slot_with(conn, tmp_path, card("L", "landscape"))
        await add(conn, b, [("ghost", "1"), ("L", "3"), ("L", "1")], 2)
        [count] = await answer_counts(conn, slot)
        assert count.questions == [Question("Tried it?", [("Yes", 1), ("No", 0)], 0, seen=2)]


async def test_bookings_with_nothing_list_zeros(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    async with pool.connection() as conn:
        slot, b = await slot_with(conn, tmp_path / "a", card("L", "landscape"))
        assert await answer_counts(conn, slot) == [
            AnswerCount(b, D20, D22, 0, [Question("Tried it?", [("Yes", 0), ("No", 0)], 0)])
        ]
        plain, p = await slot_with(conn, tmp_path / "b")
        assert await answer_counts(conn, plain) == [AnswerCount(p, D20, D22, 0, [])]


async def test_a_templated_card_reports_the_text_the_viewer_read(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        t = card("L", "landscape", "{q}?")
        t["content"]["choices"] = ["{a}", "No {b}"]
        slot, b = await slot_with(conn, tmp_path, t)
        await conn.execute(
            "update creatives set ad_parameters = %s",
            ('{"skipOffset":5,"vars":{"q":"Tried it","a":"Yes","bad":3}}',),
        )
        await add(conn, b, [("L", "1")], 1)
        [count] = await answer_counts(conn, slot)
        assert count.questions == [Question("Tried it?", [("Yes", 1), ("No {b}", 0)], 0, seen=1)]


async def test_a_malformed_creative_does_not_break_the_report(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, b = await slot_with(conn, tmp_path, card("L", "landscape"))
        await conn.execute("update creatives set ad_parameters = %s", ("not json",))
        await add(conn, b, [("L", "1")], 1)
        layers: list[Any] = [
            {"id": "x", "content": None},
            {"id": "y", "content": {"kind": "card", "question": None, "choices": None}},
            "not a layer",
            card("L", "landscape"),
        ]
        for c in (None, {"layers": None}, {"layers": layers}):
            await conn.execute("update creatives set creative = %s", (Jsonb(c),))
            [count] = await answer_counts(conn, slot)
            assert count.views == 1
        assert count.questions == [
            Question("", [], 0, seen=1),
            Question("Tried it?", [("Yes", 1), ("No", 0)], 0, seen=1),
        ]


async def test_bookings_of_one_slot_are_kept_apart_oldest_first(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot, a = await slot_with(conn, tmp_path, card("L", "landscape"))
        [(sha,)] = await (
            await conn.execute("select creative from bookings where id = %s", (a,))
        ).fetchall()
        b = await book(conn, slot, sha, D20, D22)
        await add(conn, a, [("L", "1")], 2)
        await add(conn, b, [], 3)  # views, no answers
        assert await answer_counts(conn, slot) == [
            AnswerCount(
                a, D20, D22, 2, [Question("Tried it?", [("Yes", 1), ("No", 0)], 0, seen=2)]
            ),
            AnswerCount(
                b, D20, D22, 3, [Question("Tried it?", [("Yes", 0), ("No", 0)], 0, seen=3)]
            ),
        ]


async def test_a_survey_booking_counts_its_scans(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    from test_survey import surveyed

    b, _ = await surveyed(pool, tmp_path)
    async with pool.connection() as conn:
        await conn.execute(
            "insert into scans (short_code, public_id) "
            "select short_code, 'more-' || n from scans, generate_series(1, 3) n"
        )
        await conn.execute(
            "insert into answers (booking_id, card, choice, scan_id) "
            "select %s, 'q', '1', min(id) from scans",
            (b,),
        )
        cur = await conn.execute("select slot_id from bookings where id = %s", (b,))
        row = await cur.fetchone()
        assert row
        slot: UUID = row[0]
        plain, _ = await slot_with(conn, tmp_path / "plain", card("p", "landscape"))
        [c] = await answer_counts(conn, slot)
        assert (c.survey, c.scans, c.questions[0].choices) == (True, 4, [("Yes", 1), ("No", 0)])
        [p] = await answer_counts(conn, plain)
        assert (p.survey, p.scans) == (False, 0)


async def test_a_survey_booking_counts_only_its_scans_answers(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    from test_survey import surveyed

    b, _ = await surveyed(pool, tmp_path)
    async with pool.connection() as conn:
        await conn.execute(
            "insert into answers (booking_id, card, choice, scan_id) "
            "select %s, 'q', '1', min(id) from scans",
            (b,),
        )
        # the same booking's ad on a web page in that slot: its /a/ answers have no scan
        await add(conn, b, [("q", "1"), ("q", "2")], views=0)
        cur = await conn.execute("select slot_id from bookings where id = %s", (b,))
        row = await cur.fetchone()
        assert row
        [c] = await answer_counts(conn, row[0])
        assert (c.scans, c.questions[0].choices) == (1, [("Yes", 1), ("No", 0)])


async def member_answers(
    conn: AsyncConnection, tmp: Path, yes_used: int, no_used: int, no_unused: int
) -> UUID:
    """A member survey ("Tried it?" Yes/No) answered by that many members, each on one scan,
    their coupons used at the till or not; returns the slot."""
    from test_scans import scan_id, scanned_at, survey_member_slot

    owner, screen, ad = await survey_member_slot(conn, tmp)
    plan = [("1", True)] * yes_used + [("2", True)] * no_used + [("2", False)] * no_unused
    for n, (choice, used) in enumerate(plan):
        sid = scan_id(await scanned_at(conn, ad, screen))
        await claim(conn, owner, sid, f"m-{n}")
        await answer_scan(conn, owner, sid, f"m-{n}", {"q": choice})
        if used:
            await conn.execute(
                "update scans set used_at = now(), used_reported_at = now() where public_id = %s",
                (sid,),
            )
    cur = await conn.execute("select slot_id from bookings where id = %s", (ad["booking"],))
    row = await cur.fetchone()
    assert row
    return row[0]


async def make_final(conn: AsyncConnection) -> None:
    """Moves the bookings 100 days back, their till reports before that: the figures are final."""
    await conn.execute(
        "update bookings set first_day = current_date - 100, last_day = current_date - 100"
    )
    await conn.execute(
        "update scans set used_reported_at = now() - interval '200 days' where used_at is not null"
    )


async def make_live(conn: AsyncConnection) -> date:
    """Moves the bookings to today, so their figures aren't final whatever the date; returns the
    day they will be (14-day coupons)."""
    cur = await conn.execute(
        "update bookings set first_day = current_date, last_day = current_date "
        "returning current_date + 14 + 9"
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def test_use_by_choice_waits_until_the_figures_are_final(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    """Two reports a day apart must not tell an advertiser who the one new coupon user was."""
    async with pool.connection() as conn:
        slot = await member_answers(conn, tmp_path, yes_used=5, no_used=5, no_unused=1)
        final_day = await make_live(conn)
        [c] = await answer_counts(conn, slot)
        assert c.questions[0].used is None
        assert c.final_day == final_day
        await make_final(conn)
        [c] = await answer_counts(conn, slot)
        assert c.questions[0].used == [5, 5]
        await conn.execute(  # the till reports a use after the figures are final
            "update scans set used_at = now(), used_reported_at = now() where used_at is null"
        )
        [c] = await answer_counts(conn, slot)
        assert c.questions[0].used == [5, 5]


async def test_use_by_choice_needs_k_users_per_choice(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await member_answers(conn, tmp_path, yes_used=5, no_used=5, no_unused=2)
        await make_final(conn)
        [c] = await answer_counts(conn, slot)
        assert c.members and c.scans == 12
        assert c.questions[0].choices == [("Yes", 5), ("No", 7)]
        assert c.questions[0].used == [5, 5]
        await conn.execute(
            "update scans set used_at = null where id = (select s.id from scans s "
            "join answers a on a.scan_id = s.id where a.choice = '2' and s.used_at is not null "
            "limit 1)"
        )
        [c] = await answer_counts(conn, slot)
        assert c.questions[0].used is None  # No: 4 users
        await conn.execute(
            "update scans set used_at = null where id in "
            "(select scan_id from answers where choice = '2')"
        )
        [c] = await answer_counts(conn, slot)
        assert c.questions[0].used is None  # No: 0 users
    assert K_ANONYMITY == 5


async def test_only_the_slots_verified_site_answers(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_app import ORIGIN, booked, booking_of, client

    media = Media(tmp_path / "media", ORIGIN)
    slot = (await booked(pool, tmp_path, media))[0]
    b = await booking_of(pool, slot)  # plays on example.com
    await plays_on(pool, slot, "localhost:8799")
    async with client(db_url, schema, media) as http:
        r = await http.get(f"/a/{b}?card=c1&choice=1", headers={"Origin": "https://example.com"})
        assert (r.status_code, r.headers["access-control-allow-origin"]) == (204, "*")
        for origin in ("https://other.example", "http://localhost:8799", "null", None):
            h = {} if origin is None else {"Origin": origin}
            assert (await http.get(f"/a/{b}?card=c2&choice=1", headers=h)).status_code == 204
    async with pool.connection() as conn:
        cur = await conn.execute("select card from answers")
        assert await cur.fetchall() == [("c1",)]
