"""A venue screen's routes: pair (show a code, wait for its claim), read today's ads (QR codes
through short links), and hear `changed` pushed over server-sent events. The token travels only
in a header. Also /q/, where a phone's scan is counted on its way to the advertiser's page."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from ohra import ActorSystem, StatusReply, ask_with_status
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from promoreel import dayparts, messages
from promoreel.bookings import ads_today, next_midnight, today_in
from promoreel.loop import build_loop
from promoreel.media import Media
from promoreel.addresses import client_address
from promoreel.pairing import PAIRING_TTL, Gone, Pairings
from promoreel.networks import normal_ip
from promoreel.pages import render
from promoreel.playlist import own_filled, reel_day, sample_now, reel_week
from promoreel.push import CHANGED, SlotMsg, Subscribe, Unsubscribe
from promoreel.scans import scan, with_short_links
from promoreel.screens import (
    OfflinePeriod,
    Refused,
    Screen,
    authenticate,
    label,
    pair,
    joined,
    record_offline,
    remove,
    renew,
)
from promoreel.slots import get_slot
from promoreel.weather import JST
from promoreel.writer import Upload

HEARTBEAT_S = 25
END = ""  # put in a stream's queue, it ends the stream
WAIT_S = 25.0  # a pairing screen's wait is answered within this, claimed or not
log = logging.getLogger(__name__)


class WaitBody(BaseModel):
    code: str = Field(max_length=64)
    secret: str = Field(max_length=64)


class PlaysBody(BaseModel):
    events: list[dict[str, Any]] = Field(max_length=500)


class OfflineItem(BaseModel):
    id: UUID
    kind: Literal["saved", "own", "none"]
    start_age: int = Field(ge=0, le=7 * 86400)
    end_age: int = Field(ge=0, le=7 * 86400)


class OfflineBody(BaseModel):
    periods: list[OfflineItem] = Field(max_length=500)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _denied(screen: Refused | None) -> JSONResponse:
    """401 makes a screen forget its pairing and saved events; a refused address keeps both."""
    if isinstance(screen, Refused):
        return _error(403, "address not allowed")
    return _error(401, "not paired")


# The screen page's service worker, built from design/src/screen/sw.ts. Served from the root so its
# scope can be /screen.
SW_FILE = Path(__file__).parent / "static" / "design" / "screen-sw.js"


def router(
    pool: Callable[[], AsyncConnectionPool],
    system: Callable[[], ActorSystem[SlotMsg]],
    media: Media,
    now: Callable[[], datetime],
    scan_origin: str | None = None,
) -> APIRouter:
    r = APIRouter()
    # each screen's one stream in this process; one per pod at most, as pods don't tell each other
    live: dict[UUID, asyncio.Queue[str]] = {}

    def token_of(request: Request) -> str:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        return token.strip() if scheme.lower() == "bearer" else ""

    async def screen_of(request: Request) -> Screen | Refused | None:
        if not (token := token_of(request)):
            return None
        ip = request.client.host if request.client else None
        async with pool().connection() as conn:
            return await authenticate(conn, token, ip)

    @r.get("/screen", response_class=HTMLResponse)
    async def screen_page(request: Request) -> HTMLResponse:
        return render(request, "screen.html")

    @r.get("/screen-sw.js", response_model=None)
    async def screen_worker() -> Response:
        if not SW_FILE.is_file():
            return Response(status_code=404)
        return FileResponse(
            SW_FILE, media_type="text/javascript", headers={"Cache-Control": "no-cache"}
        )

    @r.post("/screen/pair")
    async def ask_for_code(request: Request) -> JSONResponse:
        """A screen with no token asks for a code to show, and keeps its secret to wait with."""
        pairings: Pairings = request.app.state.pairings
        try:
            if not await pairings.admit(client_address(request)):
                return _error(429, "too many codes, ask later")
            code, secret = await pairings.open()
        except TimeoutError:  # ohra's AskTimeoutError is one
            return _error(503, "no code, ask again")
        seconds = int(PAIRING_TTL.total_seconds())
        return JSONResponse({"code": code, "secret": secret, "seconds": seconds})

    @r.post("/screen/pair/wait")
    async def wait_for_claim(request: Request, body: WaitBody) -> JSONResponse:
        """Answered once its code is claimed, with the screen's token; 202 if it isn't within
        WAIT_S, so the screen waits again; 410 once the code is gone, so it asks for another."""
        pairings: Pairings = request.app.state.pairings

        async def left() -> None:  # the screen went (it reloaded and shows another code)
            while (await request.receive())["type"] != "http.disconnect":
                pass

        waiting = asyncio.ensure_future(pairings.wait(body.code, body.secret, WAIT_S))
        gone = asyncio.ensure_future(left())
        await asyncio.wait((waiting, gone), return_when=asyncio.FIRST_COMPLETED)
        gone.cancel()
        if not waiting.done():  # nobody to answer: a claim now pairs nothing
            waiting.cancel()
            return _error(410, "expired")
        try:
            claim = waiting.result()
        except Gone:
            return _error(410, "expired")
        if claim is None:
            return JSONResponse({"waiting": True}, status_code=202)
        async with pool().connection() as conn:
            got = await pair(conn, claim.slot_id, claim.screen_id, claim.name, claim.venue_id)
            if got is None:  # the slot became a page, the screen was removed, or its place deleted
                return _error(410, "expired")
            screen, token = got
            org, slot_name = await joined(conn, screen.slot_id)
        return JSONResponse(
            {
                "screen": str(screen.id),
                "slot": str(screen.slot_id),
                "name": label(screen.name, screen.id),
                "org": org,  # where it joined, for the screen to say
                "slot_name": slot_name,
                "token": token,
            }
        )

    @r.post("/screen/unpair", response_model=None)
    async def unpair(request: Request) -> Response:
        """The screen's own Disconnect: it is removed, as on the Screens tab."""
        screen = await screen_of(request)
        if not isinstance(screen, Screen):
            return _denied(screen)
        async with pool().connection() as conn:
            await remove(conn, screen.slot_id, screen.id)
        return Response(status_code=204)

    @r.get("/screen/state")
    async def state(request: Request) -> JSONResponse:
        screen = await screen_of(request)
        if not isinstance(screen, Screen):
            return _denied(screen)
        at = now()
        async with pool().connection() as conn:
            slot = await get_slot(conn, screen.slot_id)
            assert slot
            shown_now = await messages.for_screen(conn, screen.id, at)  # its slot approved or not
            if slot.status != "active":  # waiting for the operator, or not approved: no ads at all
                until = next_midnight(slot.timezone, at)
                waiting: dict[str, Any] = {
                    "slot": str(slot.id),
                    "name": label(screen.name, screen.id),
                    "until": until.isoformat(),
                    "seconds": round((until - at).total_seconds()),
                    "ads": [],
                    "waiting": slot.status,
                    "slot_name": slot.name,
                    "messages": shown_now,
                }
                if token := await renew(conn, screen.id, token_of(request)):
                    waiting["token"] = token
                return JSONResponse(waiting, headers={"Cache-Control": "no-store"})
            local = at.astimezone(ZoneInfo(slot.timezone))
            hours = await dayparts.days(conn, slot.id, local.date(), local.date())
            reels = reel_day(await reel_week(conn, slot.id), local.date())
            now_id = dayparts.in_force(hours, local)
            now_dp = await dayparts.get(conn, now_id) if now_id else None
            booked = (
                await ads_today(
                    conn, slot.id, today_in(slot.timezone, at), media, daypart_id=now_dp.id
                )
                if now_dp
                else []
            )
            # the reel painted now, under any kind: it fills the positions nobody bought
            reel = dayparts.in_force(reels, local)
            # widgets get the weather at this screen's venue and the slot's news; the screen asks
            # again once a source has fetched again
            own, skipped, refresh = await own_filled(
                conn, request.app.state.sources, slot.id, media, reel, screen.id,
                at.astimezone(JST).date(),
            )
            for reason in skipped:
                log.info("screen %s: own item skipped: %s", screen.id, reason)
            ads = build_loop(booked, own, now_dp.loop if now_dp else 0)
            if not ads:  # nothing booked or in the reel: the operator's sample
                ads = await sample_now(conn, media)
            # each booked entry as this screen shows it, made once though the loop repeats it
            shown: dict[int, dict[str, Any]] = {}
            for ad in ads:
                if "booking" in ad and id(ad) not in shown:
                    origin = scan_origin or media.base_url
                    shown[id(ad)] = await with_short_links(conn, ad, origin, screen.id)
            ads = [shown.get(id(ad), ad) for ad in ads]
            token = await renew(conn, screen.id, token_of(request))
        until = next_midnight(slot.timezone, at)
        if refresh:  # a moment after the source has fetched again
            until = min(until, at + timedelta(seconds=min(refresh) + 30))
        for t in (dayparts.next_change(hours, local), dayparts.next_change(reels, local)):
            if t:
                until = min(until, datetime.combine(local.date(), t, local.tzinfo))
        body = {
            "slot": str(slot.id),
            "name": label(screen.name, screen.id),  # which screen: its corner, and when idle
            "until": until.isoformat(),
            "seconds": round(
                (until - at).total_seconds()
            ),  # a screen's clock may be off: count down
            "ads": ads,
            "messages": shown_now,
        }
        if token:  # a day old: the device keeps the new one
            body["token"] = token
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @r.post("/screen/plays")
    async def plays(request: Request, body: PlaysBody) -> JSONResponse:
        """A batch of saved events, answered once written. On any error answer the screen keeps
        them and sends them again; their play ids make that harmless."""
        screen = await screen_of(request)
        if not isinstance(screen, Screen):
            return _denied(screen)
        if request.client is None:  # no address to keep: a deployment fault, so try again later
            log.warning("/screen/plays: no client address (a unix socket without proxy headers?)")
            return _error(503, "no client address")
        ip, at = request.client.host, now()
        try:
            ip = normal_ip(ip)  # as last_ip and refusals store it: ::ffff:a.b.c.d is a.b.c.d
        except ValueError:
            pass
        try:
            got = await ask_with_status(
                system(), lambda r: Upload(screen, ip, at, body.events, r), timeout=15
            )
        except (StatusReply.ErrorMessage, TimeoutError):  # ohra's AskTimeoutError is one
            return _error(503, "not recorded, send again")
        return JSONResponse({"accepted": got.accepted, "rejected": got.rejected})

    @r.post("/screen/offline")
    async def offline(request: Request, body: OfflineBody) -> JSONResponse:
        """A screen's times without a connection, sent once it is back; resent, kept once. One
        that ends before it starts is dropped, not the batch with it."""
        screen = await screen_of(request)
        if not isinstance(screen, Screen):
            return _denied(screen)
        periods = [
            OfflinePeriod(p.id, p.kind, p.start_age, p.end_age)
            for p in body.periods
            if p.end_age <= p.start_age
        ]
        async with pool().connection() as conn:
            n = await record_offline(conn, screen.id, now(), periods)
        return JSONResponse({"accepted": n})

    @r.get("/screen/events", response_model=None)
    async def events(request: Request) -> Response:
        screen = await screen_of(request)
        if not isinstance(screen, Screen):
            return _denied(screen)
        queue: asyncio.Queue[str] = asyncio.Queue()
        sub = Subscribe(screen.slot_id, screen.id, queue.put_nowait)

        async def stream() -> AsyncGenerator[str]:
            # subscribed before the first changed. A change the slot's entity hears before the
            # holder's first watch isn't lost: the SlotNew answering that watch sends one more
            system().tell(sub)
            if older := live.get(sub.screen_id):
                older.put_nowait(END)
            live[sub.screen_id] = queue
            try:
                yield CHANGED
                while True:
                    try:
                        if not (event := await asyncio.wait_for(queue.get(), HEARTBEAT_S)):
                            return  # the screen opened a newer stream
                        yield event
                    except TimeoutError:
                        if not isinstance(await screen_of(request), Screen):
                            return  # removed, so it pairs again; or refused, so it retries
                        yield ": ping\n\n"
            finally:  # a disconnect cancels the stream here
                if live.get(sub.screen_id) is queue:
                    del live[sub.screen_id]
                system().tell(Unsubscribe(sub.slot_id, sub.screen_id, sub.send))

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @r.get("/q/{code}", response_model=None)
    async def scanned(code: str) -> Response:
        async with pool().connection() as conn:
            destination = await scan(conn, code)
        if destination is None:
            return _error(404, "no such link")
        return RedirectResponse(destination, status_code=302)

    return r
