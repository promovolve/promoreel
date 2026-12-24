import json
import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from psycopg_pool import AsyncConnectionPool

from promoreel.bookings import Offer, book
from promoreel.creatives import ingest
from promoreel.media import Media
from promoreel.integrations import create_integration
from promoreel.slots import create_slot
from exports import creative, make_export
from helpers import serve
from owner_spec import BASE, SPEC, check, valid
from test_screen_routes import DAY, ORIGIN, QR, app_for, next_event, opened, paired, qr_url
from test_screen_routes import asgi as plain_asgi

SCAN_PAGE = "https://shop.example/scan"


@asynccontextmanager
async def asgi(app: FastAPI) -> AsyncGenerator[httpx.AsyncClient]:
    """Every owner reply in this file is checked against the published spec."""
    async with plain_asgi(app) as http:
        http.event_hooks["response"].append(check)
        yield http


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
                    f"/owner/v1/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
                )
                assert r.status_code == 200, r.text
                body = r.json()
                assert body.pop("coupon")["code"].startswith("POCKY10-")
                assert body == {
                    "booking": str(booking),
                    "offer": {"title": "10% off Pocky", "code": "POCKY10", "fields": {}},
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
            return http.post(f"/owner/v1/scans/{scan}/member", headers=headers, json=body)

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
        r = await http.get(f"/owner/v1/scans/{sid}", headers=bearer(key))
        assert r.status_code == 200
        assert r.json() == {"booking": str(booking), "destination": "https://advertiser.example/"}
        assert (await http.get(f"/owner/v1/scans/{sid}", headers=bearer(other))).status_code == 404
        assert (await http.get(f"/owner/v1/scans/{sid}")).status_code == 401
        assert (await http.get("/owner/v1/scans/a%00b", headers=bearer(key))).status_code == 404


async def test_the_owner_api_is_under_owner_with_no_old_path(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, booking = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        r = await http.get(f"/owner/v1/scans/{sid}", headers=bearer(key))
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
            f"/owner/v1/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
        )
        code = r.json()["coupon"]["code"]
        at = datetime.now(UTC).isoformat()
        one = {"uses": [{"code": code, "at": at, "amount": 480}]}

        def post(body: object, headers: dict[str, str]):
            return http.post("/owner/v1/coupons/used", headers=headers, json=body)

        assert (await post(one, {})).status_code == 401
        assert (await post(one, bearer("nope"))).status_code == 401
        many = {"uses": [{"code": code, "at": at}] * 1001}
        bads: list[object] = [[], {}, {"uses": []}, {"uses": "x"}, many]
        for bad in bads:
            assert (await post(bad, bearer(key))).status_code == 400
        raw = await http.post("/owner/v1/coupons/used", headers=bearer(key), content=b"{")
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
        r = await http.post("/owner/v1/coupons/used", headers=bearer(key), content=lone)
        assert r.status_code == 400
        r = await http.post(
            "/owner/v1/coupons/used",
            headers=bearer(key),
            content=b'{"uses": [{"code": "\\ud800"}]}',
        )
        assert r.status_code == 400
        r = await http.post(
            f"/owner/v1/scans/{sid}/member", headers=bearer(key), content=b'{"member": "\\ud800"}'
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
            f"/owner/v1/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
        )
        assert claimed.json()["coupon"] is None
        assert claimed.json()["questions"] == [
            {"card": "q", "text": "Tried it?", "choices": ["Yes", "No"]}
        ]

        def answer(body: object, headers: dict[str, str]):
            return http.post(f"/owner/v1/scans/{sid}/answers", headers=headers, json=body)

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
            await http.post("/owner/v1/scans/nope/answers", headers=bearer(key), json=good)
        ).status_code == 404


