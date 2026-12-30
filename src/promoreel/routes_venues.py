"""Venues: an owner's Settings → 店舗, and the advertiser's directory of them."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse

from promoreel import assets, install, ios, routes_start, venues
from promoreel.bookings import today_in
from promoreel.i18n import t
from promoreel.pages import (
    form,
    local,
    locale_of,
    render,
    require_advertiser,
    require_owner_admin,
    same_origin,
)
from promoreel.push import Watch
from promoreel.sessions import Session
from promoreel.venues import VenueError

HEARTBEAT_S = 25
PHOTO_EXTS = ("png", "jpg", "jpeg", "webp")


async def checked_photo(request: Request, conn: Any, value: str | None) -> str | None:
    """`value` as this app's stored photo path; None for none. Anything not uploaded here, or
    not a png, jpeg or webp, is refused."""
    if not value:
        return None
    path = request.app.state.media.stored(value)
    name = path.rsplit("/", 1)[-1] if path else ""
    sha256, _, ext = name.partition(".")
    if not (path and ext in PHOTO_EXTS and await assets.registered(conn, sha256, ext)):
        raise VenueError("Upload the photo again.")
    return path


def router() -> APIRouter:
    r = APIRouter()
    guard = Depends(require_owner_admin)
    ok = Depends(same_origin)

    async def settings_page(
        request: Request, session: Session, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        assert session.org
        async with request.app.state.db().connection() as conn:
            mine = await venues.org_venues(conn, session.org.id)
            listed = await venues.listed(conn, session.org.id)
            kinds = await venues.kind_names(conn, locale_of(request))
        return render(
            request, "settings_venues.html", status, venues=mine, listed=listed,
            prefectures=venues.PREFECTURES, kinds=kinds, **ctx,
        )  # fmt: skip

    async def save(request: Request, session: Session, venue_id: UUID | None) -> Any:
        assert session.org
        fields = await form(request)
        try:
            async with request.app.state.db().connection() as conn:
                values = venues.parse(fields, await venues.kind_names(conn, "en"))
                photo = None if "remove_photo" in fields else values["photo"]
                values["photo"] = await checked_photo(request, conn, photo)
                if venue_id is None:
                    await venues.create(conn, session.org.id, values)
                else:
                    await venues.update(conn, session.org.id, venue_id, values)
        except VenueError as e:
            error = t(str(e), locale_of(request))
            if fields.get("next") == "/start":  # the setup wizard's step
                return await routes_start.page(
                    request, session, 400, "screen", error=error, f=fields
                )
            return await settings_page(
                request, session, 400, error=error, f=fields, editing=venue_id
            )
        return RedirectResponse(local(fields.get("next", ""), "/settings/venues"), 303)

    @r.get("/settings/venues", response_class=HTMLResponse)
    async def settings(request: Request, session: Session = guard):
        return await settings_page(request, session)

    @r.post("/settings/venues", dependencies=[ok], response_model=None)
    async def add(request: Request, session: Session = guard):
        return await save(request, session, None)

    @r.post("/settings/venues/{venue_id}", dependencies=[ok], response_model=None)
    async def edit(request: Request, venue_id: UUID, session: Session = guard):
        return await save(request, session, venue_id)

    @r.post("/settings/venues/{venue_id}/delete", dependencies=[ok], response_model=None)
    async def remove(request: Request, venue_id: UUID, session: Session = guard):
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                await venues.delete(conn, session.org.id, venue_id)
        except VenueError as e:  # screens still stand there
            return await settings_page(
                request, session, 400, error=e.translated(locale_of(request))
            )
        return RedirectResponse("/settings/venues", 303)

    @r.get("/venues", response_class=HTMLResponse)
    async def find(request: Request, session: Session = Depends(require_advertiser)):
        """The advertiser's directory: venues and slots in no venue, filtered by the query, each
        with what it sells for the month chosen."""
        assert session.org
        q, now = request.query_params, request.app.state.now()
        # six months, from the first that can still be booked whole
        months = [ios.snap("month", today_in(install.TIMEZONE, now) + timedelta(days=1))]
        while len(months) < 6:
            months.append(ios.last_day("month", months[-1], 1) + timedelta(days=1))
        month = next((m for m in months if f"{m:%Y-%m}" == q.get("month")), months[0])
        placement = q.get("placement") if q.get("placement") in ("screen", "page") else None
        async with request.app.state.db().connection() as conn:
            kinds = await venues.kind_names(conn, locale_of(request))
            kind = q.get("kind") if q.get("kind") in kinds else None
            cards = await venues.directory(conn, session.org.id, month, kind, placement, now)
        return render(
            request, "venues.html", cards=cards, prefectures=venues.PREFECTURES, kinds=kinds,
            months=months, f={"month": month, "kind": kind, "placement": placement},
        )  # fmt: skip

    @r.get("/venues/events", dependencies=[Depends(require_advertiser)])
    async def events(request: Request) -> StreamingResponse:
        """Tells an open search that what it lists may have changed; never what changed."""
        queue: asyncio.Queue[str] = asyncio.Queue()
        searches = request.app.state.refs.searches

        async def stream() -> AsyncGenerator[str]:
            searches.tell(Watch(queue.put_nowait, True))
            try:
                yield ": open\n\n"
                while True:
                    try:
                        yield await asyncio.wait_for(queue.get(), HEARTBEAT_S)
                    except TimeoutError:
                        yield ": ping\n\n"
            finally:  # a disconnect cancels the stream here
                searches.tell(Watch(queue.put_nowait, False))

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return r
