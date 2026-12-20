"""What a campaign did: the advertiser's IO report and the owner's slot report, each with CSV."""

import re
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from promoreel import deal, install, ios, slots
from promoreel.money import plain
from promoreel.answers import K_ANONYMITY
from promoreel.i18n import t
from promoreel.ios import Io
from promoreel.pages import (
    missing,
    render,
    require_advertiser,
    require_owner,
)
from promoreel.reports import IoReport, LineReport, SlotReport, csv_bytes, io_report, slot_report
from promoreel.sessions import Session
from promoreel.slots import Slot


def _rate(n: int, seen: int) -> str:
    return f"{n / seen:.1%}" if seen else ""


def _ascii(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")


def csv_response(name: str, header: list[str], rows: list[list[Any]]) -> Response:
    return Response(
        csv_bytes(header, rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


LINE_HEAD = [
    "line", "slot", "first", "last", "days", "amount", "status", "views", "scans", "members",
    "coupons used", "till amount", "currency", "hours bought", "hours on air", "plays", "loops",
    "delivered %", "screens delivered", "2-second views", "impressions", "hours with traffic",
    "views outside bought hours",
]  # fmt: skip


def delivery_cells(r: LineReport) -> list[Any]:
    """A venue-screen line's days added up (delivery weighted by hours bought, the fewest screens
    delivering on any day), or a page line's traffic in its bought hours; blank otherwise."""
    if d := r.delivery:
        bought = sum(x.bought_s for x in d)
        pct = sum(x.delivered_pct * x.bought_s for x in d) // bought if bought else ""
        return [
            round(bought / 3600, 1), round(sum(x.on_air_s for x in d) / 3600, 1),
            sum(x.plays for x in d), sum(x.loops for x in d), pct,
            min(x.screens_delivered for x in d), "", "", "", "",
        ]  # fmt: skip
    if w := r.web:
        return [
            w.bought_hours, "", "", "", "", "", sum(h.views for h in w.hours),
            sum(h.impressions for h in w.hours), w.hours_with_traffic, w.outside_hours,
        ]  # fmt: skip
    return [""] * 10


def line_rows(rep: IoReport, states: list[str]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for r, state in zip(rep.lines, states, strict=True):
        s, a = r.scans, r.answers
        out.append([
            r.line.ad_name, r.slot_name, r.line.first_day, r.line.last_day, r.days, r.line.amount,
            state,
            a.views if a else "", s.scans if s else "", s.members if s else "",
            s.used if s else "", plain(s.amount) if s else "",
            install.CURRENCY if s and s.amount is not None else "", *delivery_cells(r),
        ])  # fmt: skip
    return out


def answer_rows(rep: IoReport) -> list[list[Any]]:
    """One row per choice; the rate is answers ÷ its ad's views, or ÷ its scans for a survey."""
    out: list[list[Any]] = []
    for r in rep.lines:
        if not (a := r.answers):
            continue
        for q in a.questions:
            for i, (text, k) in enumerate(q.choices):
                out.append([
                    q.ad or r.line.ad_name, q.text, text, k, _rate(k, q.seen),
                    q.used[i] if q.used else "",
                ])  # fmt: skip
    return out


def use_notes(rep: IoReport, locale: str) -> list[str]:
    notes: list[str] = []
    for r in rep.lines:
        if not (a := r.answers) or not a.questions:
            continue
        if a.final_day:
            msg = t(
                "Coupon use by choice shows from {day}, when no coupon can still be used", locale
            )
            note = msg.format(day=a.final_day)
        elif a.members and any(q.used is None for q in a.questions):
            note = t("Coupon use by choice shows from {k} coupon users per choice", locale).format(
                k=K_ANONYMITY
            )
        else:
            continue
        if note not in notes:
            notes.append(note)
    return notes


def router() -> APIRouter:
    r = APIRouter()

    async def own_io(request: Request, session: Session, io_id: UUID) -> tuple[Io, IoReport]:
        async with request.app.state.db().connection() as conn:
            io = await ios.get_io(conn, session.org.id, io_id) if session.org else None
            if io is None or session.org is None or io.advertiser_id != session.org.id:
                raise missing(request)
            return io, await io_report(conn, io, request.app.state.now())

    async def own_slot(
        request: Request, session: Session, slot_id: UUID
    ) -> tuple[Slot, SlotReport]:
        async with request.app.state.db().connection() as conn:
            slot = await slots.org_slot(conn, session.org.id, slot_id) if session.org else None
            if slot is None:
                raise missing(request)
            return slot, await slot_report(conn, slot, request.app.state.now())

    @r.get("/ios/{io_id}/report/lines.csv")
    async def lines_csv(
        request: Request, io_id: UUID, session: Session = Depends(require_advertiser)
    ):
        io, rep = await own_io(request, session, io_id)
        now = request.app.state.now()
        async with request.app.state.db().connection() as conn:
            states = [
                str(await deal.line_state_of(conn, r.line, now))
                if io.status == "accepted"
                else io.status
                for r in rep.lines
            ]
        rows = line_rows(rep, states)
        return csv_response(f"{io.number or io.id}-lines.csv", LINE_HEAD, rows)

    @r.get("/ios/{io_id}/report/answers.csv")
    async def answers_csv(
        request: Request, io_id: UUID, session: Session = Depends(require_advertiser)
    ):
        io, rep = await own_io(request, session, io_id)
        return csv_response(
            f"{io.number or io.id}-answers.csv",
            ["line", "question", "choice", "answers", "rate", "coupons used"],
            answer_rows(rep),
        )

    @r.get("/slots/{slot_id}/report", response_class=HTMLResponse)
    async def slot_page(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        slot, rep = await own_slot(request, session, slot_id)
        return render(
            request, "slot_report.html", slot=slot, rep=rep, admin=session.role == "admin"
        )

    @r.get("/slots/{slot_id}/report/bookings.csv")
    async def bookings_csv(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        slot, rep = await own_slot(request, session, slot_id)
        rows = [
            [b.io_number or "", b.advertiser or "", b.count.first, b.count.last, b.state or "",
             b.count.scans, b.count.members, b.count.used]
            for b in rep.bookings
        ]  # fmt: skip
        return csv_response(  # counts, never the till: that is the advertiser's
            f"slot-{_ascii(slot.name) or slot.id}-bookings.csv",
            ["IO", "advertiser", "first", "last", "status", "scans", "members", "coupons used"],
            rows,
        )

    @r.get("/slots/{slot_id}/report/days.csv")
    async def days_csv(request: Request, slot_id: UUID, session: Session = Depends(require_owner)):
        slot, rep = await own_slot(request, session, slot_id)
        rows = [
            [d.day, d.io_number, d.advertiser, d.amount, d.fee, d.share, d.status,
             "" if d.delivered_pct is None else d.delivered_pct,
             "yes" if d.under_review else "no"]
            for d in rep.days
        ]  # fmt: skip
        return csv_response(
            f"slot-{_ascii(slot.name) or slot.id}-days.csv",
            ["day", "IO", "advertiser", "amount", "fee", "your share", "status", "delivered %",
             "under review"],
            rows,
        )  # fmt: skip

    return r