async def test_a_plain_claim_has_no_questions(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        r = await http.post(
            f"/owner/v1/scans/{sid}/member", headers=bearer(key), json={"member": "m-1"}
        )
    assert set(r.json()) == {"booking", "offer", "destination", "coupon"}


async def _coupon(
    http: httpx.AsyncClient, pool: AsyncConnectionPool, slot: UUID, key: str
) -> str:
    """A member's coupon code."""
    sid = await scanned(http, await paired(http, pool, slot))
    r = await http.post(f"/owner/v1/scans/{sid}/member", headers=bearer(key), json={"member": "m"})
    return r.json()["coupon"]["code"]


async def test_the_till_checks_a_coupon_without_using_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, other, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        code = await _coupon(http, pool, slot, key)

        async def ask(body: object, k: str = key) -> httpx.Response:
            return await http.post("/owner/v1/coupons/check", headers=bearer(k), json=body)

        for typed in (code, f" {code.lower()} "):
            r = (await ask({"code": typed})).json()
            assert r["code"] == typed and r["result"] == "usable" and r["used_at"] is None
            assert r["offer"] == {"title": "10% off Pocky", "code": "POCKY10", "fields": {}}
            assert r["until"]
        theirs, none = await ask({"code": code}, other), await ask({"code": "NOPE"})
        assert theirs.json() == none.json() | {"code": code}
        assert none.json()["result"] == "unknown" and none.json()["offer"] is None
        bads: list[object] = [{}, [], {"code": ""}, {"code": 7}, {"code": "x" * 129}]
        for bad in [*bads, {"code": "a\x00b"}]:
            r = await ask(bad)
            assert r.status_code == 400 and r.json()["code"] == "bad_request"
        assert (await ask({"code": code}, "nope")).status_code == 401
        use = {"uses": [{"code": code, "at": datetime.now(UTC).isoformat()}]}
        r = await http.post("/owner/v1/coupons/used", headers=bearer(key), json=use)
        assert r.json()["results"][0]["result"] == "counted"  # the checks used nothing
        used = (await ask({"code": code})).json()
        assert used["result"] == "used_before" and used["used_at"]
        async with pool.connection() as conn:
            await conn.execute(
                "update scans set used_at = null, coupon_until = now() - interval '1 minute'"
                " where coupon_code = %s",
                (code,),
            )
        assert (await ask({"code": code})).json()["result"] == "expired"


async def test_a_refund_undoes_the_use(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        code, at = await _coupon(http, pool, slot, key), datetime.now(UTC).isoformat()

        async def post(call: str, body: object, k: str = key) -> httpx.Response:
            return await http.post(f"/owner/v1/coupons/{call}", headers=bearer(k), json=body)

        async with pool.connection() as conn:
            await conn.execute(
                "update bookings set first_day = current_date, last_day = current_date"
            )
        r = await post("undo", {"code": code, "at": at})
        assert r.json()["result"] == "not_used"  # its report hasn't come
        await post("used", {"uses": [{"code": code, "at": at, "amount": 120}]})
        r = await post("undo", {"code": code, "at": at})
        assert r.json() == {"code": code, "result": "undone"}
        assert (await post("check", {"code": code})).json()["result"] == "usable"
        for bad in ({"code": code}, {"at": at}, {"code": code, "at": "2026-12-03T18:05:00"}):
            r = await post("undo", bad)
            assert r.status_code == 400 and r.json()["code"] == "bad_request"
        assert (await post("undo", {"code": code, "at": at}, "nope")).status_code == 401


async def test_every_error_is_json_with_a_code(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    slot, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        sid = await scanned(http, await paired(http, pool, slot))
        member = f"/owner/v1/scans/{sid}/member"

        async def code(method: str, path: str, body: bytes = b"", k: str = key) -> tuple[int, str]:
            r = await http.request(method, path, headers=bearer(k), content=body)
            return r.status_code, r.json()["code"]

        assert await code("GET", "/owner/v1/nope") == (404, "not_found")
        assert await code("GET", "/owner/scans/x") == (404, "not_found")
        assert await code("GET", member) == (405, "method_not_allowed")
        assert await code("POST", member, b"{}", "nope") == (401, "unknown_key")
        assert await code("POST", member, b"[" * 100_000) == (400, "bad_request")
        assert await code("POST", member, b"x" * (1024 * 1024 + 1)) == (413, "too_large")
        nope = b'{"member": "m"}'
        assert await code("POST", "/owner/v1/scans/x/member", nope) == (404, "no_such_scan")
        assert (await http.post(member, headers=bearer(key), content=nope)).status_code == 200
        assert await code("POST", member, b'{"member": "n"}') == (409, "scan_claimed")
        answers = f"/owner/v1/scans/{sid}/answers"
        given = b'{"member": "%s", "answers": {}}'
        assert await code("POST", answers, given % b"n") == (409, "scan_not_claimed")
        assert await code("POST", answers, given % b"m") == (409, "no_questions")


async def test_a_fault_on_our_side_is_json_too(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from psycopg import OperationalError  # noqa: PLC0415

    from promoreel import install, routes_owner  # noqa: PLC0415

    _, key, _, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:
        for error, status, code in (
            (RuntimeError("secret detail"), 500, "internal_error"),
            (OperationalError("secret detail"), 503, "unavailable"),
        ):

            async def fail(*_: object, error: Exception = error) -> None:
                raise error

            monkeypatch.setattr(routes_owner, "lookup", fail)
            r = await http.get("/owner/v1/scans/x", headers=bearer(key))
            assert (r.status_code, r.json()["code"]) == (status, code)
            assert "secret" not in r.text
        monkeypatch.undo()

        async def down(*_: object) -> bool:
            raise OperationalError("secret detail")

        monkeypatch.setattr(install, "stale", lambda: True)  # the check before every route
        monkeypatch.setattr(install, "load", down)
        r = await http.get("/owner/v1/scans/x", headers=bearer(key))
        assert (r.status_code, r.json()["code"]) == (503, "unavailable")


async def test_an_owner_over_its_limit_waits_and_others_do_not(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from promoreel import routes_owner  # noqa: PLC0415

    monkeypatch.setattr(routes_owner, "CALLS", ("owner", 2, 60.0))
    _, key, other, _ = await owner_slot(pool, tmp_path)
    async with asgi(app_for(db_url, schema, tmp_path)) as http:

        async def get(k: str) -> httpx.Response:
            return await http.get("/owner/v1/scans/x", headers=bearer(k))

        assert [(await get(key)).status_code for _ in range(3)] == [404, 404, 429]
        assert (await get(key)).json()["code"] == "too_many_requests"
        assert (await get(key)).headers["retry-after"] == "60"  # when the window has passed
        assert (await get(other)).status_code == 404

        async def late(*_: object, **__: object) -> None:
            raise TimeoutError

        monkeypatch.setattr(routes_owner, "ask", late)
        assert (await get(key)).status_code == 404  # a limiter that is down stops no till


def test_the_spec_names_every_call_and_its_examples_hold() -> None:
    from promoreel.routes_owner import CALLS, router  # noqa: PLC0415

    made = cast(list[APIRoute], router(cast(Any, None), cast(Any, None)).routes)
    routes = {(r.path, m.lower()) for r in made for m in r.methods or ()}
    assert routes == {(BASE + p, m) for p, item in SPEC["paths"].items() for m in item}
    for item in SPEC["paths"].values():
        for op in item.values():
            if "requestBody" in op:
                body = op["requestBody"]["content"]["application/json"]
                valid(body["schema"], body["example"])
    assert str(CALLS[1]) in SPEC["components"]["responses"]["429"]["description"]


async def test_the_guide_and_the_spec_are_public_and_agree(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    schemas = SPEC["components"]["schemas"]
    words = {
        *schemas["Error"]["properties"]["code"]["enum"],
        *schemas["Check"]["properties"]["result"]["enum"],
        *schemas["Undone"]["properties"]["result"]["enum"],
        *schemas["UseResults"]["properties"]["results"]["items"]["properties"]["result"]["enum"],
        *(BASE + p for p in SPEC["paths"]),
        "/static/owner-api.json",
    }
    async with plain_asgi(app_for(db_url, schema, tmp_path)) as http:
        for lang in ("ja", "en"):
            r = await http.get("/developers", headers={"Accept-Language": lang})
            assert r.status_code == 200 and f'<html lang="{lang}"' in r.text
            assert not [w for w in words if w not in r.text]
            assert r.text.count('<svg class="sequence"') == 4  # booking, scan, till, refund
        assert (await http.get("/static/owner-api.json")).json() == SPEC
