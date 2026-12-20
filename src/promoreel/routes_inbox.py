"""The owner's insertion orders: the inbox, each IO with its ads playing, accept or decline."""

import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg import AsyncConnection

from promoreel import accounts, ads, creatives, dayparts, deal, ios, payments, schedule
from promoreel.bookings import BookingError, merge_vars
from promoreel.i18n import TemplateError, t
from promoreel.ios import Io
from promoreel.media import Media
from promoreel.pages import (
    form,
    is_htmx,
    locale_of,
    missing,
    render,
    require_owner_admin,
    same_origin,
)
from promoreel.routes_ios import deal_args
from promoreel.sessions import Session

log = logging.getLogger(__name__)


async def review_args(
    request: Request, io: Io, error: str | None = None, f: dict[str, str] | None = None
) -> dict[str, Any]:
    """What the owner's deal page reads: the deal, its share, the days acceptance now
    would cut (`late`: the hours left), whether the advertiser schedules its own ads, the
    failed form."""
    now = request.app.state.now()
    late: dict[date, int] = {}
    async with request.app.state.db().connection() as conn:
        d = await deal.deal(conn, io, "owner", now)
        share = await ios.share(conn, io)
        scheduling = await schedule.allowed(conn, io.owner_org_id, io.advertiser_id)
        mine = await ads.org_ads(conn, io.advertiser_id) if d.own and d.schedules else []
        if io.status == "pending":
            for ln in d.lines:
                days = await dayparts.days(conn, ln.slot_id, ln.first_day, ln.last_day)
                for day, hours in deal.cut_days(ln, days, now).items():
                    late[day] = max(late.get(day, 0), hours)
    return {
        "error": error, "f": f or {}, "share": share, "late": sorted(late.items()),
        "scheduling": scheduling, "choices": [(vs[0].id, a.id, a.name) for a, vs in mine if vs],
        **deal_args(request, d, now),
    }  # fmt: skip


async def inbox_rows(conn: AsyncConnection, org_id: UUID, now: datetime) -> list[tuple[Any, ...]]:
    """The inbox's rows (io, advertiser, total, share, lines, due, state): pending first, the
    soonest deadline first; then the rest, newest first."""
    # ponytail: about 4 queries per IO, now on every open and decision; fine at tens of IOs.
    # Batch the queries or limit the history shown if an owner has hundreds.
    mine = [
        i
        for i in await ios.org_ios(conn, org_id)
        if i.owner_org_id == org_id and i.status != "draft"
    ]
    mine.sort(
        key=lambda i: (
            (0, i.expires_at.timestamp())
            if i.status == "pending" and i.expires_at
            else (1, -(i.sent_at or i.created_at).timestamp())
        )
    )
    rows: list[tuple[Any, ...]] = []
    for io in mine:
        lines = await ios.io_lines(conn, io.id)
        rows.append(
            (
                io,
                await accounts.org_name(conn, io.advertiser_id),
                sum(ln.amount for ln in lines),
                await ios.share(conn, io),
                lines,
                io.expires_at.astimezone(ZoneInfo(lines[0].timezone))
                if io.expires_at and lines
                else None,
                await deal.state_of(conn, io, now),
            )
        )
    return rows


def next_waiting(rows: list[tuple[Any, ...]], decided: Io) -> Io | None:
    """The waiting IO that follows `decided` by deadline (the inbox's order), else the first."""
    waiting = [r[0] for r in rows if r[0].status == "pending"]
    later = [
        w
        for w in waiting
        if w.expires_at and decided.expires_at and w.expires_at >= decided.expires_at
    ]
    return (later or waiting or [None])[0]


