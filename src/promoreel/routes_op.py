"""The operator's organisation and slot lists (approve, or reject with a reason), the
operator's view of a deal, and the venue types owners pick from."""

from datetime import date
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from psycopg import AsyncConnection

from promoreel import (
    accounts,
    dayparts,
    deal,
    ios,
    messages,
    networks,
    payments,
    sessions,
    settlement,
    sites,
    slots,
    venues,
)  # fmt: skip
from promoreel.bookings import today_in
from promoreel.i18n import t
from promoreel.ios import Io
from promoreel import money
from promoreel.pages import (
    form,
    locale_of,
    missing,
    render,
    require_operator,
    same_origin,
)
from promoreel.routes_ios import deal_args
from promoreel.sessions import Session
from promoreel.venues import VenueError

BAD_CANCEL = "Enter a date and a whole percentage."
ALREADY = "This line is already cancelled from that day."


async def _line_of(conn: AsyncConnection, io_id: UUID, line_id: UUID) -> Any:
    """A line of this IO, by name: (slot, kind, IO number, advertiser, owner, own, first day)."""
    cur = await conn.execute(
        "select s.name, d.name, i.number, b.name, r.name, i.advertiser_id = i.owner_org_id, "
        "l.first_day from io_lines l join ios i on i.id = l.io_id "
        "join slots s on s.id = l.slot_id join dayparts d on d.id = l.daypart_id "
        "join orgs b on b.id = i.advertiser_id join orgs r on r.id = i.owner_org_id "
        "where l.id = %s and l.io_id = %s",
        (line_id, io_id),
    )
    return await cur.fetchone()


def _md(x: date, loc: str) -> str:
    return t("{m}/{d}", loc).format(m=x.month, d=x.day)


