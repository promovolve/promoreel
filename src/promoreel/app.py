"""The web app: GET /slot/{id} for <cuelay-video slot>, /media for the creatives' files, and a
venue screen's routes (routes_screen.py). /slot and /media are public, nothing in them is more
than the ad already shows; /screen is open to any origin too, since its token is a header. The
signed-in pages (routes_accounts.py, /static) take a POST only from PROMOREEL_ORIGIN."""

import logging
import os
import secrets
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from ohra import Management, ask
from ohra.ext.fastapi import Actors
from psycopg import OperationalError
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from promoreel import (
    dayparts,
    install,
    routes_accounts,
    routes_money,
    routes_op,
    routes_org,
    routes_owner,
    routes_screen,
    routes_setup,
    routes_ads,
    routes_inbox,
    routes_ios,
    routes_reports,
    routes_sites,
    routes_slots,
    routes_start,
    routes_venues,
    routes_boards,
    routes_messages,
    runtime,
    sessions,
    site_map,
    survey,
    weather,
    news,
    sources,
)
from promoreel.addresses import Take, Taken, client_address
from promoreel.answers import CARD, CHOICE
from promoreel.assets import SHA256
from promoreel.bookings import ads_today
from promoreel.db import migrate, open_pool
from promoreel.media import Media
from promoreel.r2 import r2_from_env
from promoreel.loop import build_loop, places
from promoreel.playlist import own_filled, reel_day, reel_week, sample_now
from promoreel.pages import ApiError, PageError, api_error, not_found, page_error
from promoreel.pairing import Pairings
from promoreel.passkeys import Ceremonies, WebAuthn, real_webauthn
from promoreel.payments import Stripe, stripe_from_env
from promoreel.push import SlotMsg
from promoreel.runtime import Refs, root
from promoreel.sweep import locked, steps, sweeper
from promoreel.plays import WEB_EVENTS
from promoreel.slots import Slot, get_slot
from promoreel.sites import origin_host
from promoreel.site_map import hosts_now
from promoreel.writer import (
    SiteRefused,
    WebAnswer,
    WebEvent,
    WebGate,
    WebView,
    delivery_writer,
)

PUBLIC = (  # player.js and the chunks, fonts and wasm it imports: other origins load them all
    "/slot/", "/media/", "/screen/", "/v/", "/p/", "/a/",
    "/static/design/player.js", "/static/design/assets/",
)  # fmt: skip
MEDIA_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",  # named by its hash: never changes
    # An SVG opened by itself runs no script, and nothing is sniffed into something else.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
}
PAGE_HEADERS = {  # every response, unless it set its own (the media's CSP stays)
    # no other site frames a page; no injected <base> moves its links
    "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'none'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",  # no page uses them
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",  # one-use links stay out of other sites' logs
}


log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
# These cap their own bodies (read_capped)
UPLOADS = ("/api/assets/", "/api/ads/")


class BodyLimit:
    """No request body over MAX_BODY, so a few huge anonymous POSTs can't use up a pod's memory;
    uploads have their own, larger caps, and the owner API says it in JSON."""

    def __init__(self, app: ASGIApp) -> None:
        self.app, self.limited = app, RequestBodyLimitMiddleware(app, MAX_BODY)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith((*UPLOADS, routes_owner.PREFIX)):
            return await self.app(scope, receive, send)
        await self.limited(scope, receive, send)


ANSWERS = ("answer", 30, 600.0)  # survey answers one address may send: kind, limit, window (s)
SLOT_CACHE_S = 5
SLOT_CACHE_MAX = 1000  # answers kept; over it, all are forgotten
VIEWER_PATHS = ("/q/", "/a/", "/v/", "/s/", "/p/")  # a scan, an answer, a view, a survey, a play
ONE_USE_PATHS = ("/link/", "/join/")  # a passkey link's or an invite's token


def _no_viewer_paths(record: logging.LogRecord) -> bool:
    """uvicorn's access log line for /q/, /a/, /v/, /s/ or /p/ would put the viewer's IP beside the
    booking they scanned, answered or watched; those keep nothing about the viewer, logs included.
    Nor /link/ or /join/: their token works once, for whoever has it; also where it rides in a
    query, as the language switch's ?next= on those pages. Its args: (client, method, path, …)."""
    args = record.args
    if not (isinstance(args, tuple) and len(args) > 2):
        return True
    path = unquote(str(args[2]))
    return not (path.startswith(VIEWER_PATHS) or any(p in path for p in ONE_USE_PATHS))


