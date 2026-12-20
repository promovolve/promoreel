"""The setup wizard at /start: the owner side's first steps, one at a time, in order."""

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from promoreel import install, screens, venues
from promoreel.pages import locale_of, render, require_owner
from promoreel.sessions import Session


async def page(
    request: Request, session: Session, status: int = 200, kind: str = "", **ctx: Any
) -> Response:
    """The current step. `kind`: "screen" or "web", picked at "where"; a step's refused form
    comes with its `error` and what was typed (`f`). A poll naming the step it shows gets 204.
    An org whose newest slot was rejected is told why, with a link to it."""
    assert session.org
    async with request.app.state.db().connection() as conn:
        setup = await screens.setup_of(conn, session.org.id)
        step = screens.step_of(setup, kind)
        if status == 200 and request.query_params.get("step") == step:
            return Response(status_code=204)
        if step == "venue":
            ctx["kinds"] = await venues.kind_names(conn, locale_of(request))
        elif step in ("approval", "pairing"):  # the slot its links open: an approved one first
            cur = await conn.execute(
                "select id from slots where org_id = %s and placement = 'screen'"
                " and status in ('pending', 'active') order by status = 'active' desc, created_at"
                " limit 1",
                (session.org.id,),
            )
            (ctx["slot_id"],) = await cur.fetchone()
            ctx["address"] = request.app.state.origin.split("://", 1)[-1] + "/screen"
        elif step == "done" and setup.paired:  # the slot whose Screens tab has the new screen
            cur = await conn.execute(
                "select s.slot_id from screens s join slots l on l.id = s.slot_id"
                " where l.org_id = %s and s.paired_at is not null order by s.paired_at desc"
                " limit 1",
                (session.org.id,),
            )
            (ctx["slot_id"],) = await cur.fetchone()
        elif step in ("where", "slot", "web"):  # sent back here by a rejection: say why
            cur = await conn.execute(
                "select id, status, reject_reason from slots where org_id = %s"
                " order by created_at desc limit 1",
                (session.org.id,),
            )
            row = await cur.fetchone()
            if row and row[1] == "rejected":
                ctx["rejected"] = row
    ctx.setdefault("f", {"capacity": "", "timezone": install.TIMEZONE})
    return render(
        request, "start.html", status, step=step, paired=setup.paired,
        prefectures=venues.PREFECTURES, **ctx,
    )  # fmt: skip


def router() -> APIRouter:
    r = APIRouter()

    @r.get("/start", response_class=HTMLResponse, response_model=None)
    async def start(request: Request, kind: str = "", session: Session = Depends(require_owner)):
        return await page(request, session, kind=kind)

    return r
