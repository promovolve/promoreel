import json
import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel.bookings import Offer, book
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.integrations import create_integration
from promoreel.slots import create_slot
from exports import creative, make_export
from helpers import serve
from test_screen_routes import DAY, ORIGIN, QR, app_for, asgi, next_event, opened, paired, qr_url

SCAN_PAGE = "https://shop.example/scan"


async def owner_slot(pool: AsyncConnectionPool, tmp: Path) -> tuple[UUID, str, str, UUID]:
    """An owner's slot with a QR ad and an offer booked today: (slot, key, another owner's
    key, booking)."""
    async with pool.connection() as conn:
        r, key = await create_integration(conn, "Maruetsu", SCAN_PAGE)
        _, other = await create_integration(conn, "Other mart", "https://other.example/scan")
        slot = await create_slot(conn, "Checkout", integration_id=r.id, placement="screen")
        c = creative()
        c["layers"].append(QR)
        overlay, tag = make_export(tmp / "export", c)
        cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
        booking = await book(conn, slot.id, cr.sha256, DAY, DAY, Offer("10% off Pocky", "POCKY10"))
    return slot.id, key, other, booking


async def scanned(http: httpx.AsyncClient, auth: dict[str, str]) -> str:
    """Scans the screen's QR code; returns the scan id the scan page is given."""
    ad = (await http.get("/screen/state", headers=auth)).json()["ads"][0]
    r = await http.get(urlsplit(qr_url(ad)).path)
    assert r.status_code == 302
    assert r.headers["location"].startswith(f"{SCAN_PAGE}?scan=")
    return parse_qs(urlsplit(r.headers["location"]).query)["scan"][0]


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def test_member_scan_reaches_its_screen(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, booking = await owner_slot(pool, tmp_path)
    async with serve(app := app_for(db_url, schema, tmp_path)) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            one, two = await paired(http, pool, slot, app), await paired(http, pool, slot, app)
            async with AsyncExitStack() as stack:
                lines: list[AsyncIterator[str]] = []
                for auth, first in ((one, True), (two, False)):
                    s = await stack.enter_async_context(
                        http.stream("GET", "/screen/events", headers=auth)
                    )
                    lines.append(s.aiter_lines())
                    await opened(lines[-1], first)
                sid = await scanned(http, one)
                r = await http.post(
                    f"/owner/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
                )
                assert r.status_code == 200, r.text
                body = r.json()
                assert body.pop("coupon")["code"].startswith("POCKY10-")
                assert body == {
                    "booking": str(booking),
                    "offer": {"title": "10% off Pocky", "code": "POCKY10"},
                    "destination": "https://advertiser.example/",
                }
                assert await asyncio.wait_for(next_event(lines[0]), 2) == "scanned"
                data = json.loads((await anext(lines[0])).removeprefix("data: "))
                assert data["booking"] == str(booking) and 0 <= data["age"] < 5
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(next_event(lines[1]), 0.5)


async def test_callback_answers(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, other, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        auth = await paired(http, pool, slot)
        sid = await scanned(http, auth)

        def post(scan: str, body: object, headers: dict[str, str]):
            return http.post(f"/owner/scans/{scan}/member", headers=headers, json=body)

        m1 = {"member": "m-1"}
        assert (await post(sid, m1, {})).status_code == 401
        assert (await post(sid, m1, bearer("nope"))).status_code == 401
        theirs, unknown = await post(sid, m1, bearer(other)), await post("nope", m1, bearer(key))
        assert theirs.status_code == unknown.status_code == 404
        assert theirs.content == unknown.content
        assert (await post("a%00b", m1, bearer(key))).status_code == 404
        bads: list[object] = [{"member": ""}, {"member": "x" * 129}, {"member": 7}, [], {}]
        bads.append({"member": "a\u0000b"})
        for bad in bads:
            assert (await post(sid, bad, bearer(key))).status_code == 400
        first = await post(sid, m1, bearer(key))
        again = await post(sid, m1, bearer(key))
        assert first.status_code == again.status_code == 200
        assert first.json() == again.json()
        coupon = first.json()["coupon"]
        assert coupon["code"].startswith("POCKY10-")
        assert datetime.fromisoformat(coupon["until"]).tzinfo
        assert "access-control-allow-origin" not in first.headers
        assert (await post(sid, {"member": "m-2"}, bearer(key))).status_code == 409
        old = await scanned(http, auth)
        async with pool.connection() as conn:
            await conn.execute(
                "update scans set at = now() - interval '16 minutes' where public_id = %s", (old,)
            )
        assert (await post(old, m1, bearer(key))).status_code == 410


async def test_lookup_route(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, other, booking = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        r = await http.get(f"/owner/scans/{sid}", headers=bearer(key))
        assert r.status_code == 200
        assert r.json() == {"booking": str(booking), "destination": "https://advertiser.example/"}
        assert (await http.get(f"/owner/scans/{sid}", headers=bearer(other))).status_code == 404
        assert (await http.get(f"/owner/scans/{sid}")).status_code == 401
        assert (await http.get("/owner/scans/a%00b", headers=bearer(key))).status_code == 404


async def test_the_owner_api_is_under_owner_with_no_old_path(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, booking = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        r = await http.get(f"/owner/scans/{sid}", headers=bearer(key))
        assert r.json() == {"booking": str(booking), "destination": "https://advertiser.example/"}
        old = "/retail" + "er"  # the path before 0049, not to be renamed by a sweep
        assert (await http.get(f"{old}/scans/{sid}", headers=bearer(key))).status_code == 404
        claim = {"member": "m-1"}
        r = await http.post(f"{old}/scans/{sid}/member", headers=bearer(key), json=claim)
        assert r.status_code == 404


async def test_coupon_route(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        r = await http.post(
            f"/owner/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
        )
        code = r.json()["coupon"]["code"]
        at = datetime.now(UTC).isoformat()
        one = {"uses": [{"code": code, "at": at, "amount": 480}]}

        def post(body: object, headers: dict[str, str]):
            return http.post("/owner/coupons/used", headers=headers, json=body)

        assert (await post(one, {})).status_code == 401
        assert (await post(one, bearer("nope"))).status_code == 401
        many = {"uses": [{"code": code, "at": at}] * 1001}
        bads: list[object] = [[], {}, {"uses": []}, {"uses": "x"}, many]
        for bad in bads:
            assert (await post(bad, bearer(key))).status_code == 400
        raw = await http.post("/owner/coupons/used", headers=bearer(key), content=b"{")
        assert raw.status_code == 400
        r = await post(one, bearer(key))
        assert r.status_code == 200
        assert r.json() == {"results": [{"code": code, "result": "counted"}]}


async def test_a_string_postgres_cannot_hold_is_a_400(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        at = datetime.now(UTC).isoformat()
        lone = b'{"uses": [{"code": "\\ud800", "at": "%s"}]}' % at.encode()
        r = await http.post("/owner/coupons/used", headers=bearer(key), content=lone)
        assert r.status_code == 400
        r = await http.post(
            "/owner/coupons/used",
            headers=bearer(key),
            content=b'{"uses": [{"code": "\\ud800"}]}',
        )
        assert r.status_code == 400
        r = await http.post(
            f"/owner/scans/{sid}/member", headers=bearer(key), content=b'{"member": "\\ud800"}'
        )
        assert r.status_code == 400


async def owner_survey_slot(pool: AsyncConnectionPool, tmp: Path) -> tuple[UUID, str]:
    """An owner's slot with a QR ad asking "Tried it?" (card q), booked as a survey with an
    offer: (slot, key)."""
    async with pool.connection() as conn:
        r, key = await create_integration(conn, "Maruetsu", SCAN_PAGE)
        slot = await create_slot(conn, "Checkout", integration_id=r.id, placement="screen")
        c = creative()
        c["layers"] += [
            QR,
            {
                "id": "q",
                "content": {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]},
            },
        ]
        overlay, tag = make_export(tmp / "export", c)
        cr = await ingest(conn, Media(tmp / "media", ORIGIN), overlay, tag)
        await book(
            conn, slot.id, cr.sha256, DAY, DAY, Offer("10% off Pocky", "POCKY10"), survey=True
        )
    return slot.id, key


async def test_answer_route(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key = await owner_survey_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        claimed = await http.post(
            f"/owner/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
        )
        assert claimed.json()["coupon"] is None
        assert claimed.json()["questions"] == [
            {"card": "q", "text": "Tried it?", "choices": ["Yes", "No"]}
        ]

        def answer(body: object, headers: dict[str, str]):
            return http.post(f"/owner/scans/{sid}/answers", headers=headers, json=body)

        good = {"member": "m-1", "answers": {"q": "1"}}
        assert (await answer(good, bearer("nope"))).status_code == 401
        bad = await answer({"member": "m-1", "answers": {"q": "9"}}, bearer(key))
        assert bad.status_code == 400 and bad.json()["error"]
        assert (await answer({"member": "m-1"}, bearer(key))).status_code == 400
        assert (await answer({"answers": {"q": "1"}}, bearer(key))).status_code == 400
        other = await answer({"member": "m-2", "answers": {"q": "1"}}, bearer(key))
        assert other.status_code == 409
        done = await answer(good, bearer(key))
        assert done.status_code == 200
        assert done.json()["coupon"]["code"].startswith("POCKY10-")
        assert done.json()["questions"] == []
        assert (await answer(good, bearer(key))).json() == done.json()
        assert (
            await http.post("/owner/scans/nope/answers", headers=bearer(key), json=good)
        ).status_code == 404


async def test_a_plain_claim_has_no_questions(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        r = await http.post(
            f"/owner/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
        )
    assert set(r.json()) == {"booking", "offer", "destination", "coupon"}
