import contextlib
import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from ohra import AskTimeoutError
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from promoreel import accounts, messages
from promoreel.app import create_app
from promoreel.accounts import Org
from promoreel.bookings import book, next_midnight
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel import pairing, routes_screen, writer
from promoreel.playlist import add, add_widget, create_reel, sample_now, save_reel_week, set_sample
from promoreel.plays import record_upload
from promoreel.scans import scan_counts
from promoreel.screens import paired_count
from promoreel.slots import approve_slot, create_slot
from helpers import as_screen
from exports import creative, make_export
from helpers import paint, paired_over_http, serve
from test_playlist import _ad, _org, _slot  # pyright: ignore[reportPrivateUsage]

ORIGIN = "http://promoreel.test"
NOW = datetime(2026, 11, 21, 3, 0, tzinfo=UTC)  # noon in Tokyo
DAY = date(2026, 11, 21)
QR = {"id": "qr", "content": {"kind": "qr", "color": "#000000", "background": "#ffffff"}}


def app_for(db_url: str, schema: str, tmp: Path) -> FastAPI:
    return create_app(db_url, Media(tmp / "media", ORIGIN), schema=schema, now=lambda: NOW)


@asynccontextmanager
async def asgi(app: FastAPI) -> AsyncGenerator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            yield c


async def slot_with_ad(pool: AsyncConnectionPool, tmp: Path) -> tuple[UUID, str]:
    """A slot with a QR ad booked today; returns the slot and the creative's sha."""
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
        c = creative()
        c["layers"].append(QR)
        overlay, tag = make_export(tmp / f"export-{slot.id}", c)
        cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
        await book(conn, slot.id, cr.sha256, DAY, DAY)
    return slot.id, cr.sha256


async def paired(
    http: httpx.AsyncClient, pool: AsyncConnectionPool, slot: UUID, app: FastAPI | None = None
) -> dict[str, str]:
    return (await paired_over_http(http, slot, app=app))[1]


def qr_url(ad: dict[str, Any]) -> str:
    return next(lr for lr in ad["creative"]["layers"] if lr["id"] == "qr")["click"]["url"]


