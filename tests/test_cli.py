import re
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel.__main__ import run
from promoreel.bookings import ads_today
from exports import creative, make_export


async def test_cli_slot_book_cancel(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    overlay, tag = make_export(tmp_path / "export")

    assert await run(["slot", "Snacks grid"]) == 0
    slot = UUID(capsys.readouterr().out.strip())

    assert await run(["book", str(slot), str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 0
    booking = UUID(capsys.readouterr().out.strip())
    async with pool.connection() as conn:
        assert len(await ads_today(conn, slot, date(2026, 11, 21))) == 1

    assert await run(["cancel", str(booking)]) == 0
    async with pool.connection() as conn:
        assert await ads_today(conn, slot, date(2026, 11, 21)) == []

    assert await run(["book", "nope", str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 1
    capsys.readouterr()
    unknown = "00000000-0000-0000-0000-000000000000"
    assert await run(["book", unknown, str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 1
    assert capsys.readouterr().err.startswith("error: No such slot")


async def test_cli_scans(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    overlay, tag = make_export(tmp_path / "export")
    assert await run(["slot", "Checkout", "--placement", "screen"]) == 0
    slot = capsys.readouterr().out.strip()
    assert await run(["book", slot, str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 0
    booking = capsys.readouterr().out.strip()
    async with pool.connection() as conn:
        await conn.execute(
            "insert into short_links (code, booking_id, destination) values ('abc', %s, 'x')",
            (booking,),
        )
        await conn.execute("insert into scans (short_code) values ('abc')")
        await conn.execute(
            "insert into scans (short_code, member_token, member_at) values ('abc', 'm', now())"
        )
    assert await run(["scans", slot]) == 0
    out = capsys.readouterr().out.strip()
    assert out == f"{booking}  2026-11-20..2026-11-22  2 scans, 1 members, 0 used"
    async with pool.connection() as conn:
        await conn.execute(
            "update scans set used_at = now(), used_amount = 3360 where member_token = 'm'"
        )
    assert await run(["scans", slot]) == 0
    out = capsys.readouterr().out.strip()
    assert out == f"{booking}  2026-11-20..2026-11-22  2 scans, 1 members, 1 used, ¥3,360"


async def test_cli_answers(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    c = creative()
    q = {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}
    overlay, tag = make_export(
        tmp_path / "export", creative(layers=[*c["layers"], {"id": "q", "content": q}])
    )
    assert await run(["slot", "Checkout", "--placement", "screen"]) == 0
    slot = capsys.readouterr().out.strip()
    assert await run(["book", slot, str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 0
    booking = capsys.readouterr().out.strip()
    assert await run(["answers", slot]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{booking}  2026-11-20..2026-11-22  0 views",
        "  Tried it?  0 answered (—)",
        "    Yes  0",
        "    No  0",
        "    Skipped  0",
    ]
    async with pool.connection() as conn:
        for choice in ("1", "2", "skip"):
            await conn.execute(
                "insert into answers (booking_id, card, choice) values (%s, 'q', %s)",
                (booking, choice),
            )
        for _ in range(10):
            await conn.execute("insert into views (booking_id) values (%s)", (booking,))
    assert await run(["answers", slot]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{booking}  2026-11-20..2026-11-22  10 views",
        "  Tried it?  2 answered (20.0%)",
        "    Yes  1",
        "    No  1",
        "    Skipped  1",
    ]


async def test_cli_owner_slot_and_offer(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    overlay, tag = make_export(tmp_path / "export")

    assert await run(["integration", "Maruetsu", "https://shop.example/scan"]) == 0
    owner, key = capsys.readouterr().out.strip().split("\n")
    assert UUID(owner) and len(key) >= 43
    assert await run(["slot", "Checkout", "--integration", owner]) == 0
    slot = capsys.readouterr().out.strip()
    days = ["2026-11-20", "2026-11-22"]
    offer = ["--offer", "10% off Pocky", "--code", "POCKY10"]
    assert await run(["book", slot, str(overlay), str(tag), *days, *offer]) == 0
    booking = UUID(capsys.readouterr().out.strip())
    async with pool.connection() as conn:
        cur = await conn.execute("select offer_code from bookings where id = %s", (booking,))
        assert await cur.fetchone() == ("POCKY10",)
    assert await run(["book", slot, str(overlay), str(tag), *days, "--code", "C"]) == 1
    seven = ["--offer", "Free gift", "--code", "pocky10", "--valid-days", "7"]
    assert await run(["book", slot, str(overlay), str(tag), *days, *seven]) == 0
    week = UUID(capsys.readouterr().out.strip())
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select offer_code, coupon_days from bookings where id = %s", (week,)
        )
        assert await cur.fetchone() == ("POCKY10", 7)
    assert await run(["book", slot, str(overlay), str(tag), *days, "--valid-days", "7"]) == 1


async def test_cli_says_what_is_wrong_without_a_traceback(
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("PROMOREEL_DATABASE_URL", raising=False)
    assert await run(["slot", "Snacks grid"]) == 1
    assert capsys.readouterr().err == "error: set PROMOREEL_DATABASE_URL\n"

    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.delenv(
        "PROMOREEL_ORIGIN", raising=False
    )  # booking stores no origin: it needs none
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    overlay, tag = make_export(tmp_path / "export")
    assert await run(["slot", "Snacks grid"]) == 0
    slot = capsys.readouterr().out.strip()
    assert await run(["book", slot, str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 0
    capsys.readouterr()
    for f in (tmp_path / "media" / "assets").iterdir():
        f.unlink()

    tag.write_text("<VAST><Ad>", encoding="utf-8")
    assert await run(["book", slot, str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 1
    assert capsys.readouterr().err.startswith(f"error: {tag}: not XML")
    assert list((tmp_path / "media" / "assets").iterdir()) == []  # a bad tag stores nothing


async def test_cli_book_survey(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    c = creative()
    q = {"id": "q", "content": {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}}
    qr = {"id": "qr", "content": {"kind": "qr"}}
    overlay, tag = make_export(tmp_path / "export", creative(layers=[*c["layers"], q, qr]))
    assert await run(["slot", "Checkout", "--placement", "screen"]) == 0
    slot = capsys.readouterr().out.strip()
    days = ["2026-11-20", "2026-11-22"]
    assert await run(["book", slot, str(overlay), str(tag), *days, "--survey"]) == 0
    booking = UUID(capsys.readouterr().out.strip())
    async with pool.connection() as conn:
        cur = await conn.execute("select survey from bookings where id = %s", (booking,))
        assert await cur.fetchone() == (True,)
    assert (
        await run(["book", slot, str(overlay), str(tag), *days, "--offer", "x", "--survey"]) == 1
    )
    err = capsys.readouterr().err
    assert "survey" in err and "offer" in err


async def test_cli_answers_of_a_survey(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from test_scans import a_screen, scanned_at

    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    c = creative()
    q = {"id": "q", "content": {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}}
    qr = {"id": "qr", "content": {"kind": "qr"}}
    overlay, tag = make_export(tmp_path / "export", creative(layers=[*c["layers"], q, qr]))
    assert await run(["slot", "Checkout", "--placement", "screen"]) == 0
    slot = capsys.readouterr().out.strip()
    days = ["2026-11-20", "2026-11-22"]
    assert await run(["book", slot, str(overlay), str(tag), *days, "--survey"]) == 0
    booking = capsys.readouterr().out.strip()
    async with pool.connection() as conn:
        ad = (await ads_today(conn, UUID(slot), date(2026, 11, 21)))[0]
        screen = await a_screen(conn, UUID(slot))
        for _ in range(4):
            await scanned_at(conn, ad, screen)
        await conn.execute(
            "insert into answers (booking_id, card, choice, scan_id) "
            "select %s, 'q', '2', min(id) from scans",
            (booking,),
        )
    assert await run(["answers", slot]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{booking}  2026-11-20..2026-11-22  4 scans",
        "  Tried it?  1 answered (25.0%)",
        "    Yes  0",
        "    No  1",
        "    Skipped  0",
    ]


async def test_cli_answers_of_a_member_survey(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from test_answers import make_final, make_live, member_answers

    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    async with pool.connection() as conn:
        slot = await member_answers(conn, tmp_path, yes_used=5, no_used=5, no_unused=2)
        final_day = await make_live(conn)
    assert await run(["answers", str(slot)]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "  Tried it?  12 answered (100.0%)",
        "    Yes  5",
        "    No  7",
        "    Skipped  0",
        f"    Coupon use by choice shows from {final_day}, when no coupon can still be used",
    ]
    async with pool.connection() as conn:
        await make_final(conn)
    assert await run(["answers", str(slot)]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "  Tried it?  12 answered (100.0%)",
        "    Yes  5  (5 used)",
        "    No  7  (5 used)",
        "    Skipped  0",
    ]
    async with pool.connection() as conn:
        await conn.execute(
            "update scans set used_at = null where id in "
            "(select scan_id from answers where choice = '2')"
        )
    assert await run(["answers", str(slot)]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "  Tried it?  12 answered (100.0%)",
        "    Yes  5",
        "    No  7",
        "    Skipped  0",
        "    Coupon use by choice shows from 5 coupon users per choice",
    ]


async def test_cli_operator_prints_a_link(
    db_url: str,
    schema: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    assert await run(["operator", "op@example.com"]) == 0
    first = capsys.readouterr().out.strip()
    assert re.fullmatch(r"http://promoreel.test/link/[\w-]+", first)
    assert await run(["operator", "op@example.com"]) == 0
    assert capsys.readouterr().out.strip() != first
    assert await run(["link", "op@example.com"]) == 0
    assert re.fullmatch(r"http://promoreel.test/link/[\w-]+", capsys.readouterr().out.strip())


async def test_cli_link_for_an_unknown_email(
    db_url: str,
    schema: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    assert await run(["link", "nobody@example.com"]) == 1
    assert "error: no account for nobody@example.com" in capsys.readouterr().err


async def test_cli_operator_and_link_need_the_origin(
    db_url: str,
    schema: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.delenv("PROMOREEL_ORIGIN", raising=False)
    for command in ("operator", "link"):
        assert await run([command, "op@example.com"]) == 1
        assert capsys.readouterr().err.strip() == "error: set PROMOREEL_ORIGIN"


async def test_cli_book_writes_to_r2_when_on(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from promoreel.r2 import R2
    from test_assets import Stub

    stub = Stub()
    monkeypatch.setattr(
        "promoreel.__main__.r2_from_env", lambda: R2(stub, "b", "https://cdn.example")
    )
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    overlay, tag = make_export(tmp_path / "export")
    assert await run(["slot", "Checkout", "--placement", "screen"]) == 0
    slot = capsys.readouterr().out.strip()
    assert await run(["book", slot, str(overlay), str(tag), "2026-11-20", "2026-11-22"]) == 0
    keys = {k for k, _ in stub.objects.items()}
    assert len(keys) == 2 and all(k.startswith("assets/") for k in keys)


async def test_cli_book_takes_a_kind(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROMOREEL_DATABASE_URL", db_url)
    monkeypatch.setenv("PROMOREEL_SCHEMA", schema)
    monkeypatch.setenv("PROMOREEL_ORIGIN", "http://promoreel.test")
    monkeypatch.setenv("PROMOREEL_MEDIA_DIR", str(tmp_path / "media"))
    overlay, tag = make_export(tmp_path / "export")
    assert await run(["slot", "Checkout", "--placement", "screen"]) == 0
    slot = capsys.readouterr().out.strip()
    async with pool.connection() as conn:
        await conn.execute(
            "insert into dayparts (slot_id, name, color, positions)"
            " values (%s, 'Rush', '#e06666', 1)",
            (slot,),
        )
    book = ["book", slot, str(overlay), str(tag), "2026-11-20", "2026-11-22"]
    assert await run(book) == 1
    assert capsys.readouterr().err == "error: Choose a kind.\n"
    assert await run([*book, "--kind", "Rush"]) == 0
    booking = capsys.readouterr().out.strip()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select d.name from bookings b join dayparts d on d.id = b.daypart_id where b.id = %s",
            (booking,),
        )
        assert await cur.fetchone() == ("Rush",)
