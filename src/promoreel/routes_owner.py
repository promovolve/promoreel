"""An owner's routes, called from its server, never a browser (so no CORS): claim a logged-in
member's scan for the booking's offer, or look a scan up for someone who doesn't log in. The
key travels only in a header."""

import json
from collections.abc import Callable
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel.coupons import record_uses
from promoreel.integrations import Integration, authenticate_integration
from promoreel.scans import (
    AnswersError,
    Claim,
    ScanClaimedError,
    ScanExpiredError,
    ScanNotClaimedError,
    ScanNotFoundError,
    answer_scan,
    claim,
    lookup,
)

NO_SCAN = "No such scan."  # also for another owner's scan, so a key can't probe them
BAD_BODY = 'The body must be {"member": "<1 to 128 characters>"}.'
BAD_USES = 'The body must be {"uses": [1 to 1000 uses]}.'
BAD_ANSWERS = 'The body must be {"member": "<1 to 128 characters>", "answers": {"<card>": "<n>"}}.'


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _integration(conn: AsyncConnection, request: Request) -> Integration | None:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        return None
    return await authenticate_integration(conn, key.strip())


def _json(raw: bytes) -> object | None:
    """The body, or None if it isn't JSON or holds a string Postgres can't (a lone surrogate)."""
    try:
        body = cast(object, json.loads(raw))
        json.dumps(body, ensure_ascii=False).encode()
    except (
        ValueError,
        UnicodeEncodeError,
    ):  # UnicodeEncodeError is a ValueError; said for clarity
        return None
    return body


def _member(raw: bytes) -> str | None:
    body = _json(raw)
    member = cast(dict[str, object], body).get("member") if isinstance(body, dict) else None
    if not isinstance(member, str) or "\x00" in member:
        return None
    return member if 1 <= len(member) <= 128 else None


def _uses(raw: bytes) -> list[object] | None:
    body = _json(raw)
    uses = cast(dict[str, object], body).get("uses") if isinstance(body, dict) else None
    if not isinstance(uses, list):
        return None
    uses = cast(list[object], uses)
    return uses if 1 <= len(uses) <= 1000 else None


def _claimed(c: Claim) -> JSONResponse:
    """A claim's or an answer's reply; `questions` only for a survey booking."""
    offer = c.offer and {"title": c.offer.title, "code": c.offer.code}
    coupon = c.coupon and {"code": c.coupon.code, "until": c.coupon.until.isoformat()}
    body: dict[str, object] = {
        "booking": str(c.booking),
        "offer": offer,
        "destination": c.destination,
        "coupon": coupon,
    }
    if c.questions is not None:
        body["questions"] = [
            {"card": q.card, "text": q.text, "choices": q.choices} for q in c.questions
        ]
    return JSONResponse(body)


def router(pool: Callable[[], AsyncConnectionPool]) -> APIRouter:
    r = APIRouter()

    @r.post("/owner/scans/{scan_id}/member")
    async def member_scan(scan_id: str, request: Request) -> JSONResponse:
        raw = await request.body()  # read first: a slow client never holds a pool connection
        async with pool().connection() as conn:
            integration = await _integration(conn, request)
            if integration is None:
                return _error(401, "Unknown owner key.")
            member = _member(raw)
            if member is None:
                return _error(400, BAD_BODY)
            try:
                c = await claim(conn, integration.id, scan_id, member)
            except ScanNotFoundError:
                return _error(404, NO_SCAN)
            except ScanClaimedError as e:
                return _error(409, str(e))
            except ScanExpiredError as e:
                return _error(410, str(e))
        return _claimed(c)

    @r.post("/owner/scans/{scan_id}/answers")
    async def member_answers(scan_id: str, request: Request) -> JSONResponse:
        raw = await request.body()
        async with pool().connection() as conn:
            integration = await _integration(conn, request)
            if integration is None:
                return _error(401, "Unknown owner key.")
            member, body = _member(raw), _json(raw)
            if member is None or not isinstance(body, dict) or "answers" not in body:
                return _error(400, BAD_ANSWERS)
            answers = cast(dict[str, object], body)["answers"]
            try:
                c = await answer_scan(conn, integration.id, scan_id, member, answers)
            except ScanNotFoundError:
                return _error(404, NO_SCAN)
            except ScanNotClaimedError as e:
                return _error(409, str(e))
            except ScanExpiredError as e:
                return _error(410, str(e))
            except AnswersError as e:
                return _error(400, str(e))
        return _claimed(c)

    @r.post("/owner/coupons/used")
    async def coupons_used(request: Request) -> JSONResponse:
        raw = await request.body()
        async with pool().connection() as conn:  # one transaction for the whole call
            integration = await _integration(conn, request)
            if integration is None:
                return _error(401, "Unknown owner key.")
            uses = _uses(raw)
            if uses is None:
                return _error(400, BAD_USES)
            results = await record_uses(conn, integration, uses)
        return JSONResponse({"results": [{"code": c, "result": r} for c, r in results]})

    @r.get("/owner/scans/{scan_id}")
    async def scan_of(scan_id: str, request: Request) -> JSONResponse:
        async with pool().connection() as conn:
            integration = await _integration(conn, request)
            if integration is None:
                return _error(401, "Unknown owner key.")
            found = await lookup(conn, integration.id, scan_id)
        if found is None:
            return _error(404, NO_SCAN)
        return JSONResponse({"booking": str(found[0]), "destination": found[1]})

    return r
