"""お知らせ: any member of an owner changes the text of its boards (playlist ads with {names})."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from promoreel import boards
from promoreel.i18n import t
from promoreel.pages import form, locale_of, missing, render, require_owner, same_origin
from promoreel.sessions import Session


def router() -> APIRouter:
    r = APIRouter()
    member = Depends(require_owner)  # every member, not only admins: staff change notices daily

    async def page(
        request: Request, session: Session, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        assert session.org
        async with request.app.state.db().connection() as conn:
            listed = await boards.listed(conn, session.org.id)
        return render(request, "notices.html", status, boards=listed, max=boards.MAX, **ctx)

    @r.get("/notices", response_class=HTMLResponse)
    async def notices(request: Request, session: Session = member):
        return await page(request, session)

    @r.post("/notices/{ad_id}", dependencies=[Depends(same_origin)], response_model=None)
    async def save(request: Request, ad_id: UUID, session: Session = member):
        assert session.org
        f = await form(request)
        values = {k[2:]: v for k, v in f.items() if k.startswith("v:")}
        locale = locale_of(request)
        try:
            async with request.app.state.db().connection() as conn:
                await boards.save(conn, session.org.id, session.user.id, ad_id, values)
        except boards.NotListedError:
            raise missing(request, "That board isn't one of yours.") from None
        except boards.TooLongError:
            error = t("At most {n} characters.", locale).format(n=boards.MAX)
            return await page(request, session, 400, error=error, typed=(ad_id, values))
        return RedirectResponse(f"/notices#b-{ad_id}", 303)

    return r