# Japan's addresses, as files the venue form looks one up in (design/src/map); free, may stop
GEOLONIA = "https://japanese-addresses-v2.geoloniamaps.com/api/ja"

PREFLIGHT = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
    "Access-Control-Allow-Methods": "GET, POST",
}


def create_app(
    database_url: str,
    media: Media,
    *,
    schema: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    webauthn: WebAuthn | None = None,
    stripe: Stripe | None = None,
    actor_settings: dict[str, Any] | None = None,
    scan_origin: str | None = None,  # where phones reach /q/, when not media.base_url
    weather_fetch: weather.Fetch | None = None,  # tests: JMA's forecast JSON for an office
    news_fetch: news.Fetch | None = None,  # tests: a feed's body for an address
    address_data: str = GEOLONIA,  # or our own copy of its files: an address or a path
    setup_token: str | None = None,  # /setup asks for it; None: a new one, logged at start
) -> FastAPI:
    # one filter, however many apps
    logging.getLogger("uvicorn.access").addFilter(_no_viewer_paths)
    pools: list[AsyncConnectionPool] = []
    gate = WebGate()
    refs = Refs()
    actors: Actors[SlotMsg] = Actors(
        # NOTIFY isn't scoped to a schema, so the listener listens on the plain database URL
        root(
            delivery_writer(lambda: pools[0], gate, refs.site_map),
            refs,
            listen_url=database_url,
            sweep=sweeper(
                lambda: locked(pools[0], lambda: steps(pools[0], app.state.stripe, now, media))
            ),
            sources=sources.source_entity_type(
                sources.loader(weather_fetch or weather.jma, news_fetch or news.fetch, now), now
            ),
        ),
        "promoreel",
        **(actor_settings or {}),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        pool = await open_pool(database_url, schema=schema)
        try:
            await migrate(pool)
            async with pool.connection() as conn:
                if not await install.load(conn) and not setup_token:
                    log.warning(
                        "Not set up yet: open /setup, setup code %s", app.state.setup_token
                    )
            pools.append(pool)
            async with actors.lifespan(app):
                if actors.system.cluster is not None:  # health checks for the probes, bootstrap
                    await Management(actors.system).start()
                await refs.ready.wait()
                async with pool.connection() as conn:
                    await site_map.fill(app.state, conn)

                yield
        finally:
            pools.clear()
            await pool.close()

    app = FastAPI(
        title="Promoreel",
        lifespan=lifespan,
        exception_handlers=actors.exception_handlers,
        docs_url=None,  # the route list is nobody's business
        redoc_url=None,
        openapi_url=None,
    )
    app.state.now = now
    app.state.address_data = address_data
    app.state.media = media  # pages show posters from it (render's media_url)
    app.state.setup_token = setup_token or secrets.token_urlsafe(12)
    app.add_middleware(BodyLimit)
    app.add_exception_handler(ApiError, api_error)
    app.add_exception_handler(PageError, page_error)
    app.add_exception_handler(StarletteHTTPException, not_found)  # a page, not JSON
    origin = media.base_url.rstrip("/")
    app.state.db = lambda: pools[0]
    app.state.origin = origin
    app.state.webauthn = webauthn or real_webauthn(origin)
    app.state.ceremonies = Ceremonies(refs)
    app.state.pairings = Pairings(refs)
    app.state.stripe = stripe  # None: this operator takes no cards
    app.state.sources = sources.Sources(lambda: refs.source)  # widgets' weather and news
    app.state.refs = refs
    app.state.site_map = refs.site_map  # slot → hosts; site_map.hosts_now reads it

    @app.middleware("http")
    async def set_up_first(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Until the first-run page is used, it is the only page; another pod's setup counts
        as soon as its row is there, and its rename within install.FRESH seconds. The open pages
        load it too: setup's passkey step may come to a pod that didn't do the setup."""
        if not install.CURRENCY or install.stale():
            try:
                async with pools[0].connection() as conn:
                    done = await install.load(conn)
            except (PoolTimeout, OperationalError):
                if request.url.path.startswith(routes_owner.PREFIX):  # its errors are JSON
                    return routes_owner.unavailable()
                raise
            if not done and not request.url.path.startswith(routes_setup.OPEN):
                return RedirectResponse("/setup", 303)
        return await call_next(request)

    @app.middleware("http")
    async def any_origin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method == "OPTIONS" and request.url.path.startswith("/screen/"):
            response = Response(status_code=204, headers=PREFLIGHT)
        else:
            response = await call_next(request)
        if request.url.path.startswith(PUBLIC):
            response.headers["Access-Control-Allow-Origin"] = "*"
        if request.url.path.startswith("/slot/"):
            response.headers["Vary"] = "Origin"  # the answer depends on who asks
        if request.url.path.startswith("/media/") and response.status_code in (200, 206, 304):
            response.headers.update(MEDIA_HEADERS)
        if request.url.path.startswith("/static/"):
            # Vite's chunks are named by their hash; the rest (app.css, design.js) keep their
            # name across deploys, so the browser asks again each time (a 304 if unchanged). A
            # missing chunk (an old pod, mid-deploy) is asked again too, or the editor stays blank.
            hashed = request.url.path.startswith("/static/design/assets/")
            hashed = hashed and response.status_code == 200
            forever = MEDIA_HEADERS["Cache-Control"]
            response.headers["Cache-Control"] = forever if hashed else "no-cache"
        for name, value in PAGE_HEADERS.items():
            response.headers.setdefault(name, value)
        if origin.startswith("https://"):  # plain http (a local run) must stay reachable
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    cache = {"Cache-Control": "public, max-age=60"}
    # the public answers of the last SLOT_CACHE_S, so a flood runs the queries once
    answered: dict[tuple[UUID, datetime], tuple[datetime, bool, dict[str, Any]]] = {}

    def public(s: Slot, content: dict[str, Any]) -> JSONResponse:
        if len(answered) >= SLOT_CACHE_MAX:
            answered.clear()
        hour = now().replace(minute=0, second=0, microsecond=0)
        until = now() + timedelta(seconds=SLOT_CACHE_S)
        answered[s.id, hour] = (until, s.placement == "page", content)
        return JSONResponse(content, headers=cache)

    @app.get("/slot/{slot_id}")
    async def slot(
        request: Request,
        slot_id: str,
        preview: bool = False,
        at: str = "",
        reel: str | None = None,
    ) -> JSONResponse:
        """Today's booked ads, else the owner's own content. A preview (the slot's page) sends
        no views or plays, so it doesn't count as an advertiser's, and a slot that isn't active
        previews only for its organisation's members and the operator; with `at`
        ("{weekday}-{hour}", an hour on the timetable) it is the next time that hour comes round,
        this one included, and with `reel` (the reel painted there, saved or not; empty for the
        default) that reel."""
        try:
            sid = UUID(slot_id)
        except ValueError:
            sid = None
        origin = request.headers.get("origin")
        foreign = origin is not None and origin != app.state.origin  # another site's page
        if sid and not preview:
            hour = now().replace(minute=0, second=0, microsecond=0)
            until, page, content = answered.get((sid, hour), (None, False, None))
            if until and now() < until:
                # a foreign site only when this pod's map lists it; else the check below decides
                hosts = app.state.site_map.hosts(sid) if foreign and page else None
                if not foreign or (hosts and origin_host(origin or "") in hosts):
                    return JSONResponse(content, headers=cache)
        async with pools[0].connection() as conn:
            s = await get_slot(conn, sid) if sid else None
            if s and preview and s.status != "active":
                # not public yet (or any more): its own organisation's look, or the operator's
                token = request.cookies.get(sessions.COOKIE)
                who = await sessions.resolve(conn, token) if token else None
                if not who or not (who.user.operator or (who.org and who.org.id == s.org_id)):
                    s = None
            if s is None:
                return JSONResponse({"error": "no such slot"}, status_code=404)
            if foreign and origin is not None:
                host = origin_host(origin)
                page = s.placement == "page" and not preview
                if not page or not host or host not in await hosts_now(app.state, conn, s.id):
                    # only a page slot notes it; a long Origin can't be a key (and isn't a site)
                    if page and origin != "null" and len(origin) <= 255 and gate.admit():
                        actors.system.tell(SiteRefused(s.id, origin, now()))
                    return JSONResponse({"error": "site not allowed"}, status_code=403)
            if s.placement == "screen" and not preview:  # screens fetch their own playlist
                return public(s, {"slot": str(s.id), "ads": []})
            local = now().astimezone(ZoneInfo(s.timezone))
            if preview and at:
                wd, _, h = at.partition("-")
                if not (wd.isdigit() and h.isdigit() and int(wd) < 7 and int(h) < 24):
                    return JSONResponse({"error": "at is weekday-hour"}, status_code=400)
                hour = local.replace(minute=0, second=0, microsecond=0)
                local = hour.replace(hour=int(h)) + timedelta((int(wd) - hour.weekday()) % 7)
                if local < hour:  # gone by today
                    local += timedelta(7)
            hours = await dayparts.days(conn, s.id, local.date(), local.date())
            now_id = dayparts.in_force(hours, local)
            now_dp = await dayparts.get(conn, now_id) if now_id else None
            ads = (
                await ads_today(conn, s.id, local.date(), media, daypart_id=now_dp.id)
                if now_dp
                else []
            )
            booked = len(ads)
            # own content: the reel painted now, under any kind; a preview's paint, if it sent it
            rid = dayparts.in_force(reel_day(await reel_week(conn, s.id), local.date()), local)
            if preview and reel is not None:
                try:
                    rid = UUID(reel) if reel else None  # another slot's reel plays the default
                except ValueError:
                    return JSONResponse({"error": "reel is a reel id"}, status_code=400)

            async def own() -> list[dict[str, Any]]:
                """The reel's items, boards filled, and widgets, as a screen gets them."""
                first = None  # a screen's preview shows its first screen's widgets
                if s.placement == "screen":
                    cur = await conn.execute(
                        "select id from screens where slot_id = %s and paired_at is not null"
                        " and removed_at is null order by paired_at limit 1",
                        (s.id,),
                    )
                    first = (await cur.fetchone() or [None])[0]
                today = now().astimezone(weather.JST).date()  # the day widgets' forecasts are for
                got, _, _ = await own_filled(
                    conn, app.state.sources, s.id, media, rid, first, today
                )
                return got

            row: list[int | None] = []
            if s.placement == "screen":  # a preview: the screen's loop, own in the free positions
                got, length = await own(), now_dp.loop if now_dp else 0
                ads = build_loop(ads, got, length)
                row = places(booked, min(len(got), len(ads)), length)
                ads = ads or await sample_now(conn, media)  # as a screen does
            elif not ads:  # nothing booked in this kind: the owner's own content
                ads = await own()
            else:  # a page plays the first of a day's set; turns are a screen's
                ads = [{k: v for k, v in a.items() if k != "turns"} for a in ads]
        if preview:
            ads = [{k: v for k, v in a.items() if k not in ("views", "track")} for a in ads]
            positions = now_dp.positions or 0 if now_dp else 0  # the preview says it in words
            return JSONResponse(
                {"slot": str(s.id), "ads": ads, "at": local.isoformat(), "booked": booked,
                 "positions": positions, "row": row}
            )  # fmt: skip
        return public(s, {"slot": str(s.id), "ads": ads})

    # A pixel never errors at the viewer: junk and unknown bookings get 204 too, nothing kept.
    pixel = {"Cache-Control": "no-store"}

    def _uuid(s: str) -> UUID | None:
        try:
            return UUID(s)
        except ValueError:
            return None

    def _ad(s: str) -> str | None:
        return s if SHA256.fullmatch(s) else None

    @app.get("/a/{booking}")
    async def answer(
        request: Request, booking: str, card: str = "", choice: str = "", ad: str = ""
    ) -> Response:
        junk = not (CARD.fullmatch(card) and CHOICE.fullmatch(choice))
        if (b := _uuid(booking)) and not junk:
            try:
                kept = await ask(
                    refs.address(client_address(request)), lambda r: Take(*ANSWERS, r), timeout=3.0
                )
            except TimeoutError:  # not counted, so not kept
                kept = Taken(False)
            if kept.ok and gate.admit():  # admitted last: every admission is told to the writer
                origin = request.headers.get("origin")
                actors.system.tell(WebAnswer(b, card, choice, _ad(ad), origin))
        return Response(status_code=204, headers=pixel)

    # Views and plays go to the writer, past the gate that keeps a flood from filling memory.
    @app.post("/v/{booking}")
    async def view(request: Request, booking: str, ad: str = "") -> Response:
        if (b := _uuid(booking)) and gate.admit():
            actors.system.tell(WebView(b, now(), _ad(ad), request.headers.get("origin")))
        return Response(status_code=204, headers=pixel)

    @app.post("/p/{booking}/{play}/{event}")
    async def play(request: Request, booking: str, play: str, event: str) -> Response:
        b, p = _uuid(booking), _uuid(play)
        if b and p and event in WEB_EVENTS and gate.admit():
            actors.system.tell(WebEvent(b, p, event, now(), request.headers.get("origin")))
        return Response(status_code=204, headers=pixel)

    def survey_page(s: survey.Survey | None) -> HTMLResponse:
        status, html = survey.page(s)
        return HTMLResponse(html, status_code=status, headers=survey.HEADERS)

    @app.get("/s/{scan}", response_model=None)
    async def survey_get(scan: str, request: Request) -> Response:
        async with pools[0].connection() as conn:
            s = await survey.find(conn, scan)
        return survey_page(s and survey.repeat(s, request.cookies))

    @app.post("/s/{scan}", response_model=None)
    async def survey_post(scan: str, request: Request) -> Response:
        """One answer, `CARD=CHOICE` as the page's button sends it; then back to the page, so a
        reload never sends it twice."""
        fields = parse_qsl((await request.body()).decode(errors="replace"))
        async with pools[0].connection() as conn:
            s = await survey.find(conn, scan)
            if s is None or s.closed:
                return survey_page(s)
            # a card this scan already answered: a double tap whose first response, cookie
            # and all, the browser dropped
            again = bool(fields) and fields[0][0] in s.answered
            s = survey.repeat(s, request.cookies)
            stored = bool(fields) and await survey.answer(conn, s, *fields[0])
        r = RedirectResponse(f"/s/{scan}", status_code=303, headers=survey.HEADERS)
        if stored or again:
            r.set_cookie(
                survey.cookie_name(s),
                "1",
                path="/s/",
                expires=survey.cookie_expires(s),
                secure=True,
                httponly=True,
                samesite="lax",
            )
        return r

    app.include_router(routes_setup.router())
    app.include_router(routes_accounts.router())
    app.include_router(routes_org.router())
    app.include_router(routes_op.router())
    app.include_router(routes_money.router())
    app.include_router(routes_money.member_router())
    app.include_router(routes_slots.router())
    app.include_router(routes_start.router())
    app.include_router(routes_venues.router())
    app.include_router(routes_sites.router())
    app.include_router(routes_boards.router())
    app.include_router(routes_messages.router())
    app.include_router(routes_ads.router(media))
    app.include_router(routes_ios.router())
    app.include_router(routes_reports.router())
    app.include_router(routes_inbox.router(media))
    app.include_router(routes_owner.router(lambda: pools[0], refs))
    app.include_router(
        routes_screen.router(lambda: pools[0], lambda: actors.system, media, now, scan_origin)
    )
    media.root.mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=media.root), name="media")
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    return app


def media_from_env() -> Media:
    return Media(
        Path(os.environ.get("PROMOREEL_MEDIA_DIR", "media")),
        os.environ["PROMOREEL_ORIGIN"],
        r2=r2_from_env(),
    )


def from_env() -> FastAPI:
    """For `uvicorn --factory promoreel.app:from_env`."""
    media = media_from_env()
    return create_app(
        os.environ["PROMOREEL_DATABASE_URL"],
        media,
        stripe=stripe_from_env(media.base_url.rstrip("/")),
        actor_settings=runtime.actor_settings(os.environ),
        scan_origin=os.environ.get("PROMOREEL_SCAN_ORIGIN") or None,
        address_data=os.environ.get("PROMOREEL_ADDRESS_DATA", "").strip() or GEOLONIA,
        setup_token=os.environ.get("PROMOREEL_SETUP_TOKEN", "").strip() or None,
    )