def router(media: Media) -> APIRouter:
    r = APIRouter()

    async def own_io(request: Request, session: Session, io_id: UUID) -> Io:
        assert session.org
        async with request.app.state.db().connection() as conn:
            io = await ios.get_io(conn, session.org.id, io_id)
        # an own draft has the org as its owner already; it isn't sent, so not in the inbox
        if io is None or io.owner_org_id != session.org.id or io.status == "draft":
            raise missing(request)
        return io

    async def line_of(request: Request, conn: AsyncConnection, io: Io, line_id: UUID) -> ios.Line:
        for ln in await ios.io_lines(conn, io.id):
            if ln.id == line_id:
                return ln
        raise missing(request)

    async def io_page(
        request: Request, io: Io, status: int = 200, error: str | None = None,
        f: dict[str, str] | None = None,
    ) -> HTMLResponse:  # fmt: skip
        """The deal page, owner view; while pending, the decision panel beside it. An htmx
        request gets the inbox list with this IO open instead."""
        if is_htmx(request):
            return await htmx_list(request, io, status, error, f)
        return render(request, "deal.html", status, **await review_args(request, io, error, f))

    def failed(request: Request, e: Exception) -> str:
        # ponytail: book's own messages are English-only; they shouldn't be reachable after accept
        return e.translated(locale_of(request)) if isinstance(e, TemplateError) else str(e)

    async def htmx_list(
        request: Request, io: Io | None, status: int = 200, error: str | None = None,
        f: dict[str, str] | None = None, after: Io | None = None,
    ) -> HTMLResponse:  # fmt: skip
        """The inbox list for an htmx request, `io` open while pending; `after`: that IO was just
        decided, so the next waiting one opens (or the list says nothing else is waiting)."""
        assert request.state.session.org
        org_id = request.state.session.org.id
        async with request.app.state.db().connection() as conn:
            if after:
                request.state.pending_ios = await ios.count_pending(conn, org_id)
            rows = await inbox_rows(conn, org_id, request.app.state.now())
        if after:
            io = next_waiting(rows, after)
        elif io and io.status != "pending":
            io = None  # a decided IO has nothing to open
        args = await review_args(request, io, error, f) if io else {}
        return render(
            request, "inbox.html", status, ios=rows, open=io.id if io else None,
            bare=True, nothing_else=bool(after) and not io, **args,
        )  # fmt: skip

    async def done(request: Request, io: Io) -> Response:
        """After a decision: the IO's page, or for htmx the list with the next waiting IO open."""
        if is_htmx(request):
            return await htmx_list(request, None, after=io)
        return RedirectResponse(f"/inbox/{io.id}", 303)

    @r.get("/inbox", response_class=HTMLResponse)
    async def inbox(request: Request, session: Session = Depends(require_owner_admin)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            rows = await inbox_rows(conn, session.org.id, request.app.state.now())
        return render(request, "inbox.html", ios=rows, open=None)

    @r.get("/inbox/{io_id}", response_class=HTMLResponse)
    async def show(request: Request, io_id: UUID, session: Session = Depends(require_owner_admin)):
        io = await own_io(request, session, io_id)
        if not is_htmx(request):
            return await io_page(request, io)
        return await htmx_list(request, io)

    @r.get("/inbox/{io_id}/lines/{line_id}/ad.json")
    async def ad_json(
        request: Request, io_id: UUID, line_id: UUID, version: UUID | None = None,
        session: Session = Depends(require_owner_admin),
    ):  # fmt: skip
        """The line's ad, or a `version` on its schedule, with the IO's values in it."""
        io = await own_io(request, session, io_id)
        async with request.app.state.db().connection() as conn:
            line = await line_of(request, conn, io, line_id)
            sha = line.creative
            if version:
                s = await schedule.load(conn, line, request.app.state.now())
                sha = next(
                    (a.creative for a in (s.ads if s else []) if a.version_id == version), None
                )
                if sha is None:
                    raise missing(request)
            assert sha  # only a draft's line has no ad
            c = await creatives.get_creative(conn, sha)
            vars = await ios.io_vars(conn, io)
        assert c
        values = {v.name: x for v in vars if (x := v.accepted or v.suggested)}
        body: dict[str, Any] = {
            "video": media.url(c.video_url),
            "adParameters": merge_vars(c.ad_parameters, values),
            "creative": media.absolute(c.creative),
        }
        if c.click_through:
            body["clickThrough"] = c.click_through
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @r.post("/inbox/{io_id}/accept", dependencies=[Depends(same_origin)], response_model=None)
    async def accept(
        request: Request, io_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        assert session.org
        io = await own_io(request, session, io_id)
        f = await form(request)
        f.setdefault("schedule", "")  # refused, the page shows the box as it was sent
        org = session.org.id

        async def run(conn: AsyncConnection) -> None:
            # form() drops blank fields, and a blank value must not fall back to the suggestion
            values = {v.name: f.get(f"var:{v.name}", "") for v in await ios.io_vars(conn, io)}
            await ios.accept(
                conn, org, io_id, values, at=request.app.state.now(),
                stripe=request.app.state.stripe,
            )  # fmt: skip
            if io.advertiser_id != io.owner_org_id:
                await schedule.allow(conn, io.owner_org_id, io.advertiser_id, bool(f["schedule"]))

        return await answer(request, session, io, f, run, "accepted", "capture")

    async def answer(
        request: Request, session: Session, io: Io, f: dict[str, str],
        run: Callable[[AsyncConnection], Awaitable[object]], settled: str, stripe_step: str,
    ) -> Response:  # fmt: skip
        """Accepting or declining: `run`, then the result. Refused, the IO is read again: one
        already `settled` (a double-click) lands on the result, else its page says why."""
        try:
            async with request.app.state.db().connection() as conn:
                await run(conn)
        except payments.StripeError as e:
            log.warning("stripe refused a %s: %s %s", stripe_step, type(e).__name__, e.request_id)
            io = await own_io(request, session, io.id)
            error = t("Couldn't reach Stripe. Try again.", locale_of(request))
            return await io_page(request, io, 502, error, f)
        except payments.PaymentsOff:
            io = await own_io(request, session, io.id)
            return await io_page(request, io, 400, t(ios.NO_PAYMENTS, locale_of(request)), f)
        except (ios.IoError, BookingError) as e:
            io = await own_io(request, session, io.id)
            if io.status == settled:
                return await done(request, io)
            return await io_page(request, io, 400, failed(request, e), f)
        return await done(request, io)

    @r.post("/inbox/{io_id}/schedule", dependencies=[Depends(same_origin)])
    async def scheduling(
        request: Request, io_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        """Lets the advertiser schedule its own ads (`on` = 1), or stops letting it."""
        io = await own_io(request, session, io_id)
        f = await form(request)
        if io.advertiser_id == io.owner_org_id or f.get("on") not in ("0", "1"):
            raise missing(request)
        async with request.app.state.db().connection() as conn:
            await schedule.allow(conn, io.owner_org_id, io.advertiser_id, f["on"] == "1")
        return RedirectResponse(f"/inbox/{io_id}", 303)

    @r.post("/inbox/{io_id}/lines/{line_id}/stop", dependencies=[Depends(same_origin)])
    async def stop(
        request: Request, io_id: UUID, line_id: UUID,
        session: Session = Depends(require_owner_admin),
    ):  # fmt: skip
        io = await own_io(request, session, io_id)
        try:
            ad_id = UUID((await form(request)).get("ad_id", ""))
        except ValueError:
            raise missing(request) from None
        async with request.app.state.db().connection() as conn:
            line = await line_of(request, conn, io, line_id)
            if line.booking_id is None:
                raise missing(request)
            await schedule.stop(conn, io.owner_org_id, line, ad_id, request.app.state.now())
        return RedirectResponse(f"/inbox/{io_id}", 303)

    @r.post("/inbox/{io_id}/decline", dependencies=[Depends(same_origin)], response_model=None)
    async def decline(
        request: Request, io_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        assert session.org
        io = await own_io(request, session, io_id)
        f, org = await form(request), session.org.id
        return await answer(
            request, session, io, f,
            lambda c: ios.decline(
                c, org, io_id, f.get("reason", ""), at=request.app.state.now(),
                stripe=request.app.state.stripe,
            ),
            "declined", "release",
        )  # fmt: skip

    return r
