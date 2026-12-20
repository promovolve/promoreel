"""Settings → Sites: an owner's websites, proved by a file or a DNS record."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from promoreel import money, site_map, sites
from promoreel.i18n import TemplateError, t
from promoreel.pages import form, locale_of, render, require_owner_admin, same_origin
from promoreel.sessions import Session
from promoreel.site_check import check

FILE = "/.well-known/promoreel.txt"

SAID = {
    "foreign": "That file or record holds another site's value.",
    "missing": "Nothing found at {url} or {name}.",
    "unreachable": "Couldn't reach {host}. Try again in a while.",
}


def router() -> APIRouter:
    r = APIRouter()
    guard = Depends(require_owner_admin)
    ok = Depends(same_origin)

    async def page(
        request: Request, session: Session, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        assert session.org
        async with request.app.state.db().connection() as conn:
            mine = await sites.org_sites(conn, session.org.id)
        ctx.setdefault("failed", None)
        return render(request, "settings_sites.html", status, rows=mine, value=sites.VALUE,
                      file=FILE, is_test=sites.is_test,
                      local=money.local, **ctx)  # fmt: skip

    def back(host: str = "") -> RedirectResponse:
        return RedirectResponse("/settings/sites" + (f"#{host}" if host else ""), 303)

    async def refuse(
        request: Request, session: Session, e: TemplateError, site_id: UUID | None = None
    ) -> HTMLResponse:
        error = e.translated(locale_of(request))
        return await page(request, session, 400, error=error, failed=site_id)

    @r.get("/settings/sites", response_class=HTMLResponse)
    async def settings(request: Request, session: Session = guard):
        return await page(request, session)

    @r.post("/settings/sites", dependencies=[ok], response_model=None)
    async def add(request: Request, session: Session = guard):
        assert session.org
        host = (await form(request)).get("host", "")
        try:
            async with request.app.state.db().connection() as conn:
                site = await sites.add(
                    conn, session.org.id, host, session.user, request.app.state.now()
                )
        except sites.SiteError as e:
            return await refuse(request, session, e)
        return back(site.host)

    @r.post("/settings/sites/{site_id}/verify", dependencies=[ok], response_model=None)
    async def verify(request: Request, site_id: UUID, session: Session = guard):
        assert session.org
        db = request.app.state.db()
        async with db.connection() as conn:  # released before the check: it can take seconds
            found = next(
                (s for s in await sites.org_sites(conn, session.org.id) if s.id == site_id), None
            )
        if not found:
            return await refuse(request, session, sites.SiteError("No such site."))
        state = await check(found.host, found.token)
        if state != "present":
            text = t(SAID[state], locale_of(request)).format(
                url=f"https://{found.host}{FILE}", name=f"_promoreel.{found.host}", host=found.host
            )
            return await page(request, session, 400, error=text, failed=site_id)
        async with db.connection() as conn:
            async with conn.transaction():
                await sites.mark_verified(
                    conn, session.org.id, site_id, session.user, request.app.state.now()
                )
                cur = await conn.execute(
                    "select slot_id from slot_sites where site_id = %s", (site_id,)
                )
                slot_ids = [row[0] for row in await cur.fetchall()]
            await site_map.publish(request.app.state, conn, slot_ids)  # after the commit
        return back(found.host)

    @r.post("/settings/sites/{site_id}/delete", dependencies=[ok], response_model=None)
    async def remove(request: Request, site_id: UUID, session: Session = guard):
        assert session.org
        db = request.app.state.db()
        try:
            async with db.connection() as conn:
                async with conn.transaction():
                    slot_ids = await sites.delete(
                        conn, session.org.id, site_id, session.user, request.app.state.now()
                    )
                await site_map.publish(request.app.state, conn, slot_ids)
        except sites.SiteError as e:  # a slot on it has sales to come
            return await refuse(request, session, e, site_id)
        return back()

    return r
