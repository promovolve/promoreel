"""The owner API: an owner's server, never a browser (so no CORS), claims a logged-in member's
scan for the booking's offer, and its till checks coupons and reports their use. The key travels
only in a header. Its spec is static/owner-api.json, its guide /developers; tests hold the
replies to the spec."""

import json
import logging
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from ohra import ask
from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from promoreel.addresses import Take
from promoreel.coupons import check, moment, record_uses, undo
from promoreel.integrations import Integration, authenticate_integration
from promoreel.scans import (
    AnswersError,
    Claim,
    NoQuestionsError,
    ScanClaimedError,
    ScanExpiredError,
    ScanNotClaimedError,
    ScanNotFoundError,
    answer_scan,
    claim,
    lookup,
)

if TYPE_CHECKING:
    from promoreel.runtime import Refs

log = logging.getLogger(__name__)

PREFIX = "/owner/"  # every version's; app.BodyLimit leaves these to MAX_BODY here
BASE = "/owner/v1"
MAX_BODY = 1024 * 1024
CALLS = ("owner", 1200, 60.0)  # calls one owner may make: kind, limit, window (s)
NO_SCAN = "No such scan."  # also for another owner's scan, so a key can't probe them
BAD_MEMBER = 'The body must be {"member": "<1 to 128 characters>"}.'
BAD_USES = 'The body must be {"uses": [1 to 1000 uses]}.'
BAD_ANSWERS = 'The body must be {"member": "<1 to 128 characters>", "answers": {"<card>": "<n>"}}.'
BAD_CODE = 'The body must be {"code": "<1 to 128 characters>"}.'
BAD_UNDO = 'The body must be {"code": "<1 to 128 characters>", "at": "<the use\'s time>"}.'

_CODES: dict[type[Exception], tuple[int, str]] = {  # what scans.py raises
    ScanNotFoundError: (404, "no_such_scan"),
    ScanClaimedError: (409, "scan_claimed"),
    ScanNotClaimedError: (409, "scan_not_claimed"),
    NoQuestionsError: (409, "no_questions"),
    ScanExpiredError: (410, "scan_expired"),
    AnswersError: (400, "bad_answers"),
}


