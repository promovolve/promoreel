import json
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import LiteralString
from uuid import UUID, uuid4

import httpx
import promoreel
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel.app import create_app
from promoreel.bookings import book
from promoreel.creatives import Creative, ingest
from promoreel.media import Media
from promoreel.slots import create_slot
from promoreel.writer import WebGate
from helpers import SITE, as_screen, plays_on
from exports import make_export
from helpers import paint

ORIGIN = "http://promoreel.test"
NOW = datetime(2026, 11, 21, 3, 0, tzinfo=UTC)  # noon in Tokyo


@asynccontextmanager
async def client(
    db_url: str, schema: str, media: Media, now: datetime = NOW
) -> AsyncGenerator[httpx.AsyncClient]:
    app = create_app(db_url, media, schema=schema, now=lambda: now)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            yield c


async def booked(pool: AsyncConnectionPool, tmp: Path, media: Media) -> tuple[UUID, Creative]:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Snacks grid")
        overlay, tag = make_export(tmp / "export")
        c = await ingest(conn, media, overlay, tag)
        await book(conn, slot.id, c.sha256, date(2026, 11, 21), date(2026, 11, 21))
    return slot.id, c


async def test_slot_json_lists_todays_ads(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, c = await booked(pool, tmp_path, media)
    async with client(db_url, schema, media) as http:
        r = await http.get(f"/slot/{slot}")
    assert r.status_code == 200
    body = r.json()
    assert body["slot"] == str(slot)
    assert [(a["video"], a["creative"]) for a in body["ads"]] == [
        (c.video_url, media.absolute(c.creative))
    ]


async def test_slot_json_is_public_and_short_cached(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, _ = await booked(pool, tmp_path, media)
    async with client(db_url, schema, media) as http:
        r = await http.get(f"/slot/{slot}")
    assert r.headers["access-control-allow-origin"] == "*"
    assert r.headers["cache-control"] == "public, max-age=60"


async def test_unknown_and_malformed_slot_404(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        for path in (f"/slot/{uuid4()}", "/slot/not-a-uuid"):
            r = await http.get(path)
            assert (r.status_code, r.json()) == (404, {"error": "no such slot"})


async def test_empty_slot_has_no_ads(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Drinks")
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        r = await http.get(f"/slot/{slot.id}")
    assert r.json() == {"slot": str(slot.id), "ads": []}


async def test_media_fonts_allow_any_origin(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    _, c = await booked(pool, tmp_path, media)
    font = c.creative["fonts"][0]["src"].removeprefix(ORIGIN)
    async with client(db_url, schema, media) as http:
        r = await http.get(font, headers={"Origin": "https://shop.example"})
    assert r.status_code == 200
    assert r.content == b"TTF-brand"
    assert r.headers["access-control-allow-origin"] == "*"


async def test_slot_serves_today_in_the_slots_timezone(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, _ = await booked(pool, tmp_path, media)  # booked for the 21st only
    early = datetime(2026, 11, 20, 23, 0, tzinfo=UTC)  # 08:00 on the 21st in Tokyo
    async with client(db_url, schema, media, now=early) as http:
        r = await http.get(f"/slot/{slot}")
    assert len(r.json()["ads"]) == 1


async def test_media_urls_take_the_origin_the_app_runs_at(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    # Booked while the laptop had another address: the ad's files follow the app, not the old one.
    slot, _ = await booked(pool, tmp_path, Media(tmp_path / "media", "http://old.test"))
    async with client(db_url, schema, Media(tmp_path / "media", ORIGIN)) as http:
        ad = (await http.get(f"/slot/{slot}")).json()["ads"][0]
    assert ad["creative"]["fonts"][0]["src"].startswith(f"{ORIGIN}/media/assets/")
    assert ad["creative"]["layers"][0]["content"]["src"].startswith(f"{ORIGIN}/media/assets/")


async def test_media_is_immutable_and_never_runs_script(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    _, c = await booked(pool, tmp_path, media)
    async with client(db_url, schema, media) as http:
        r = await http.get(c.creative["fonts"][0]["src"])
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"  # named by its hash
    assert (
        r.headers["content-security-policy"]
        == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    )
    assert r.headers["x-content-type-options"] == "nosniff"


async def booking_of(pool: AsyncConnectionPool, slot: UUID) -> UUID:
    async with pool.connection() as conn:
        cur = await conn.execute("select id from bookings where slot_id = %s", (slot,))
        [(b,)] = await cur.fetchall()
    await plays_on(pool, slot)
    return b


async def rows(pool: AsyncConnectionPool, q: LiteralString) -> list[tuple[object, ...]]:
    async with pool.connection() as conn:
        return await (await conn.execute(q)).fetchall()


async def test_an_answer_pixel_records_one_row(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    async with client(db_url, schema, media) as http:
        r = await http.get(f"/a/{b}?card=card-3&choice=2", headers=SITE)
    assert r.status_code == 204
    assert r.headers["cache-control"] == "no-store"
    assert await rows(pool, "select booking_id, card, choice from answers") == [(b, "card-3", "2")]
    async with client(db_url, schema, media) as http:
        assert (await http.get(f"/a/{b}?card=card-3&choice=skip", headers=SITE)).status_code == 204
    assert len(await rows(pool, "select 1 from answers where choice = 'skip'")) == 1


async def test_answers_are_limited_per_address(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates: list[WebGate] = []
    monkeypatch.setattr("promoreel.app.WebGate", lambda: gates.append(WebGate()) or gates[-1])
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    async with client(db_url, schema, media) as http:  # the writer flushes as it closes
        for _ in range(30):
            assert (await http.get(f"/a/{b}?card=c&choice=1", headers=SITE)).status_code == 204
        for _ in range(3):
            r = await http.get(f"/a/{b}?card=c&choice=1", headers=SITE)
    assert (r.status_code, r.headers["cache-control"]) == (204, "no-store")
    assert len(await rows(pool, "select 1 from answers")) == 30
    assert gates[0].pending == 0  # a refused answer gives its place in the writer's queue back


async def test_a_stranger_previews_only_active_slots(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, _ = await booked(pool, tmp_path, media)
    async with client(db_url, schema, media) as http:
        assert (await http.get(f"/slot/{slot}?preview=1")).status_code == 200
        for status in ("pending", "rejected"):
            async with pool.connection() as conn:
                await conn.execute("update slots set status = %s where id = %s", (status, slot))
            assert (await http.get(f"/slot/{slot}?preview=1")).status_code == 404, status


async def test_the_public_slot_answer_is_cached_briefly(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, _ = await booked(pool, tmp_path, media)
    clock = [NOW]
    app = create_app(db_url, media, schema=schema, now=lambda: clock[0])
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as http:
            assert len((await http.get(f"/slot/{slot}")).json()["ads"]) == 1
            async with pool.connection() as conn:
                await conn.execute("delete from bookings where slot_id = %s", (slot,))
            clock[0] = NOW + timedelta(seconds=4)
            r = await http.get(f"/slot/{slot}")
            assert len(r.json()["ads"]) == 1  # the answer of 4 s ago
            assert r.headers["cache-control"] == "public, max-age=60"
            assert (await http.get(f"/slot/{slot}?preview=1")).json()["ads"] == []  # never cached
            clock[0] = NOW + timedelta(seconds=5)
            assert (await http.get(f"/slot/{slot}")).json()["ads"] == []


async def test_a_view_beacon_records_one_row(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    async with client(db_url, schema, media) as http:
        r = await http.post(f"/v/{b}", content=b"", headers={"Content-Type": "text/plain", **SITE})
    assert r.status_code == 204
    assert await rows(pool, "select booking_id from views") == [(b,)]


async def test_pixels_ignore_junk(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    async with client(db_url, schema, media) as http:
        for path in (
            f"/a/{uuid4()}?card=c&choice=1",
            "/a/not-a-uuid?card=c&choice=1",
            f"/a/{b}?card=c&choice=7",
            f"/a/{b}?card=c&choice=0",
            f"/a/{b}?card=c&choice=01",
            f"/a/{b}?card=a%20b&choice=1",
            f"/a/{b}?card={'x' * 65}&choice=1",
            f"/a/{b}?choice=1",
            f"/a/{b}?card=c",
        ):
            assert (await http.get(path, headers=SITE)).status_code == 204, path
        for path in (f"/v/{uuid4()}", "/v/not-a-uuid"):
            assert (await http.post(path, headers=SITE)).status_code == 204, path
    assert await rows(pool, "select * from answers") == []
    assert await rows(pool, "select * from views") == []


def test_pixels_stay_out_of_the_access_log(db_url: str, schema: str, tmp_path: Path) -> None:
    create_app(db_url, Media(tmp_path / "media", ORIGIN), schema=schema)
    log = logging.getLogger("uvicorn.access")

    def line(method: str, path: str) -> logging.LogRecord:
        args = ("10.0.0.7:51773", method, path, "1.1", 204)
        return log.makeRecord(log.name, logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None)

    assert not log.filter(line("GET", f"/a/{uuid4()}?card=c&choice=1"))
    assert not log.filter(line("POST", f"/v/{uuid4()}"))
    assert not log.filter(line("GET", "/q/Sz_YLC3M"))
    assert not log.filter(line("GET", "/s/abc"))
    assert not log.filter(line("POST", "/s/abc"))
    assert log.filter(line("GET", f"/slot/{uuid4()}"))


async def test_web_event_is_204_and_recorded(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    play = uuid4()
    async with client(db_url, schema, media) as http:
        r = await http.post(f"/p/{b}/{play}/impression", headers=SITE)
        assert r.status_code == 204
        assert r.headers["cache-control"] == "no-store"
    # written by the time the app has stopped; the server's clock gives the time
    assert await rows(
        pool, "select id, booking_id, screen_id, milestone, started_at, ip from plays"
    ) == [(play, b, None, 1, NOW, None)]


async def test_web_junk_is_204_and_keeps_nothing(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    play = uuid4()
    async with client(db_url, schema, media) as http:
        for path in (
            f"/p/{uuid4()}/{play}/impression",  # no such booking
            f"/p/not-a-uuid/{play}/impression",
            f"/p/{b}/not-a-uuid/impression",
            f"/p/{b}/{play}/progress",  # a screen's event, not a page's
            f"/p/{b}/{play}/nope",
        ):
            r = await http.post(path, headers=SITE)
            assert (r.status_code, r.headers["cache-control"]) == (204, "no-store"), path
    assert await rows(pool, "select * from plays") == []


async def test_web_events_past_the_gate_are_dropped(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("promoreel.app.WebGate", lambda: WebGate(0))
    media = Media(tmp_path / "media", ORIGIN)
    b = await booking_of(pool, (await booked(pool, tmp_path, media))[0])
    async with client(db_url, schema, media) as http:
        assert (await http.post(f"/p/{b}/{uuid4()}/impression", headers=SITE)).status_code == 204
        assert (await http.post(f"/v/{b}", headers=SITE)).status_code == 204
    assert await rows(pool, "select * from plays") == []
    assert await rows(pool, "select * from views") == []


def test_p_stays_out_of_the_access_log(db_url: str, schema: str, tmp_path: Path) -> None:
    create_app(db_url, Media(tmp_path / "media", ORIGIN), schema=schema)
    log = logging.getLogger("uvicorn.access")
    args = ("10.0.0.7:51773", "POST", f"/p/{uuid4()}/{uuid4()}/impression", "1.1", 204)
    record = log.makeRecord(log.name, logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None)
    assert not log.filter(record)


def test_one_use_links_stay_out_of_the_access_log(
    db_url: str, schema: str, tmp_path: Path
) -> None:
    """A passkey link or an invite in a log line could be used by whoever reads the log."""
    create_app(db_url, Media(tmp_path / "media", ORIGIN), schema=schema)
    log = logging.getLogger("uvicorn.access")
    # the language switch on those pages carries their path in ?next=
    links = ("/link/abc", "/join/abc", "/lang/ja?next=/link/abc", "/lang/en?next=%2Fjoin%2Fabc")
    for path in links:
        args = ("10.0.0.7:51773", "GET", path, "1.1", 200)
        record = log.makeRecord(
            log.name, logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None
        )
        assert not log.filter(record), path


async def http_get(db_url: str, schema: str, media: Media, path: str):
    async with client(db_url, schema, media) as http:
        return await http.get(path, headers={"Origin": "https://shop.example"})


async def test_preview_has_no_tracking_urls(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, _ = await booked(pool, tmp_path, media)
    b = await booking_of(pool, slot)
    async with client(db_url, schema, media) as http:
        real = (await http.get(f"/slot/{slot}")).json()["ads"]
        seen = (await http.get(f"/slot/{slot}?preview=1")).json()["ads"]
        player = await http.get(
            "/static/design/player.js", headers={"Origin": "https://shop.example"}
        )
    assert (real[0]["views"], real[0]["track"]) == (f"{ORIGIN}/v/{b}", f"{ORIGIN}/p/{b}")
    assert "views" not in seen[0] and "track" not in seen[0]
    assert player.headers.get("access-control-allow-origin") == "*"  # other sites load the player
    chunk = await http_get(db_url, schema, media, "/static/design/assets/messages-x.js")
    assert chunk.headers.get("access-control-allow-origin") == "*"  # and the chunks it imports


async def test_static_files_revalidate_unless_named_by_their_hash(
    db_url: str, schema: str, tmp_path: Path
) -> None:
    """A deploy changes app.css or design.js under the same name: browsers ask again every time
    (a 304 when unchanged). Vite's chunks carry their hash in the name, so they never change."""
    media = Media(tmp_path / "media", ORIGIN)
    built = sorted((Path(promoreel.__file__).parent / "static/design/assets").glob("*.js"))
    async with client(db_url, schema, media) as http:
        css = await http.get("/static/app.css")
        again = await http.get("/static/app.css", headers={"If-None-Match": css.headers["etag"]})
        chunk = await http.get(f"/static/design/assets/{built[0].name}") if built else None
        # mid-deploy, an old pod lacks a new chunk: its 404 must not be kept for a year
        missing = await http.get("/static/design/assets/not-built-yet.js")
    assert css.headers["cache-control"] == "no-cache"
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-cache"
    assert again.status_code == 304
    if chunk is not None:  # only once `npm run build` has made them
        assert chunk.headers["cache-control"] == "public, max-age=31536000, immutable"


async def test_a_page_slot_plays_the_kind_in_force(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    async with pool.connection() as conn:
        slot = (await create_slot(conn, "Page")).id
        kinds = await paint(conn, slot, {(5, 12): "Rush", (5, 13): "Day"})
        for name in ("rush", "day"):
            overlay, tag = make_export(tmp_path / name)
            c = await ingest(conn, media, overlay, tag)
            await book(
                conn,
                slot,
                c.sha256,
                date(2026, 11, 21),
                date(2026, 11, 21),
                daypart_id=kinds[name.capitalize()],
            )
    async with client(db_url, schema, media) as http:
        ads = (await http.get(f"/slot/{slot}")).json()["ads"]
        assert len(ads) == 1
        async with pool.connection() as conn:
            await paint(conn, slot, {(5, 13): "Day"})
        ads = (await http.get(f"/slot/{slot}")).json()["ads"]
    assert len(ads) == 1  # the booked date keeps its hours; the template no longer reaches it


async def test_embed_of_a_screen_slot_serves_no_ads_but_its_preview_does(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", ORIGIN)
    slot, _ = await booked(pool, tmp_path, media)
    async with pool.connection() as conn:
        await as_screen(conn, slot)
    async with client(db_url, schema, media) as http:
        assert (await http.get(f"/slot/{slot}")).json() == {"slot": str(slot), "ads": []}
        preview = (await http.get(f"/slot/{slot}?preview=1")).json()
    assert len(preview["ads"]) == 1
    # with own content and a free position: the screen's loop, the booking then own content
    from promoreel.playlist import add
    from test_playlist import _ad, _org  # pyright: ignore[reportPrivateUsage]

    org = await _org(pool, "own@example.com")
    async with pool.connection() as conn:
        await conn.execute("update slots set org_id = %s where id = %s", (org.id, slot))
        await conn.execute("update dayparts set positions = 2 where slot_id = %s", (slot,))
        await add(conn, org.id, slot, await _ad(conn, org, 8, "Own"))
    async with client(db_url, schema, media) as http:
        ads = (await http.get(f"/slot/{slot}?preview=1")).json()["ads"]
    assert ["booking" in a for a in ads] == [True, False, False]  # 2 to sell and the owner's 1
    assert ads[1]["creative"]["duration"] == 8


async def test_preview_has_widgets_from_the_first_screen(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_playlist import _org, _widget_slot  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]
    from test_weather import SAMPLE, TODAY  # noqa: PLC0415

    org = await _org(pool, "w@example.com")
    async with pool.connection() as conn:
        slot, _ = await _widget_slot(conn, org, 13, "weather")
        bare, _ = await _widget_slot(conn, org, None, "weather", name="Bare")
        for s in (slot, bare):
            await as_screen(conn, s)
        await conn.execute("update screens set paired_at = now()")

    async def fetch(office: str) -> bytes:
        return SAMPLE

    app = create_app(
        db_url, Media(tmp_path / "media", ORIGIN), schema=schema,
        now=lambda: datetime.combine(TODAY, NOW.timetz()), weather_fetch=fetch,
    )  # fmt: skip
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http:
            seen = (await http.get(f"/slot/{slot}?preview=1")).json()["ads"]
            none = (await http.get(f"/slot/{bare}?preview=1")).json()["ads"]
    assert len(seen) == 2 and "forecast" in json.dumps(seen[1])
    assert len(none) == 1


async def test_a_body_over_a_mebibyte_is_refused_but_uploads_have_their_own_cap(
    ui_at: httpx.AsyncClient,
) -> None:
    """A few huge anonymous POSTs would use up a pod's memory; uploads cap their own bodies."""
    from promoreel.app import MAX_BODY  # noqa: PLC0415

    big = b"x" * (MAX_BODY + 1)
    for path in ("/passkey/login/finish", "/owner/v1/scans/x/member", "/screen/plays", "/login"):
        r = await ui_at.post(path, content=big, headers={"Content-Type": "application/json"})
        assert r.status_code == 413, path

    async def chunked() -> AsyncGenerator[bytes]:  # no Content-Length to refuse it by
        for _ in range(MAX_BODY // 65536 + 1):
            yield b"x" * 65536

    r = await ui_at.post("/passkey/login/finish", content=chunked())
    assert r.status_code == 413 and "content-length" not in r.request.headers
    r = await ui_at.post("/op/site/sample", content=big)  # not the logo's form
    assert r.status_code == 413
    r = await ui_at.post("/passkey/login/finish", content=b"x" * MAX_BODY)  # at the limit: read
    assert r.status_code != 413
    r = await ui_at.post("/api/assets/x.png", content=big)  # not signed in, but not too large
    assert r.status_code != 413


async def test_pages_send_security_headers(
    ui_at: httpx.AsyncClient, pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """No other site frames a page, nothing is sniffed, no URL leaks in a Referer, and a browser
    that came over https stays on it. The public paths keep the headers they already had."""
    media = Media(tmp_path / "media", "https://promoreel.test")  # `ui_at`'s own
    slot, c = await booked(pool, tmp_path, media)
    page = await ui_at.get("/login")
    part = await ui_at.get("/login", headers={"HX-Request": "true"})
    json_ = await ui_at.get(f"/slot/{slot}")
    missing = await ui_at.get("/no-such-page")
    preflight = await ui_at.options("/screen/plays")
    assert page.status_code == part.status_code == json_.status_code == 200
    assert (missing.status_code, preflight.status_code) == (404, 204)
    for r in (page, part, json_, missing, preflight):
        assert "frame-ancestors 'self'" in r.headers["content-security-policy"], r.url
        assert "base-uri 'none'" in r.headers["content-security-policy"], r.url
        assert r.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()", r.url
        assert r.headers["x-content-type-options"] == "nosniff", r.url
        assert r.headers["referrer-policy"] == "same-origin", r.url
        assert r.headers["strict-transport-security"] == "max-age=31536000", r.url
    assert json_.headers["access-control-allow-origin"] == "*"
    assert json_.headers["cache-control"] == "public, max-age=60"
    assert preflight.headers["access-control-allow-origin"] == "*"
    font = await ui_at.get(c.creative["fonts"][0]["src"])
    assert font.status_code == 200
    assert (
        font.headers["content-security-policy"]
        == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    )  # the media's own, not the pages'
    assert font.headers["cache-control"] == "public, max-age=31536000, immutable"
    again = await ui_at.get(
        c.creative["fonts"][0]["src"], headers={"If-None-Match": font.headers["etag"]}
    )  # a 304's headers replace the cached ones: still the media's
    assert again.status_code == 304
    assert again.headers["content-security-policy"] == font.headers["content-security-policy"]

    local = Media(tmp_path / "local", "http://localhost:8140")  # plain http: HSTS would lock it
    async with client(db_url, schema, local) as http:
        r = await http.get("/login")
    assert r.headers["referrer-policy"] == "same-origin"
    assert "strict-transport-security" not in r.headers


async def test_api_docs_are_off(ui_at: httpx.AsyncClient) -> None:
    """The route list is nobody's business."""
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await ui_at.get(path)).status_code == 404, path
