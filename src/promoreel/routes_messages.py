"""Messages on screens: the operator's page (every screen) and an owner's (its own screens, for
any member). Sending asks once more first, with how many screens it reaches."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from promoreel import messages, venues
from promoreel.messages import MessageError
from promoreel.pages import (
    form,
    locale_of,
    missing,
    render,
    require_operator,
    require_owner,
    same_origin,
)
from promoreel.sessions import Session


def _where(f: dict[str, str]) -> UUID | None:
    """The venue an owner picked; None for all of them."""
    if not (where := f.get("where", "")):
        raise MessageError("Choose where.")
    try:
        return None if where == "all" else UUID(where)
    except ValueError:
        raise MessageError("No such venue.") from None


def _add(r: APIRouter, path: str, who: Any, operator: bool) -> None:
    """The page at `path` with its two actions, for those `who` lets in."""

    async def page(
        request: Request, session: Session, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        at = request.app.state.now()
        org = None if operator else session.org
        async with request.app.state.db().connection() as conn:
            mine = await messages.active(conn, org.id if org else None, at)
            theirs = [] if operator else await messages.active(conn, None, at)
            places = await venues.org_venues(conn, org.id) if org else []
        return render(
            request, "messages.html", status, to=path, operator=operator, mine=mine, theirs=theirs,
            venues=places, minutes=messages.MINUTES, max=messages.TEXT_MAX, now=at,
            kinds=messages.KINDS, names={str(v.id): v.name for v in places},
            org_name=org.name if org else "",
            **{"f": {}, "sure": None, **ctx},
        )  # fmt: skip

    @r.get(path, response_class=HTMLResponse)
    async def show(request: Request, session: Session = Depends(who)):
        return await page(request, session)

    @r.post(path, dependencies=[Depends(same_origin)], response_model=None)
    async def send(request: Request, session: Session = Depends(who)):
        f = await form(request)
        if f.get("edit"):  # back from the confirm step
            return await page(request, session, f=f)
        assert operator or session.org
        org_id = None if operator or not session.org else session.org.id
        try:
            minutes = f.get("minutes", "")
            async with request.app.state.db().connection() as conn:
                venue_id = None if operator else _where(f)
                show = f.get("show")
                if show not in ("full", "strip"):
                    raise MessageError("Choose how it shows.")
                kind = f.get("kind", "")
                what = (org_id, venue_id, kind, f.get("text", ""), int(minutes or 0)
                        if minutes.isdecimal() else 0)  # fmt: skip
                if f.get("sure") == "1":
                    await messages.send(
                        conn, org_id, venue_id, kind, what[3], show == "full", what[4],
                        session.user.id, request.app.state.now(),
                    )  # fmt: skip
                    return RedirectResponse(path, 303)
                await messages.check(conn, *what)
                n = await messages.connected(conn, org_id, venue_id)
        except MessageError as e:
            error = e.translated(locale_of(request))
            return await page(request, session, 400, f=f, error=error)
        return await page(request, session, f=f, sure=n)

    @r.post(path + "/{message_id}/stop", dependencies=[Depends(same_origin)], response_model=None)
    async def stop(request: Request, message_id: UUID, session: Session = Depends(who)):
        assert operator or session.org
        org_id = None if operator or not session.org else session.org.id
        try:
            async with request.app.state.db().connection() as conn:
                await messages.stop(conn, org_id, message_id, request.app.state.now())
        except MessageError as e:
            raise missing(request, e.template) from None
        return RedirectResponse(path, 303)


def router() -> APIRouter:
    r = APIRouter()
    _add(r, "/op/messages", require_operator, operator=True)
    _add(r, "/messages", require_owner, operator=False)  # every member: whoever is there sends
    return r