def router() -> APIRouter:
    r = APIRouter(dependencies=[Depends(require_operator)])

    @r.get("/op/bookings", response_class=HTMLResponse)
    async def bookings_list(request: Request):
        async with request.app.state.db().connection() as conn:
            running, ended, cancelled = await deal.deal_rows(conn, request.app.state.now())
        return render(
            request, "op_bookings.html", running=running, ended=ended, cancelled=cancelled
        )

    async def orgs_page(
        request: Request,
        status: int = 200,
        kept: dict[str, str] | None = None,
        **context: str,
    ) -> HTMLResponse:
        loc = locale_of(request)
        async with request.app.state.db().connection() as conn:
            orgs = await accounts.list_orgs(conn)
            info = await accounts.org_admins(conn)
            side_requests = await accounts.list_side_requests(conn)
            notices = await _notices(request, conn, loc)
            views = await sessions.recent_views(conn)
            activity = await accounts.org_activity(conn)
        return render(
            request,
            "op_orgs.html",
            status,
            orgs=orgs,
            views=views,
            activity=activity,
            info=info,
            side_requests=side_requests,
            notices=notices,
            kept=kept or {},
            **context,
        )

    async def _notices(
        request: Request, conn: AsyncConnection, loc: str, io_id: UUID | None = None
    ) -> list[str]:
        """The done notice, from the rows the query names by id, never its text."""
        lines: list[str] = []
        for item in request.query_params.get("done", "").split(",")[:50]:
            kind, _, raw = item.partition(":")
            try:
                id_ = UUID(raw)
            except ValueError:
                continue
            if kind in ("org", "back"):
                o = next((o for o in await accounts.list_orgs(conn) if o.id == id_), None)
                text = {
                    "active": "Reinstated {name}." if kind == "back" else "Approved {name}.",
                    "rejected": "Rejected {name} (reason: {reason}).",
                    "suspended": "Suspended {name} (reason: {reason}).",
                }.get(o.status if o else "")
                if o and text:
                    lines.append(t(text, loc).format(name=o.name, reason=o.reject_reason))
            elif kind == "slot":
                row = next((x for x in await slots.slots_for_review(conn) if x[0].id == id_), None)
                if row and row[0].status == "active":
                    lines.append(t("Approved {name}.", loc).format(name=row[0].name))
                elif row and row[0].status == "rejected":
                    lines.append(
                        t("Rejected {name} (reason: {reason}).", loc).format(
                            name=row[0].name, reason=row[0].reject_reason
                        )
                    )
            elif kind == "side" and (q := await accounts.side_request(conn, id_)):
                if q.status == "approved":
                    text = "Approved {name} as an advertiser." if q.side == "advertiser" else (
                        "Approved {name} as an owner."
                    )
                elif q.status == "rejected":
                    text = "Rejected {name}'s request (reason: {reason})."
                else:
                    continue
                lines.append(t(text, loc).format(name=q.org_name, reason=q.reject_reason))
            elif (
                kind == "line" and io_id
                and (row := await _line_of(conn, io_id, id_))
                and (c := await settlement.cancelled(conn, id_))
            ):  # fmt: skip
                slot, _, number, advertiser, owner, own, _ = row
                text = "Cancelled {slot} on {io} from {date}." if own else (
                    "Cancelled {slot} on {io} from {date}. "
                    "{back} back to {advertiser}, {amount} to {owner}."
                )
                lines.append(t(text, loc).format(
                    slot=slot, io=number, date=_md(c.first, loc), back=money.amount(c.sums.back),
                    advertiser=advertiser, amount=money.amount(c.sums.owner), owner=owner,
                ))  # fmt: skip
        return lines

    @r.get("/op/orgs", response_class=HTMLResponse)
    async def list_(request: Request):
        return await orgs_page(request)

    @r.post("/op/orgs/{org_id}/view", dependencies=[Depends(same_origin)], response_model=None)
    async def view(request: Request, org_id: UUID, session: Session = Depends(require_operator)):
        """View an active organisation's pages read-only, as its admin sees them; recorded."""
        async with request.app.state.db().connection() as conn:
            if not await sessions.start_view(conn, session.token, session.user, org_id):
                raise missing(request)
        return RedirectResponse("/", 303)  # its ホーム

    async def decided(
        request: Request, run: Callable[[AsyncConnection], Awaitable[object]],
        page: Callable[..., Awaitable[HTMLResponse]], done: str, kept: dict[str, str] | None,
    ) -> Response:  # fmt: skip
        """An approval or a refusal: `run`, then `done`; refused, `page` again with why and what
        was typed (`kept`)."""
        try:
            async with request.app.state.db().connection() as conn:
                await run(conn)
        except (accounts.AccountError, slots.SlotError) as e:
            return await page(request, 400, kept, error=t(str(e), locale_of(request)))
        return RedirectResponse(done, 303)

    @r.post("/op/orgs/{org_id}/approve", dependencies=[Depends(same_origin)], response_model=None)
    async def approve(
        request: Request, org_id: UUID, session: Session = Depends(require_operator)
    ):
        return await decided(
            request, lambda c: accounts.approve_org(c, org_id, by=session.user),
            orgs_page, f"/op/orgs?done=org:{org_id}", None,
        )

    @r.post("/op/orgs/{org_id}/reject", dependencies=[Depends(same_origin)], response_model=None)
    async def reject(request: Request, org_id: UUID, session: Session = Depends(require_operator)):
        reason = (await form(request)).get("reason", "")
        kept = {"id": str(org_id), "reason": reason}
        return await decided(
            request, lambda c: accounts.reject_org(c, org_id, by=session.user, reason=reason),
            orgs_page, f"/op/orgs?done=org:{org_id}", kept,
        )

    async def stop(request: Request, org_id: UUID, session: Session, reason: str | None):
        """Suspends (with `reason`) or reinstates an organisation."""
        try:
            async with request.app.state.db().connection() as conn:
                if reason is None:
                    await accounts.reinstate_org(conn, org_id, by=session.user)
                else:
                    await accounts.suspend_org(conn, org_id, by=session.user, reason=reason)
                    await messages.take_down(conn, org_id, request.app.state.now())
        except accounts.AccountError as e:
            return await orgs_page(request, 400, error=t(str(e), locale_of(request)))
        if reason is not None:  # its waiting IOs close now; one Stripe refuses, the sweep retries
            async with request.app.state.db().connection() as conn:
                await ios.close_stopped(conn, stripe=request.app.state.stripe)
        kind = "back" if reason is None else "org"  # reinstated, not approved
        return RedirectResponse(f"/op/orgs?done={kind}:{org_id}", 303)

    @r.post("/op/orgs/{org_id}/suspend", dependencies=[Depends(same_origin)], response_model=None)
    async def suspend(
        request: Request, org_id: UUID, session: Session = Depends(require_operator)
    ):
        return await stop(request, org_id, session, (await form(request)).get("reason", ""))

    @r.post(
        "/op/orgs/{org_id}/reinstate", dependencies=[Depends(same_origin)], response_model=None
    )
    async def reinstate(
        request: Request, org_id: UUID, session: Session = Depends(require_operator)
    ):
        return await stop(request, org_id, session, None)

    @r.post(
        "/op/side-requests/{request_id}/approve",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def approve_side(
        request: Request, request_id: UUID, session: Session = Depends(require_operator)
    ):
        return await decided(
            request, lambda c: accounts.approve_side(c, request_id, by=session.user),
            orgs_page, f"/op/orgs?done=side:{request_id}", None,
        )

    @r.post(
        "/op/side-requests/{request_id}/reject",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def reject_side(
        request: Request, request_id: UUID, session: Session = Depends(require_operator)
    ):
        reason = (await form(request)).get("reason", "")
        kept = {"id": str(request_id), "reason": reason}
        return await decided(
            request, lambda c: accounts.reject_side(c, request_id, by=session.user, reason=reason),
            orgs_page, f"/op/orgs?done=side:{request_id}", kept,
        )

    async def slots_page(
        request: Request,
        status: int = 200,
        kept: dict[str, str] | None = None,
        **context: str,
    ) -> HTMLResponse:
        loc = locale_of(request)
        async with request.app.state.db().connection() as conn:
            rows = await slots.slots_for_review(conn)
            kinds = {s.id: await dayparts.live(conn, s.id) for s, _ in rows}
            counts = await slots.screen_counts(conn, [s.id for s, _ in rows])
            changed = await networks.changes(conn)
            site_changes = await sites.changes(conn)
            notices = await _notices(request, conn, loc)
        return render(
            request,
            "op_slots.html",
            status,
            rows=rows,
            dayparts=kinds,
            screens=counts,
            changes=changed,
            site_changes=site_changes,
            notices=notices,
            kept=kept or {},
            **context,
        )

    @r.get("/op/slots", response_class=HTMLResponse)
    async def slots_list(request: Request):
        return await slots_page(request)

    @r.post(
        "/op/slots/{slot_id}/approve", dependencies=[Depends(same_origin)], response_model=None
    )
    async def approve_slot(request: Request, slot_id: UUID):
        return await decided(
            request, lambda c: slots.approve_slot(c, slot_id),
            slots_page, f"/op/slots?done=slot:{slot_id}", None,
        )

    @r.post("/op/slots/{slot_id}/reject", dependencies=[Depends(same_origin)], response_model=None)
    async def reject_slot(request: Request, slot_id: UUID):
        reason = (await form(request)).get("reason", "")
        kept = {"id": str(slot_id), "reason": reason}
        return await decided(
            request, lambda c: slots.reject_slot(c, slot_id, reason),
            slots_page, f"/op/slots?done=slot:{slot_id}", kept,
        )

    async def op_deal_page(
        request: Request, io: Io, status: int = 200, error: str | None = None,
        kept: dict[str, str] | None = None,
    ) -> HTMLResponse:  # fmt: skip
        """A sent IO as the operator sees it: both sides' figures, neither side's actions, and
        a cancel panel on each line still running (its last day today or later)."""
        now = request.app.state.now()
        async with request.app.state.db().connection() as conn:
            d = await deal.deal(conn, io, "operator", now)
            notices = await _notices(request, conn, locale_of(request), io.id)
        cancellable = {
            ln.id: day
            for ln, r in zip(d.lines, d.report.lines, strict=True)
            if io.status == "accepted" and not r.cancelled_from
            and ln.last_day >= (day := today_in(ln.timezone, now))
        }  # fmt: skip
        # a refusal on a line with no panel any more shows at the top
        kept = kept if kept and UUID(kept["line"]) in cancellable else {}
        return render(
            request, "deal.html", status, error=error, kept=kept, notices=notices,
            cancellable=cancellable, withdrawable=False, **deal_args(request, d, now),
        )  # fmt: skip

    async def op_io(request: Request, io_id: UUID) -> Io:
        async with request.app.state.db().connection() as conn:
            io = await ios.sent_io(conn, io_id)
        if io is None:
            raise missing(request)
        return io

    @r.get("/op/ios/{io_id}", response_class=HTMLResponse)
    async def op_deal(request: Request, io_id: UUID):
        return await op_deal_page(request, await op_io(request, io_id))

    async def cancel_input(
        request: Request, io_id: UUID, line_id: UUID
    ) -> tuple[Io, Any, dict[str, str], tuple[date, int] | None]:
        """The IO, its line, the posted cancel as kept for the panel, and its day and % (None
        when they don't parse)."""
        io = await op_io(request, io_id)
        f = await form(request)
        kept = {"line": str(line_id), **{k: f.get(k, "") for k in ("first", "pct", "reason")}}
        async with request.app.state.db().connection() as conn:
            line = await _line_of(conn, io_id, line_id)
        if line is None:
            raise missing(request)
        try:
            return io, line, kept, (date.fromisoformat(kept["first"]), int(kept["pct"]))
        except ValueError:
            return io, line, kept, None

    @r.post(
        "/op/ios/{io_id}/lines/{line_id}/cancel/confirm",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def cancel_confirm(
        request: Request, io_id: UUID, line_id: UUID, s: Session = Depends(require_operator)
    ):
        loc = locale_of(request)
        io, line, kept, got = await cancel_input(request, io_id, line_id)
        if got is None:
            return await op_deal_page(request, io, 400, t(BAD_CANCEL, loc), kept)
        first, pct = got
        async with request.app.state.db().connection() as conn:
            # a stale tab: the line was cancelled since its panel was drawn
            done = await settlement.cancelled(conn, line_id)
        if done:
            return await op_deal_page(request, io, 400, t(ALREADY, loc), kept)
        try:
            async with request.app.state.db().connection() as conn:
                # refuse exactly what 確定 would: run the cancel, then undo it (it only decides;
                # the refunds come after a commit, so none is made here)
                async with conn.transaction(force_rollback=True):
                    await settlement.cancel_from(
                        conn, line_id, first=first, pct=pct, reason=kept["reason"],
                        by=s.user, at=request.app.state.now(), stripe=request.app.state.stripe,
                    )  # fmt: skip
                sums = await settlement.cancel_preview(conn, line_id, first, pct)
        except settlement.SettlementError as e:
            return await op_deal_page(request, io, 400, e.translated(loc), kept)
        except payments.PaymentsOff:
            return await op_deal_page(request, io, 400, t(ios.NO_PAYMENTS, loc), kept)
        slot, kind, number, advertiser, owner, own, _ = line
        days = t("1 day", loc) if sums.days == 1 else t("{n} days", loc).format(n=sums.days)
        # an own line has no money days to count
        text = "Cancel {slot} · {kind} on {io} from {date}." if own else (
            "Cancel {slot} · {kind} on {io} from {date}: {days}."
        )
        sentence = t(text, loc).format(
            slot=slot, kind=kind, io=number, date=_md(first, loc), days=days
        )
        lines = [] if own else [
            t("{amount} back to {advertiser}", loc).format(
                amount=money.amount(sums.back), advertiser=advertiser
            ),
            t("{amount} to {owner}", loc).format(amount=money.amount(sums.owner), owner=owner),
            t("Fee {amount}", loc).format(amount=money.amount(sums.fee)),
        ]  # fmt: skip
        lines.append(t("Reason: {reason}", loc).format(reason=kept["reason"].strip()))
        return render(
            request, "op_confirm.html", title="Confirm the cancellation", sentence=sentence,
            fields=[(k, kept[k]) for k in ("first", "pct", "reason")],
            to=f"/op/ios/{io_id}/lines/{line_id}/cancel", lines=lines, back=f"/op/ios/{io_id}",
        )  # fmt: skip

    @r.post(
        "/op/ios/{io_id}/lines/{line_id}/cancel",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def cancel(
        request: Request, io_id: UUID, line_id: UUID, s: Session = Depends(require_operator)
    ):
        loc = locale_of(request)
        io, line, kept, got = await cancel_input(request, io_id, line_id)
        if got is None:
            return await op_deal_page(request, io, 400, t(BAD_CANCEL, loc), kept)
        first, pct = got
        error = None
        async with request.app.state.db().connection() as conn:
            c = await settlement.cancelled(conn, line_id)
            if c is None:
                try:
                    async with conn.transaction():
                        await settlement.cancel_from(
                            conn, line_id, first=first, pct=pct, reason=kept["reason"],
                            by=s.user, at=request.app.state.now(),
                            stripe=request.app.state.stripe,
                        )  # fmt: skip
                except settlement.SettlementError as e:
                    error = e.translated(loc)
                    c = await settlement.cancelled(conn, line_id)  # a concurrent post
                except payments.PaymentsOff:
                    return await op_deal_page(request, io, 400, t(ios.NO_PAYMENTS, loc), kept)
        if c is None and error is None:  # this post cancelled: refund what goes back
            async with request.app.state.db().connection() as conn:
                await settlement.refund_owed(conn, request.app.state.stripe, line_id)
        if c:
            # a second post of the same cancel lands on its done notice; a stale tab is refused
            error = None if c.first == max(first, line[6]) else t(ALREADY, loc)
        if error:
            return await op_deal_page(request, io, 400, error, kept)
        return RedirectResponse(f"/op/ios/{io_id}?done=line:{line_id}", 303)

    async def kinds_page(request: Request, status: int = 200, error: str = "") -> HTMLResponse:
        async with request.app.state.db().connection() as conn:
            kinds = await venues.venue_kinds(conn)
        return render(request, "op_venue_kinds.html", status, kinds=kinds, error=error)

    @r.get("/op/venue-kinds", response_class=HTMLResponse)
    async def venue_kinds(request: Request):
        return await kinds_page(request)

    async def change_kind(request: Request, kind_id: UUID | None) -> Any:
        f = await form(request)
        try:
            async with request.app.state.db().connection() as conn:
                if kind_id is None:
                    await venues.add_kind(conn, f.get("ja", ""), f.get("en", ""))
                else:
                    await venues.rename_kind(conn, kind_id, f.get("ja", ""), f.get("en", ""))
        except VenueError as e:
            return await kinds_page(request, 400, t(str(e), locale_of(request)))
        return RedirectResponse("/op/venue-kinds", 303)

    ok = [Depends(same_origin)]

    @r.post("/op/venue-kinds", dependencies=ok, response_model=None)
    async def add_kind(request: Request):
        return await change_kind(request, None)

    @r.post("/op/venue-kinds/{kind_id}", dependencies=ok, response_model=None)
    async def rename_kind(request: Request, kind_id: UUID):
        return await change_kind(request, kind_id)

    @r.post("/op/venue-kinds/{kind_id}/delete", dependencies=ok, response_model=None)
    async def delete_kind(request: Request, kind_id: UUID):
        async with request.app.state.db().connection() as conn:
            await venues.delete_kind(conn, kind_id)
        return RedirectResponse("/op/venue-kinds", 303)

    return r