async def test_pair_then_state(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        r = await http.get("/screen/state", headers=auth)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["slot"] == str(slot)
    assert re.fullmatch("Till · [0-9A-F]{4}", body["name"])  # which screen it is
    assert "token" not in body  # a day old, a new one comes with the state
    assert body["until"] == next_midnight("Asia/Tokyo", NOW).isoformat()
    assert (
        body["seconds"] == 12 * 3600
    )  # left until then, by this clock: a screen's own may be off
    assert len(body["ads"]) == 1
    assert qr_url(body["ads"][0]).startswith(f"{ORIGIN}/q/")


async def test_a_scan_origin_moves_only_the_qr_links(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    app = create_app(
        db_url,
        Media(tmp_path / "media", ORIGIN),
        schema=schema,
        now=lambda: NOW,
        scan_origin="http://192.168.0.2:8150",
    )
    async with asgi(app) as http:
        auth = await paired(http, pool, slot)
        ad = (await http.get("/screen/state", headers=auth)).json()["ads"][0]
    assert qr_url(ad).startswith("http://192.168.0.2:8150/q/")
    logo = next(lr for lr in ad["creative"]["layers"] if lr["id"] == "logo")
    assert logo["content"]["src"].startswith(f"{ORIGIN}/media/")  # media stays put


async def test_a_day_old_token_comes_back_new_with_the_state(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        old = await paired(http, pool, slot)
        async with pool.connection() as conn:
            await conn.execute("update screens set token_at = now() - interval '25 hours'")
        token = (await http.get("/screen/state", headers=old)).json()["token"]
        new = {"Authorization": f"Bearer {token}"}
        assert (await http.get("/screen/state", headers=new)).status_code == 200
        assert (await http.get("/screen/state", headers=old)).status_code == 401


async def test_state_without_a_token_is_401(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        for headers in ({}, {"Authorization": "Bearer nope"}):
            r = await http.get("/screen/state", headers=headers)
            assert (r.status_code, r.json()) == (401, {"error": "not paired"})


async def test_a_screen_waits_for_its_code_to_be_claimed(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes_screen, "WAIT_S", 0.1)
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
    app = app_for(db_url, schema, tmp_path)
    async with asgi(app) as http:
        r = await http.post("/screen/pair")
        assert r.status_code == 200 and r.json()["seconds"] == 900
        wait = {"code": r.json()["code"], "secret": r.json()["secret"]}
        r = await http.post("/screen/pair/wait", json=wait)
        assert (r.status_code, r.json()) == (202, {"waiting": True})  # so it waits again
        monkeypatch.setattr(routes_screen, "WAIT_S", 5)
        waiting = asyncio.create_task(http.post("/screen/pair/wait", json=wait))
        await asyncio.sleep(0.1)
        sid = await app.state.pairings.claim(wait["code"], slot.id, "test", name="Till")
        r = await waiting  # answered as the code is claimed
        assert r.status_code == 200 and r.json()["screen"] == str(sid)
        first = {"Authorization": f"Bearer {r.json()['token']}"}
        # its answer lost, it waits again: the same screen, a new token
        r = await http.post("/screen/pair/wait", json=wait)
        assert r.status_code == 200 and r.json()["screen"] == str(sid)
        assert (await http.get("/screen/state", headers=first)).status_code == 401
        r = await http.post("/screen/pair/wait", json={**wait, "secret": "nope"})
        assert (r.status_code, r.json()) == (410, {"error": "expired"})  # so it asks again


async def test_a_wait_its_screen_left_pairs_nothing(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes_screen, "WAIT_S", 1)
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
    async with serve(app := app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            shown = (await http.post("/screen/pair")).json()
            wait = {"code": shown["code"], "secret": shown["secret"]}
            left = asyncio.create_task(http.post("/screen/pair/wait", json=wait))
            await asyncio.sleep(0.2)
            left.cancel()  # the screen reloaded, and shows another code
            with contextlib.suppress(asyncio.CancelledError):
                await left
            await asyncio.sleep(0.2)
            assert await app.state.pairings.claim(wait["code"], slot.id, "test", name="Till")
            await asyncio.sleep(0.5)
    async with pool.connection() as conn:  # no screen whose token nobody got
        assert await paired_count(conn, slot.id) == 0


async def test_a_claim_for_a_slot_that_became_a_page_is_gone(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
    app = app_for(db_url, schema, tmp_path)
    async with asgi(app) as http:
        r = await http.post("/screen/pair")
        wait = {"code": r.json()["code"], "secret": r.json()["secret"]}
        assert await app.state.pairings.claim(wait["code"], slot.id, "test", name="Till")
        async with pool.connection() as conn:
            await conn.execute("update slots set placement = 'page' where id = %s", (slot.id,))
        r = await http.post("/screen/pair/wait", json=wait)
        assert (r.status_code, r.json()) == (410, {"error": "expired"})


async def test_screen_cors_preflight(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        r = await http.options(
            "/screen/state",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert r.status_code == 204
        assert r.headers["access-control-allow-origin"] == "*"
        assert r.headers["access-control-allow-headers"] == "Authorization, Content-Type"
        assert r.headers["access-control-allow-methods"] == "GET, POST"
        r = await http.get("/screen/state")
        assert r.headers["access-control-allow-origin"] == "*"


async def test_q_redirects_and_counts(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        ad = (await http.get("/screen/state", headers=auth)).json()["ads"][0]
        r = await http.get(qr_url(ad).removeprefix(ORIGIN))
        assert (r.status_code, r.headers["location"]) == (302, "https://advertiser.example/")
        assert "access-control-allow-origin" not in r.headers
        assert (await http.get("/q/nope")).status_code == 404
    async with pool.connection() as conn:
        assert [c.scans for c in await scan_counts(conn, slot)] == [1]


def test_next_midnight_in_tokyo() -> None:
    assert next_midnight("Asia/Tokyo", NOW) == datetime(
        2026, 11, 22, tzinfo=ZoneInfo("Asia/Tokyo")
    )


async def next_event(lines: AsyncIterator[str]) -> str:
    async for line in lines:
        if line.startswith("event: "):
            return line.removeprefix("event: ")
    raise AssertionError("the stream ended")


async def opened(lines: AsyncIterator[str], first_of_slot: bool) -> None:
    """A stream opens with a changed; the pod's first of its slot gets one more, from the SlotNew
    that answers the holder's first watch of the slot. Open them one by one, so which is first is
    known."""
    for _ in range(1 + first_of_slot):
        assert await asyncio.wait_for(next_event(lines), 2) == "changed"


async def test_events_push_changed_per_slot(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    one, sha = await slot_with_ad(pool, tmp_path)
    two, _ = await slot_with_ad(pool, tmp_path)
    async with serve(app := app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            auths = [await paired(http, pool, s, app) for s in (one, one, two)]
            async with AsyncExitStack() as stack:
                streams: list[AsyncIterator[str]] = []
                for auth, first in zip(auths, (True, False, True)):
                    s = await stack.enter_async_context(
                        http.stream("GET", "/screen/events", headers=auth)
                    )
                    assert s.headers["content-type"].startswith("text/event-stream")
                    streams.append(s.aiter_lines())
                    await opened(streams[-1], first)
                async with pool.connection() as conn:
                    await book(conn, one, sha, DAY, DAY)
                for lines in streams[:2]:
                    assert await asyncio.wait_for(next_event(lines), 2) == "changed"
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(next_event(streams[2]), 0.5)


async def test_a_new_event_stream_ends_the_older(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, sha = await slot_with_ad(pool, tmp_path)
    async with serve(app := app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            auth, other = [await paired(http, pool, slot, app) for _ in range(2)]
            async with AsyncExitStack() as stack:
                streams: list[AsyncIterator[str]] = []
                for a, first in ((auth, True), (other, False), (auth, False)):
                    s = await stack.enter_async_context(
                        http.stream("GET", "/screen/events", headers=a)
                    )
                    streams.append(s.aiter_lines())
                    await opened(streams[-1], first)

                async def drain(lines: AsyncIterator[str]) -> None:
                    async for _ in lines:
                        pass

                await asyncio.wait_for(drain(streams[0]), 2)  # the same screen's older one ends
                async with pool.connection() as conn:
                    await book(conn, slot, sha, DAY, DAY)
                for lines in streams[1:]:  # another screen's, and the new one, stay
                    assert await asyncio.wait_for(next_event(lines), 2) == "changed"


def test_scans_leave_no_ip_in_the_access_log(db_url: str, schema: str, tmp_path: Path) -> None:
    app_for(db_url, schema, tmp_path)
    log = logging.getLogger("uvicorn.access")

    def line(path: str) -> logging.LogRecord:
        args = ("10.0.0.7:51773", "GET", path, "1.1", 302)
        return log.makeRecord(log.name, logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None)

    assert not log.filter(line("/q/Sz_YLC3M"))
    assert log.filter(line("/screen/state"))


async def test_a_removed_screens_stream_ends_at_the_next_heartbeat(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("promoreel.routes_screen.HEARTBEAT_S", 0.1)
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with serve(app := app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            auth = await paired(http, pool, slot, app)
            async with http.stream("GET", "/screen/events", headers=auth) as s:
                lines = s.aiter_lines()
                assert await asyncio.wait_for(next_event(lines), 2) == "changed"
                async with pool.connection() as conn:
                    await conn.execute("delete from screens where slot_id = %s", (slot,))

                async def drain() -> None:
                    async for _ in lines:
                        pass

                await asyncio.wait_for(drain(), 2)  # the stream ends, not pings forever


async def _own_slot(
    pool: AsyncConnectionPool,
    capacity: int,
    items: int,
    secs: int = 10,
    email: str = "own@example.com",
    screen: bool = True,
) -> tuple[UUID, Org]:
    """A slot of `capacity`, no bookings, in an org with `items` own items, each `secs` long."""
    org = await _org(pool, email)
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        if screen:
            await as_screen(conn, slot)
        await conn.execute(
            "update dayparts set positions = %s where slot_id = %s", (capacity, slot)
        )
        for i in range(items):
            await add(conn, org.id, slot, await _ad(conn, org, secs, f"Own {i}"))
    return slot, org


async def _state(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp: Path, slot: UUID
) -> dict[str, Any]:
    async with asgi(app_for(db_url, schema, tmp)) as http:
        r = await http.get("/screen/state", headers=await paired(http, pool, slot))
    return r.json()


async def test_state_fills_unsold_positions_with_own_content(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 3, 2)
    async with pool.connection() as conn:
        c = creative()
        overlay, tag = make_export(tmp_path / "export", c)
        cr = await ingest(conn, Media(tmp_path / "media", ORIGIN), overlay, tag)
        await book(conn, slot, cr.sha256, DAY, DAY)
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert ["booking" in a for a in ads] == [True, False, False, False]  # 3 to sell, the owner's 1


async def test_a_sold_out_loop_still_plays_the_owner(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 2, 1)
    async with pool.connection() as conn:
        await conn.execute("update dayparts set own_every = 1 where slot_id = %s", (slot,))
        overlay, tag = make_export(tmp_path / "export", creative())
        cr = await ingest(conn, Media(tmp_path / "media", ORIGIN), overlay, tag)
        for _ in range(2):
            await book(conn, slot, cr.sha256, DAY, DAY)
    q = f"/slot/{slot}?preview=1"
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        body = (await http.get(q)).json()
        assert (body["booked"], body["positions"], body["row"]) == (2, 2, [0, 1, 2, 3])
        async with pool.connection() as conn:
            await conn.execute("delete from playlist where slot_id = %s", (slot,))
        bare = (await http.get(q)).json()
    for got in (ads, body["ads"]):
        assert ["booking" in a for a in got] == [True, False, True, False]
    assert "Own 0" not in json.dumps(body)  # strangers read a preview: no names of the owner's
    assert len(bare["ads"]) == 2 and bare["row"] == [0, None, 1, None]  # only the ads play


async def test_a_page_slot_with_nothing_booked_plays_own_content(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 3, 1, screen=False)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        ads = (await http.get(f"/slot/{slot}")).json()["ads"]
    assert len(ads) == 1 and "booking" not in ads[0]
    async with pool.connection() as conn:
        overlay, tag = make_export(tmp_path / "export", creative())
        cr = await ingest(conn, Media(tmp_path / "media", ORIGIN), overlay, tag)
        await book(conn, slot, cr.sha256, DAY, DAY)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        ads = (await http.get(f"/slot/{slot}")).json()["ads"]
    assert ["booking" in a for a in ads] == [True]  # a booking gets every page view, as before


SAT = 5  # NOW is a Saturday, 12:00 in Tokyo


async def _book_creative(
    conn: AsyncConnection, tmp: Path, slot: UUID, name: str, daypart: UUID, day: date = DAY
) -> None:
    overlay, tag = make_export(tmp / f"export-{name}", creative())
    cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
    await book(conn, slot, cr.sha256, day, day, daypart_id=daypart)


async def test_state_plays_the_kind_in_force(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 3, 1)
    async with pool.connection() as conn:
        kinds = await paint(conn, slot, {(SAT, 12): "Rush", (SAT, 13): "Day"})
        await _book_creative(conn, tmp_path, slot, "rush", kinds["Rush"])
        await _book_creative(conn, tmp_path, slot, "day", kinds["Day"])
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert ["booking" in a for a in ads] == [True, False, False]


async def test_state_without_a_kind_plays_own_content_only(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 3, 1)
    async with pool.connection() as conn:
        kinds = await paint(conn, slot, {(SAT, 13): "Day"})
        await _book_creative(conn, tmp_path, slot, "day", kinds["Day"])
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert len(ads) == 1 and "booking" not in ads[0]


async def test_state_until_is_the_next_change_of_kind(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 1, 1)
    async with pool.connection() as conn:
        await paint(conn, slot, {(SAT, 12): "Rush", (SAT, 13): "Rush"})
    body = await _state(pool, db_url, schema, tmp_path, slot)
    assert body["until"] == datetime(2026, 11, 21, 14, tzinfo=ZoneInfo("Asia/Tokyo")).isoformat()
    async with pool.connection() as conn:
        await paint(conn, slot, {(SAT, h): "Rush" for h in range(12, 24)} | {(6, 0): "Rush"})
    body = await _state(pool, db_url, schema, tmp_path, slot)
    assert body["until"] == next_midnight("Asia/Tokyo", NOW).isoformat()


async def test_kind_in_force_uses_the_slot_timezone(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 1, 1)
    async with pool.connection() as conn:
        await conn.execute("update slots set timezone = 'Etc/GMT+12' where id = %s", (slot,))
        kinds = await paint(conn, slot, {(4, 15): "Rush"})  # 03:00 UTC is Friday 15:00 at -12
        await _book_creative(conn, tmp_path, slot, "rush", kinds["Rush"], date(2026, 11, 20))
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert ["booking" in a for a in ads] == [True, False, False]


async def test_playback_reads_the_local_dates_hours(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 3, 1)
    async with pool.connection() as conn:
        kinds = await paint(conn, slot, {(SAT, h): "Rush" for h in range(24)})
        await _book_creative(conn, tmp_path, slot, "rush", kinds["Rush"])
        await paint(conn, slot, {(2, 9): "Rush"})  # Saturday no longer has hours
    late = datetime(2026, 11, 21, 14, 30, tzinfo=UTC)  # 23:30 in Tokyo
    app = create_app(db_url, Media(tmp_path / "media", ORIGIN), schema=schema, now=lambda: late)
    async with asgi(app) as http:
        r = await http.get("/screen/state", headers=await paired(http, pool, slot))
    assert ["booking" in a for a in r.json()["ads"]] == [True, False, False]


async def _booking(pool: AsyncConnectionPool, slot: UUID) -> UUID:
    async with pool.connection() as conn:
        cur = await conn.execute("select id from bookings where slot_id = %s", (slot,))
        [(b,)] = await cur.fetchall()
    return b


def _progress(booking: UUID, play: UUID) -> dict[str, Any]:
    return {"play": str(play), "booking": str(booking), "event": "progress", "age": 0,
            "position": 5.0}  # fmt: skip


async def test_upload_is_confirmed_after_commit(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    play = uuid4()
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        events = [_progress(await _booking(pool, slot), play)]
        r = await http.post("/screen/plays", headers=auth, json={"events": events})
        assert r.status_code == 200 and r.json() == {"accepted": 1, "rejected": {}}
        # the row is already readable when the response arrives, the app still running
        async with pool.connection() as conn:
            cur = await conn.execute("select seconds from plays where id = %s", (play,))
            assert await cur.fetchall() == [(5,)]
        r = await http.post("/screen/plays", headers=auth, json={"events": events * 501})
        assert r.status_code == 422  # at most 500 events a batch


async def test_a_play_stores_an_ipv4_mapped_address_as_ipv4(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    play = uuid4()
    app = app_for(db_url, schema, tmp_path)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("::ffff:198.51.100.7", 1))
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http:
            auth = await paired(http, pool, slot)
            events = [_progress(await _booking(pool, slot), play)]
            r = await http.post("/screen/plays", headers=auth, json={"events": events})
            assert r.status_code == 200, r.text
    async with pool.connection() as conn:
        cur = await conn.execute("select host(ip) from plays where id = %s", (play,))
        assert await cur.fetchall() == [("198.51.100.7",)]


async def test_a_failed_write_returns_503_and_the_writer_survives(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    async def fails_once(*args: Any) -> Any:
        calls.append(1)
        if len(calls) <= 2:  # the group write, then its retry alone
            raise RuntimeError("the database is away")
        return await record_upload(*args)

    monkeypatch.setattr(writer, "record_upload", fails_once)
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        events = [_progress(await _booking(pool, slot), uuid4())]
        r = await http.post("/screen/plays", headers=auth, json={"events": events})
        assert r.status_code == 503
        r = await http.post("/screen/plays", headers=auth, json={"events": events})
        assert r.status_code == 200 and r.json() == {"accepted": 1, "rejected": {}}


async def test_no_database_connection_is_503(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_connection(*_: Any) -> Any:
        raise PoolTimeout("couldn't get a connection")

    monkeypatch.setattr(writer, "record_upload", no_connection)
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        events = [_progress(await _booking(pool, slot), uuid4())]
        r = await http.post("/screen/plays", headers=auth, json={"events": events})
    assert r.status_code == 503


async def test_a_slow_write_is_503(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def too_slow(*_: Any, **__: Any) -> Any:
        raise AskTimeoutError("no reply in time")

    monkeypatch.setattr(routes_screen, "ask_with_status", too_slow)
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        events = [_progress(await _booking(pool, slot), uuid4())]
        r = await http.post("/screen/plays", headers=auth, json={"events": events})
    assert r.status_code == 503


async def test_plays_need_a_token(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        for headers in ({}, {"Authorization": "Bearer nope"}):
            r = await http.post("/screen/plays", headers=headers, json={"events": []})
            assert (r.status_code, r.json()) == (401, {"error": "not paired"})
    async with pool.connection() as conn:
        assert await (await conn.execute("select * from plays")).fetchall() == []


async def test_a_pairing_ask_timeout_is_503(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def too_slow(*_: Any, **__: Any) -> Any:
        raise AskTimeoutError("no reply in time")

    monkeypatch.setattr(pairing, "ask", too_slow)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        r = await http.post("/screen/pair")
    assert r.status_code == 503
    assert "error" in r.json()


async def _reel(conn: AsyncConnection, org: Org, slot: UUID, name: str, secs: int) -> UUID:
    """A named reel on the slot holding one `secs`-long ad."""
    r = await create_reel(conn, org.id, slot, name, "#ff8800")
    await add(conn, org.id, slot, await _ad(conn, org, secs, f"{name} ad"), r.id)
    return r.id


async def test_state_plays_the_reel_painted_now(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 1, 1, secs=10)  # the default reel: one 10-s ad
    async with pool.connection() as conn:
        await paint(conn, slot, {})  # every hour own content
        lunch = await _reel(conn, org, slot, "Lunch", 5)
        await save_reel_week(conn, org.id, slot, {(SAT, 12): lunch})
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert [a["creative"]["duration"] for a in ads] == [5]
    async with pool.connection() as conn:
        await save_reel_week(conn, org.id, slot, {})
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert [a["creative"]["duration"] for a in ads] == [10]


async def test_state_until_is_the_next_reel_change(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 1, 1)
    async with pool.connection() as conn:
        await paint(conn, slot, {})
        lunch, late = (
            await _reel(conn, org, slot, "Lunch", 5),
            await _reel(conn, org, slot, "Late", 6),
        )
        await save_reel_week(conn, org.id, slot, {(SAT, 12): lunch, (SAT, 13): late})
    body = await _state(pool, db_url, schema, tmp_path, slot)
    assert body["until"] == datetime(2026, 11, 21, 13, tzinfo=ZoneInfo("Asia/Tokyo")).isoformat()


async def test_state_until_is_the_kind_to_reel_change(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 3, 1, secs=10)
    async with pool.connection() as conn:
        await paint(conn, slot, {(SAT, 12): "Rush"})
        lunch = await _reel(conn, org, slot, "Lunch", 5)
        await save_reel_week(conn, org.id, slot, {(SAT, 13): lunch})
    body = await _state(pool, db_url, schema, tmp_path, slot)
    assert body["until"] == datetime(2026, 11, 21, 13, tzinfo=ZoneInfo("Asia/Tokyo")).isoformat()
    assert [a["creative"]["duration"] for a in body["ads"]] == [10]  # unsold: the default reel


async def test_a_sold_date_plays_the_painted_reel_in_its_unsold_positions(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 3, 1, secs=10)
    async with pool.connection() as conn:
        kinds = await paint(conn, slot, {(SAT, 13): "Rush"})
        await _book_creative(conn, tmp_path, slot, "rush", kinds["Rush"])  # today frozen
        await paint(conn, slot, {})  # the template drops 13:00; the sold date keeps it
        lunch = await _reel(conn, org, slot, "Lunch", 5)
        await save_reel_week(conn, org.id, slot, {(SAT, 12): lunch, (SAT, 13): lunch})
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]  # 12:00, own
    assert [a["creative"]["duration"] for a in ads] == [5]
    one = datetime(2026, 11, 21, 4, 30, tzinfo=UTC)  # 13:30 in Tokyo, sold that day
    app = create_app(db_url, Media(tmp_path / "media", ORIGIN), schema=schema, now=lambda: one)
    async with asgi(app) as http:
        r = await http.get("/screen/state", headers=await paired(http, pool, slot))
    ads = r.json()["ads"]
    assert "booking" in ads[0] and [a["creative"]["duration"] for a in ads[1:]] == [5, 5]


async def test_a_page_slot_plays_the_reel_in_force(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 3, 1, secs=10, screen=False)
    async with pool.connection() as conn:
        await paint(conn, slot, {})
        lunch = await _reel(conn, org, slot, "Lunch", 7)
        await save_reel_week(conn, org.id, slot, {(SAT, 12): lunch})
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        ads = (await http.get(f"/slot/{slot}")).json()["ads"]
    assert [a["creative"]["duration"] for a in ads] == [7]


async def test_a_preview_at_an_hour_plays_that_hours_loop(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """The timetable's ▶: the loop the next time that hour comes round."""
    slot, org = await _own_slot(pool, 1, 1, secs=10)
    async with pool.connection() as conn:
        await paint(conn, slot, {})
        lunch = await _reel(conn, org, slot, "Lunch", 5)
        await save_reel_week(conn, org.id, slot, {(0, 9): lunch, (SAT, 11): lunch})
    tokyo = ZoneInfo("Asia/Tokyo")
    async with asgi(app_for(db_url, schema, tmp_path)) as http:

        async def at(cell: str, reel: str | None = None) -> tuple[str, list[float]]:
            q = f"/slot/{slot}?preview=1&at={cell}" + ("" if reel is None else f"&reel={reel}")
            body = (await http.get(q)).json()
            return body["at"], [a["creative"]["duration"] for a in body["ads"]]

        assert await at("0-9") == (datetime(2026, 11, 23, 9, tzinfo=tokyo).isoformat(), [5])
        # Saturday 11:00 has gone by today: next Saturday's
        assert await at("5-11") == (datetime(2026, 11, 28, 11, tzinfo=tokyo).isoformat(), [5])
        assert await at("5-12") == (datetime(2026, 11, 21, 12, tzinfo=tokyo).isoformat(), [10])
        assert (await http.get(f"/slot/{slot}?preview=1&at=7-0")).status_code == 400
        # the page's paint, saved or not: the reel it names plays there
        assert (await at("5-12", str(lunch)))[1] == [5]
        assert (await at("0-9", ""))[1] == [10]  # painted back to the usual playlist
        assert (await http.get(f"/slot/{slot}?preview=1&at=0-9&reel=x")).status_code == 400


async def test_a_kinds_unsold_positions_play_the_reel_painted_there(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 1, 1, secs=10)  # every hour the slot's one kind, unsold
    async with pool.connection() as conn:
        lunch = await _reel(conn, org, slot, "Lunch", 5)
        await save_reel_week(conn, org.id, slot, {(SAT, 12): lunch})
    ads = (await _state(pool, db_url, schema, tmp_path, slot))["ads"]
    assert [a["creative"]["duration"] for a in ads] == [5]
    async with asgi(app_for(db_url, schema, tmp_path)) as http:  # the preview says it in words
        body = (await http.get(f"/slot/{slot}?preview=1&at={SAT}-12")).json()
    assert (body["booked"], body["positions"]) == (0, 1)


async def test_state_until_is_a_reel_change_inside_a_kind(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, org = await _own_slot(pool, 3, 1, secs=10)
    async with pool.connection() as conn:
        await paint(conn, slot, {(SAT, 12): "Rush", (SAT, 13): "Rush"})
        lunch = await _reel(conn, org, slot, "Lunch", 5)
        await save_reel_week(conn, org.id, slot, {(SAT, 13): lunch})
    body = await _state(pool, db_url, schema, tmp_path, slot)
    assert body["until"] == datetime(2026, 11, 21, 13, tzinfo=ZoneInfo("Asia/Tokyo")).isoformat()
    assert [a["creative"]["duration"] for a in body["ads"]] == [10]


async def test_the_screen_page_says_which_screen_it_paired_as(
    db_url: str, schema: str, tmp_path: Path
) -> None:
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        page = (await http.get("/screen", headers={"Accept-Language": "ja"})).text
    # screen.ts fills these from the pairing's answer and shows the line for a minute
    assert '<p id="paired" hidden data-text="{org}・{slot} に接続しました。"' in page
    # its slot not yet approved, or not approved: said in the same line, for as long as it is so
    assert 'data-waiting="{slot} · 運営者の承認待ちです"' in page
    assert 'data-rejected="{slot} · 承認されませんでした">' in page
    assert "<span></span> <button>接続を解除</button></p>" in page
    # a paired screen with nothing to play: its name, and no code
    assert 'id="idle" hidden data-text="{name}（再生するものはありません）"' in page


async def test_the_screen_worker_is_served_fresh(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sw = tmp_path / "screen-sw.js"
    sw.write_text("x")
    monkeypatch.setattr(routes_screen, "SW_FILE", sw)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        r = await http.get("/screen-sw.js")
        assert r.status_code == 200 and r.text == "x"
        assert r.headers["content-type"].startswith("text/javascript")
        assert r.headers["cache-control"] == "no-cache"
        monkeypatch.setattr(routes_screen, "SW_FILE", tmp_path / "missing.js")
        assert (await http.get("/screen-sw.js")).status_code == 404


async def test_a_screen_reports_its_offline_periods(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    good = {"id": str(uuid4()), "kind": "saved", "start_age": 600, "end_age": 60}
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        assert (await http.post("/screen/offline", json={"periods": [good]})).status_code == 401
        auth = await paired(http, pool, slot)
        for bad in (
            {**good, "kind": "lunch"},
            {**good, "start_age": 604801},
        ):
            r = await http.post("/screen/offline", json={"periods": [bad]}, headers=auth)
            assert r.status_code == 422, bad
        backwards = {**good, "id": str(uuid4()), "end_age": 700}  # ends before it starts: dropped
        r = await http.post("/screen/offline", json={"periods": [backwards, good]}, headers=auth)
        assert (r.status_code, r.json()) == (200, {"accepted": 1})
        r = await http.post("/screen/offline", json={"periods": [good]}, headers=auth)
        assert (r.status_code, r.json()) == (200, {"accepted": 0})


async def test_a_news_widget_carries_the_slots_feed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_news import rss  # noqa: PLC0415

    slot, org = await _own_slot(pool, 1, 0)
    async with pool.connection() as conn:
        await add_widget(conn, org.id, slot, "news")
        await conn.execute(
            "update slots set news_url = 'https://93.184.216.34/feed' where id = %s", (slot,)
        )

    async def news_fetch(url: str) -> bytes:
        assert url == "https://93.184.216.34/feed"
        return rss(NOW)

    app = create_app(
        db_url, Media(tmp_path / "media", ORIGIN), schema=schema, now=lambda: NOW,
        news_fetch=news_fetch,
    )  # fmt: skip
    async with asgi(app) as http:
        auth = await paired(http, pool, slot)  # a screen with no venue: news needs no place
        await http.get("/screen/state", headers=auth)  # asks the feed
        body = (await http.get("/screen/state", headers=auth)).json()  # once fetched
        preview = (await http.get(f"/slot/{slot}?preview=1")).json()
    w = body["ads"][0]
    assert (w["widget"], w["seconds"], w["source"], w["zone"]) == ("news", 30, "T", "Asia/Tokyo")
    assert [i["title"] for i in w["items"][:2]] == ["見出し1", "見出し2"]
    assert "text" not in w["items"][0]  # headlines only
    assert body["seconds"] == 20 * 60 + 30  # once the feed is fetched again
    assert preview["ads"][0]["items"][0]["title"] == "見出し1"  # the 番組表 preview shows it too


async def test_a_widget_row_is_an_entry_and_cuts_until_to_the_weather_refresh(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_weather import SAMPLE  # noqa: PLC0415

    slot, org = await _own_slot(pool, 1, 0)
    async with pool.connection() as conn:
        await add_widget(conn, org.id, slot, "weather")
        cur = await conn.execute(
            "insert into venues (org_id, name, prefecture) values (%s, 'Tokyo', 13) returning id",
            (org.id,),
        )
        venue = (await cur.fetchone() or [None])[0]

    async def fetch(office: str) -> bytes:  # JMA's sample, moved to NOW's day (11-21)
        return SAMPLE.replace(b"2026-12-17", b"2026-11-21").replace(b"2026-12-18", b"2026-11-22")

    app = create_app(
        db_url, Media(tmp_path / "media", ORIGIN), schema=schema, now=lambda: NOW,
        weather_fetch=fetch,
    )  # fmt: skip
    async with asgi(app) as http:
        auth = await paired(http, pool, slot)
        async with pool.connection() as conn:  # the screen is at a venue in Tokyo
            await conn.execute(
                "update screens set venue_id = %s where slot_id = %s", (venue, slot)
            )
        await http.get("/screen/state", headers=auth)  # asks JMA
        body = (await http.get("/screen/state", headers=auth)).json()  # once fetched
    assert [a.get("widget") for a in body["ads"]] == ["weather"]
    assert body["seconds"] == 5 * 3600 + 10 * 60 + 30


async def test_an_empty_screen_plays_the_sample(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        if not house:
            await accounts.make_operator(conn, "op@example.com")
            house = await accounts.house(conn)
        assert house
        slot = (await create_slot(conn, "Checkout", placement="screen")).id
        await conn.execute("update slots set org_id = %s where id = %s", (house.id, slot))
        a, b = await _ad(conn, house, 5, "A"), await _ad(conn, house, 5, "B")
        bare = await _ad(conn, house, None, "Bare")  # no current version
        await set_sample(conn, [b, a, bare])
        mine = await _ad(conn, house, 7, "Mine")
        want = await sample_now(conn, Media(tmp_path / "media", ORIGIN))
    assert len(want) == 2  # the bare one is skipped
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        r = await http.get("/screen/state", headers=auth)
        assert r.status_code == 200 and r.json()["ads"] == want
        seen = (await http.get(f"/slot/{slot}?preview=1")).json()  # the preview shows it too
        assert seen["ads"] == want and seen["booked"] == 0 and set(seen["row"]) <= {None}
        async with pool.connection() as conn:
            await add(conn, house.id, slot, mine)
        r = await http.get("/screen/state", headers=auth)
        assert len(r.json()["ads"]) == 1 and r.json()["ads"] != want
        async with pool.connection() as conn:
            await conn.execute("delete from playlist")
            await set_sample(conn, [bare])
        assert (await http.get("/screen/state", headers=auth)).json()["ads"] == []
        async with pool.connection() as conn:
            await set_sample(conn, [a])
            assert len(await sample_now(conn, Media(tmp_path / "media", ORIGIN))) == 1
            await conn.execute("update ads set hidden_at = now() where id = %s", (a,))
            assert await sample_now(conn, Media(tmp_path / "media", ORIGIN)) == []


async def test_a_booking_stops_the_sample(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with pool.connection() as conn:
        house = await accounts.house(conn)
        if not house:
            await accounts.make_operator(conn, "op@example.com")
            house = await accounts.house(conn)
        assert house
        sample = await _ad(conn, house, 5, "S")
        await set_sample(conn, [sample])
        want = await sample_now(conn, Media(tmp_path / "media", ORIGIN))
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        ads = (await http.get("/screen/state", headers=auth)).json()["ads"]
    assert len(ads) == 1 and ads != want  # the booked ad, not the sample


async def test_saving_the_sample_tells_the_screens(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
        slot = (await create_slot(conn, "Checkout", placement="screen")).id
    async with serve(app := app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            auth = await paired(http, pool, slot, app)
            async with http.stream("GET", "/screen/events", headers=auth) as s:
                lines = s.aiter_lines()
                await opened(lines, True)
                async with pool.connection() as conn:
                    await set_sample(conn, [])
                assert await asyncio.wait_for(next_event(lines), 2) == "changed"


async def test_screen_pair_is_limited_per_address(
    db_url: str, schema: str, tmp_path: Path
) -> None:
    app = app_for(db_url, schema, tmp_path)
    async with asgi(app) as http:
        for _ in range(20):
            assert (await http.post("/screen/pair")).status_code == 200
        r = await http.post("/screen/pair")
        assert (r.status_code, r.json()) == (429, {"error": "too many codes, ask later"})
        other = httpx.ASGITransport(app=app, client=("198.51.100.9", 1))
        async with httpx.AsyncClient(transport=other, base_url=ORIGIN) as elsewhere:
            assert (await elsewhere.post("/screen/pair")).status_code == 200


async def test_unpair_removes_the_screen(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot.id)
        assert (await http.post("/screen/unpair")).status_code == 401  # whose? no token
        r = await http.post("/screen/unpair", headers=auth)
        assert (r.status_code, r.content) == (204, b"")
        async with pool.connection() as conn:
            assert await paired_count(conn, slot.id) == 0  # gone from the Screens tab
        assert (await http.get("/screen/state", headers=auth)).status_code == 401
        assert (await http.post("/screen/unpair", headers=auth)).status_code == 401


async def test_a_waiting_slots_screen_plays_nothing_and_says_why(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await _own_slot(pool, 3, 1)  # an own reel item
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
        house = await accounts.house(conn)
        assert house
        await set_sample(conn, [await _ad(conn, house, 5, "S")])  # and a sample
        await conn.execute(
            "update slots set name = 'Front', status = 'pending' where id = %s", (slot,)
        )
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        body = (await http.get("/screen/state", headers=auth)).json()
        assert body["ads"] == [] and body["waiting"] == "pending" and body["slot_name"] == "Front"
        assert body["slot"] == str(slot) and body["seconds"] > 0
        assert body["until"] == next_midnight("Asia/Tokyo", NOW).isoformat()
        async with pool.connection() as conn:
            await approve_slot(conn, slot)
        body = (await http.get("/screen/state", headers=auth)).json()
        assert "waiting" not in body and body["ads"]  # plays once approved, same pairing
        async with pool.connection() as conn:
            await conn.execute("update slots set status = 'rejected' where id = %s", (slot,))
        body = (await http.get("/screen/state", headers=auth)).json()
        assert body["ads"] == [] and body["waiting"] == "rejected"


async def test_state_carries_messages(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        assert (await http.get("/screen/state", headers=auth)).json()["messages"] == []
        async with pool.connection() as conn:
            by = (await accounts.make_operator(conn, "op@example.com")).id
            m = await messages.send(conn, None, None, "danger", "Quake", True, 60, by, NOW)
        body = (await http.get("/screen/state", headers=auth)).json()
    assert body["messages"] == [
        {
            "id": str(m), "from": "operator", "kind": "danger", "text": "Quake", "full": True,
            "seconds": 3600, "by": "", "at": f"{NOW.astimezone(ZoneInfo('Asia/Tokyo')):%H:%M}",
        }  # fmt: skip
    ]
    assert len(body["ads"]) == 1  # the list is there for when it ends


async def test_a_waiting_slot_gets_messages(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        async with pool.connection() as conn:
            await conn.execute("update slots set status = 'pending' where id = %s", (slot,))
            by = (await accounts.make_operator(conn, "op@example.com")).id
            await messages.send(conn, None, None, "danger", "Quake", True, 60, by, NOW)
        body = (await http.get("/screen/state", headers=auth)).json()
    assert (body["waiting"], body["ads"]) == ("pending", [])
    assert [m["text"] for m in body["messages"]] == ["Quake"]


async def test_a_refused_screen_gets_no_message(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, _ = await slot_with_ad(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        async with pool.connection() as conn:
            await conn.execute(
                "insert into screen_networks (screen_id, network, added_at)"
                " select id, '203.0.113.0/24', now() from screens where slot_id = %s",
                (slot,),
            )
            by = (await accounts.make_operator(conn, "op@example.com")).id
            await messages.send(conn, None, None, "danger", "Quake", True, 60, by, NOW)
        r = await http.get("/screen/state", headers=auth)
        async with pool.connection() as conn:
            (m,) = await messages.active(conn, None, NOW)
    assert r.status_code == 403 and "Quake" not in r.text
    assert (m.screens, m.received) == (1, 0)