class _Refused(Exception):  # noqa: N818
    def __init__(
        self, status: int, code: str, message: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.headers = status, code, headers


def _reply(body: object, status: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(body, status, {"Cache-Control": "no-store", **(headers or {})})


def _error(e: _Refused) -> JSONResponse:
    return _reply({"error": str(e), "code": e.code}, e.status, e.headers)


def no_route(exc: HTTPException) -> JSONResponse:
    """The answer for an address or a method the API doesn't have (pages.not_found)."""
    code = "method_not_allowed" if exc.status_code == 405 else "not_found"
    return _error(_Refused(exc.status_code, code, str(exc.detail), dict(exc.headers or {})))


def unavailable() -> JSONResponse:
    """The answer while the database doesn't (also app.set_up_first's, before any route)."""
    return _error(_Refused(503, "unavailable", "Try again shortly.", {"Retry-After": "10"}))


class _Route(APIRoute):
    """Turns whatever a call raises into the API's JSON error."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await handle(request)
            except _Refused as e:
                return _error(e)
            except tuple(_CODES) as e:
                return _error(_Refused(*_CODES[type(e)], str(e)))
            except (PoolTimeout, OperationalError):
                log.exception("owner API: the database didn't answer")
                return unavailable()
            except ClientDisconnect:  # nobody is left to read this
                return _error(_Refused(400, "bad_request", "The body didn't arrive."))
            except Exception:
                log.exception("owner API")
                return _error(_Refused(500, "internal_error", "Something failed on our side."))

        return handler


async def _body(request: Request) -> dict[str, object]:
    """The JSON object sent; {} if it isn't one, or holds a string Postgres can't (a lone
    surrogate): no call takes that."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise _Refused(413, "too_large", "The body is over 1 MiB.")
    try:
        body = cast(object, json.loads(raw))
        json.dumps(body, ensure_ascii=False).encode()
    except (ValueError, RecursionError):  # RecursionError: nested thousands deep
        return {}
    return cast(dict[str, object], body) if isinstance(body, dict) else {}


def _text(value: object, refusal: str) -> str:
    if not isinstance(value, str) or "\x00" in value or not 1 <= len(value) <= 128:
        raise _Refused(400, "bad_request", refusal)
    return value


def _claimed(c: Claim) -> JSONResponse:
    """A claim's or an answer's reply; `questions` only for a survey booking."""
    body: dict[str, object] = {
        "booking": str(c.booking),
        "offer": c.offer and c.offer.json(),
        "destination": c.destination,
        "coupon": c.coupon and {"code": c.coupon.code, "until": c.coupon.until.isoformat()},
    }
    if c.questions is not None:
        body["questions"] = [
            {"card": q.card, "text": q.text, "choices": q.choices} for q in c.questions
        ]
    return _reply(body)


def router(pool: Callable[[], AsyncConnectionPool], refs: "Refs") -> APIRouter:
    r = APIRouter(prefix=BASE, route_class=_Route)

    @asynccontextmanager
    async def caller(request: Request) -> AsyncGenerator[tuple[AsyncConnection, Integration]]:
        """The owner whose key this is, within its limit, and one transaction for the call.
        Read the body first: a slow client never holds a pool connection."""
        scheme, _, key = request.headers.get("authorization", "").partition(" ")
        owner = None
        if scheme.lower() == "bearer" and key.strip():
            async with pool().connection() as conn:
                owner = await authenticate_integration(conn, key.strip())
        if owner is None:
            raise _Refused(
                401, "unknown_key", "Unknown owner key.", {"WWW-Authenticate": "Bearer"}
            )
        try:
            counter = refs.address(f"owner:{owner.id}")
            ok = (await ask(counter, lambda to: Take(*CALLS, to), timeout=0.5)).ok
        except TimeoutError:  # the limit is a courtesy: no till waits long for it
            ok = True
        if not ok:
            wait = {"Retry-After": str(int(CALLS[2]))}
            raise _Refused(429, "too_many_requests", "Too many calls in a minute.", wait)
        async with pool().connection() as conn:
            yield conn, owner

    @r.post("/scans/{scan_id}/member")
    async def member_scan(scan_id: str, request: Request) -> JSONResponse:
        body = await _body(request)
        async with caller(request) as (conn, owner):
            member = _text(body.get("member"), BAD_MEMBER)
            c = await claim(conn, owner.id, scan_id, member)
        return _claimed(c)

    @r.post("/scans/{scan_id}/answers")
    async def member_answers(scan_id: str, request: Request) -> JSONResponse:
        body = await _body(request)
        async with caller(request) as (conn, owner):
            member = _text(body.get("member"), BAD_ANSWERS)
            if "answers" not in body:
                raise _Refused(400, "bad_request", BAD_ANSWERS)
            c = await answer_scan(conn, owner.id, scan_id, member, body["answers"])
        return _claimed(c)

    @r.get("/scans/{scan_id}")
    async def scan_of(scan_id: str, request: Request) -> JSONResponse:
        async with caller(request) as (conn, owner):
            found = await lookup(conn, owner.id, scan_id)
        if found is None:
            raise ScanNotFoundError(NO_SCAN)
        return _reply({"booking": str(found[0]), "destination": found[1]})

    @r.post("/coupons/check")
    async def coupon_check(request: Request) -> JSONResponse:
        body = await _body(request)
        async with caller(request) as (conn, owner):
            code = _text(body.get("code"), BAD_CODE)
            c = await check(conn, owner, code)
        return _reply(
            {
                "code": code,
                "result": c.result,
                "offer": c.offer and c.offer.json(),
                "until": c.until and c.until.isoformat(),
                "used_at": c.used_at and c.used_at.isoformat(),
            }
        )

    @r.post("/coupons/used")
    async def coupons_used(request: Request) -> JSONResponse:
        body = await _body(request)
        async with caller(request) as (conn, owner):
            uses = body.get("uses")
            if not isinstance(uses, list) or not 1 <= len(cast(list[object], uses)) <= 1000:
                raise _Refused(400, "bad_request", BAD_USES)
            results = await record_uses(conn, owner, cast(list[object], uses))
        return _reply({"results": [{"code": c, "result": r} for c, r in results]})

    @r.post("/coupons/undo")
    async def coupon_undo(request: Request) -> JSONResponse:
        body = await _body(request)
        async with caller(request) as (conn, owner):
            code, at = _text(body.get("code"), BAD_UNDO), moment(body.get("at"))
            if at is None:
                raise _Refused(400, "bad_request", BAD_UNDO)
            result = await undo(conn, owner, code, at)
        return _reply({"code": code, "result": result})

    return r
