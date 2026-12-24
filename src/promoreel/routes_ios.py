"""The advertiser's insertion orders: find slots, build an IO, send it, withdraw it."""

import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import date, datetime
from typing import Any, Literal, cast, get_args
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from psycopg import AsyncConnection

from promoreel import accounts, ads, coupon_fields, deal, ios, payments, schedule, settlement, venues
from promoreel.bookings import BookingError, Offer, today_in
from promoreel.dayparts import DaypartError, hours_text
from promoreel.i18n import TemplateError, t
from promoreel.ios import Io, IoError, Kind
from promoreel.pages import (
    form,
    locale_of,
    missing,
    render,
    require_advertiser,
    same_origin,
)
from promoreel.routes_reports import answer_rows, use_notes
from promoreel.schedule import ScheduleError
from promoreel.sites import shown_hosts
from promoreel.sessions import Session

log = logging.getLogger(__name__)
KINDS = get_args(Kind)
KINDS_BY_LENGTH: tuple[Kind, ...] = ("month", "week", "day")
# the Book page's campaign bar: kept in the address, carried by every Add
def deal_args(request: Request, d: deal.Deal, now: datetime) -> dict[str, Any]:
    """What deal.html reads beside the deal itself, on either side."""
    zone = d.lines[0].timezone
    return {
        "d": d, "now": now, "tz": ZoneInfo(zone), "zone": ZoneInfo, "today": today_in(zone, now),
        "answers": answer_rows(d.report), "notes": use_notes(d.report, locale_of(request)),
        "delivery_figure": deal.delivery_figure,
    }  # fmt: skip


def router() -> APIRouter:
    r = APIRouter()

    def say(request: Request, e: TemplateError) -> str:
        return e.translated(locale_of(request))

    def unreachable(request: Request) -> str:
        return t("Couldn't reach Stripe. Try again.", locale_of(request))

    async def own_io(request: Request, session: Session, io_id: UUID) -> Io:
        assert session.org
        async with request.app.state.db().connection() as conn:
            io = await ios.get_io(conn, session.org.id, io_id)
        if io is None or io.advertiser_id != session.org.id:
            raise missing(request)
        return io

    async def drafts(conn: Any, org_id: UUID) -> list[tuple[Io, list[ios.Line], str]]:
        """The advertiser's unsent IOs, one per owner, with their lines and the owner's name."""
        mine = [i for i in await ios.org_ios(conn, org_id)
                if i.advertiser_id == org_id and i.status == "draft"]  # fmt: skip
        return [
            (io, await ios.io_lines(conn, io.id), await accounts.org_name(conn, io.owner_org_id))
            for io in mine
        ]

    async def limited(
        request: Request, conn: Any, f: dict[str, str]
    ) -> tuple[venues.Venue | None, str, dict[str, UUID]]:
        """/book's `venue` or `slot` limit: the venue and its owner's name, and find_slots'
        limit. A bad or unknown venue is a 404."""
        venue = slot_id = None
        with suppress(ValueError):
            if f.get("venue"):
                venue = await venues.get(conn, UUID(f["venue"]))
            elif f.get("slot"):
                slot_id = UUID(f["slot"])
        if (f.get("venue") and not venue) or (f.get("slot") and not (venue or slot_id)):
            raise missing(request)
        if venue:
            return venue, await accounts.org_name(conn, venue.org_id), {"venue_id": venue.id}
        return None, "", {"slot_id": slot_id} if slot_id else {}

    def map_link(venue: venues.Venue | None) -> str | None:
        known = venue and venue.prefecture and venue.city
        return venues.map_link(venue.address) if venue and known else None

    async def place_page(
        request: Request, session: Session, f: dict[str, str], status: int = 200,
        error: str | None = None,
    ) -> HTMLResponse:  # fmt: skip
        """The booking table: a place, one slot or every place, by month, week or day. A bad
        `by` is the first of month, week and day with anything on sale, and a bad `from` the
        first period that can start."""
        assert session.org
        org, now = session.org.id, request.app.state.now()
        try:
            given = date.fromisoformat(f.get("from", ""))
        except ValueError:
            given = None
        if given and given.year > now.year + 5:  # no one books that far; columns would overflow
            given = None
        async with request.app.state.db().connection() as conn:
            venue, owner, limit = await limited(request, conn, f)
            asked = cast(Kind, f["by"]) if f.get("by") in KINDS else None
            by: Kind = asked or "month"
            rows = []
            order: tuple[Kind, ...] = (asked,) if asked else KINDS_BY_LENGTH
            for k in order:
                start = given or await ios.first_start(conn, org, k, now, **limit)
                if rows := await ios.periods(conn, org, k, start, now, **limit):
                    by = k
                    break
            else:  # nothing at any length: months, empty
                start = given or await ios.first_start(conn, org, by, now, **limit)
            unsent = await drafts(conn, org)
            kinds = await venues.kind_names(conn, locale_of(request))
            ids = {c.slot.id for row in rows for c in row if c}
            places = await venues.places(conn, ids)
            hosts = await shown_hosts(conn, ids)
        lines = [ln for _, ls, _ in unsent for ln in ls]
        taken = {
            (c.slot.id, c.daypart.id, c.quote.first) for row in rows for c in row
            if c and ios.covers(lines, c.slot.id, c.daypart.id, c.quote.first, c.quote.last)
        }  # fmt: skip
        here = {k: f[k] for k in ("venue", "slot") if f.get(k)}
        columns = ios.starts(by, start)
        return render(
            request, "place.html", status, error=error, venue=venue, owner=owner, kinds=kinds,
            rows=rows, places=places, hosts=hosts, here=here, by=by, columns=columns, taken=taken,
            spans=[(c, ios.last_day(by, c, 1)) for c in columns],
            drafts=unsent, hours_text=hours_text, link=map_link(venue),
        )  # fmt: skip

    async def deal_page(
        request: Request, io: Io, status: int = 200, error: str | None = None,
        kept: dict[str, Any] | None = None,
    ) -> HTMLResponse:  # fmt: skip
        """A sent IO, in any state after draft. `kept`: a refused schedule form, its line's
        message shown in the schedule."""
        now = request.app.state.now()
        async with request.app.state.db().connection() as conn:
            d = await deal.deal(conn, io, "advertiser", now)
            mine = await ads.org_ads(conn, io.advertiser_id) if d.schedules else []
        return render(
            request, "deal.html", status, error=error, kept=kept,
            choices=[(vs[0].id, a.id, a.name) for a, vs in mine if vs],
            withdrawable=ios.can_withdraw(
                io, d.vars, now, any(s in ("scheduled", "on_air") for s in d.states)
            ),
            **deal_args(request, d, now),
        )  # fmt: skip

    async def line_of(request: Request, conn: Any, io_id: UUID, line_id: UUID) -> ios.Line:
        for ln in await ios.io_lines(conn, io_id):
            if ln.id == line_id:
                return ln
        raise missing(request)

    async def io_page(
        request: Request, io: Io, status: int = 200, error: str | None = None,
        f: dict[str, str] | None = None, short: bool = False,
        tried: dict[str, str] | None = None,
    ) -> HTMLResponse:  # fmt: skip
        """A draft: its lines and the send form. `f`: a refused send form; `tried`: a refused
        coupon and survey form."""
        async with request.app.state.db().connection() as conn:
            lines = await ios.io_lines(conn, io.id)
            vars = await ios.io_vars(conn, io)
            card = await payments.card(conn, io.advertiser_id)
            owner = await accounts.org_name(conn, io.owner_org_id)
            mine = await ads.org_ads(conn, io.advertiser_id)
            offer, survey = await ios.extras(conn, io.id)
            asked = await coupon_fields.of_owner(conn, io.owner_org_id)
        return render(
            request, "io.html", status, io=io, lines=lines, vars=vars, error=error,
            offer=offer, survey=survey, tried=tried, asked=asked,
            total=sum(ln.amount for ln in lines), f=f or {}, short=short, card=card,
            owner=owner, back="/venues", missing=[ln for ln in lines if ln.version_id is None],
            choices=[(vs[0], a.name) for a, vs in mine if vs],
            videos={v.id: v.video_url for _, vs in mine for v in vs},
            place=(place := ios.default_name(lines)), io_name=f.get("name", "") if f else place,
        )  # fmt: skip

    @r.get("/book", response_class=HTMLResponse)
    async def book(request: Request, session: Session = Depends(require_advertiser)):
        return await place_page(request, session, dict(request.query_params))

    @r.post("/book/lines", dependencies=[Depends(same_origin)], response_model=None)
    async def add_line(request: Request, session: Session = Depends(require_advertiser)):
        """One period of one kind, from the table, then back to it. It has no ad yet: the
        draft asks for it."""
        assert session.org
        f = await form(request)
        locale = locale_of(request)
        try:
            if f.get("kind") not in KINDS:
                raise ValueError
            kind, first = cast(Kind, f["kind"]), date.fromisoformat(f.get("first", ""))
            slot_id, dp = UUID(f.get("slot_id", "")), UUID(f.get("daypart_id", ""))
        except ValueError:  # a bad id, kind or date
            why = t("That slot isn't for sale.", locale)
            return await place_page(request, session, f, 400, why)
        here = {k: f[k] for k in ("venue", "slot", "by", "from") if f.get(k)}
        try:
            async with request.app.state.db().connection() as conn:
                await ios.add_line(
                    conn, session.org.id, slot_id, None, kind, first, 1, None, False,
                    at=request.app.state.now(), daypart_id=dp, once=True,
                )  # fmt: skip
        except (IoError, BookingError, DaypartError) as e:
            why = say(request, e)
            if e.template == ios.FULL and kind == "month":  # its own words list every day
                why = t("That month was just taken. Pick another.", locale)
            return await place_page(request, session, f, 400, why)
        return RedirectResponse("/book?" + urlencode(here), 303)

    @r.get("/ios", response_class=HTMLResponse)
    async def list_ios(request: Request, session: Session = Depends(require_advertiser)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            mine = [
                i
                for i in await ios.org_ios(conn, session.org.id)
                if i.advertiser_id == session.org.id
            ]
            now = request.app.state.now()
            rows: list[tuple[Io, list[ios.Line], str, str, str, datetime | None, str | None]] = []
            for io in mine:
                lines = await ios.io_lines(conn, io.id)
                cur = await conn.execute(
                    "select video_url from creatives where sha256 = %s",
                    (lines[0].creative if lines else None,),
                )
                rows.append((
                    io, lines, ios.default_name(lines),
                    await accounts.org_name(conn, io.owner_org_id),
                    "draft" if io.status == "draft" else await deal.state_of(conn, io, now),
                    io.expires_at.astimezone(ZoneInfo(lines[0].timezone))
                    if io.expires_at and lines else None,
                    (await cur.fetchone() or [None])[0],
                ))  # fmt: skip
            stopped = await schedule.stopped(conn, session.org.id, now)
        return render(
            request, "ios.html", stopped=stopped,
            unsent=[x for x in rows if x[0].status == "draft"],
            sent=[x for x in rows if x[0].status != "draft"],
        )  # fmt: skip

    @r.get("/ios/{io_id}", response_class=HTMLResponse)
    async def show(request: Request, io_id: UUID, session: Session = Depends(require_advertiser)):
        io = await own_io(request, session, io_id)
        return await (io_page if io.status == "draft" else deal_page)(request, io)

    @r.post(
        "/ios/{io_id}/lines/{line_id}/remove",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def remove(
        request: Request,
        io_id: UUID,
        line_id: UUID,
        session: Session = Depends(require_advertiser),
    ):
        assert session.org
        await own_io(request, session, io_id)
        async with request.app.state.db().connection() as conn:
            await line_of(request, conn, io_id, line_id)
            await ios.remove_line(conn, session.org.id, line_id)
            left = await ios.get_io(conn, session.org.id, io_id)
        return RedirectResponse(f"/ios/{io_id}" if left else "/venues", 303)

    @r.post("/ios/{io_id}/delete", dependencies=[Depends(same_origin)], response_model=None)
    async def delete(
        request: Request, io_id: UUID, session: Session = Depends(require_advertiser)
    ):
        assert session.org
        await own_io(request, session, io_id)
        async with request.app.state.db().connection() as conn:
            await ios.delete_draft(conn, session.org.id, io_id)
        return RedirectResponse("/venues", 303)

    @r.post("/ios/{io_id}/ad", dependencies=[Depends(same_origin)], response_model=None)
    async def choose_ads(
        request: Request, io_id: UUID, session: Session = Depends(require_advertiser)
    ):
        """The draft's usual ad (`version_id`), on every line still without one."""
        assert session.org
        org, io, f = session.org.id, await own_io(request, session, io_id), await form(request)
        return await draft_act(
            request, io, lambda c: ios.set_ads(c, org, io_id, UUID(f.get("version_id", "")))
        )

    async def draft_act(
        request: Request, io: Io, run: Callable[[AsyncConnection], Awaitable[object]],
        tried: dict[str, str] | None = None,
    ) -> Response:  # fmt: skip
        """`run` on a draft, then its page. Refused: the page with why, or just the page once
        it was sent meanwhile; a version id that isn't one (ValueError) asks for one of theirs."""
        try:
            async with request.app.state.db().connection() as conn:
                await run(conn)
        except (IoError, BookingError) as e:
            if io.status != "draft":
                return RedirectResponse(f"/ios/{io.id}", 303)
            return await io_page(request, io, 400, say(request, e), tried=tried)
        except ValueError:
            why = t("Choose one of your ads.", locale_of(request))
            return await io_page(request, io, 400, why)
        return RedirectResponse(f"/ios/{io.id}", 303)

    @r.post("/ios/{io_id}/extras", dependencies=[Depends(same_origin)], response_model=None)
    async def set_extras(
        request: Request, io_id: UUID, session: Session = Depends(require_advertiser)
    ):
        """The draft's coupon (`title`, `code`, `days`) and `survey`, for every line that can
        take them."""
        assert session.org
        io, f = await own_io(request, session, io_id), await form(request)
        title, code = f.get("title", "").strip(), f.get("code", "").strip()
        try:
            days = int(f.get("days", "") or 14)
        except ValueError:
            days = 0
        given = {k[6:]: v for k, v in f.items() if k.startswith("field:")}
        offer = Offer(title, code or None, days) if title or code or any(given.values()) else None
        org, survey = session.org.id, "survey" in f
        return await draft_act(
            request, io, lambda c: ios.set_extras(c, org, io_id, offer, survey, given), tried=f
        )

    @r.post(
        "/ios/{io_id}/lines/{line_id}/ad",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def choose_ad(
        request: Request,
        io_id: UUID,
        line_id: UUID,
        session: Session = Depends(require_advertiser),
    ):
        """The ad a draft's line plays: `version_id`, one of the advertiser's own."""
        assert session.org
        org, io, f = session.org.id, await own_io(request, session, io_id), await form(request)

        async def run(conn: AsyncConnection) -> None:
            await line_of(request, conn, io_id, line_id)
            await ios.set_ad(conn, org, line_id, UUID(f.get("version_id", "")))

        return await draft_act(request, io, run)

    @r.post(
        "/ios/{io_id}/lines/{line_id}/{part}",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def plan(
        request: Request,
        io_id: UUID,
        line_id: UUID,
        part: Literal["week", "date"],
        session: Session = Depends(require_advertiser),
    ):
        """Adds one ad (`version_id`) to the set that takes turns every `weekday` (0 = Monday) or
        on one `day`, or takes it out if it is there; none empties that set."""
        assert session.org
        io, org, now = (
            await own_io(request, session, io_id),
            session.org.id,
            request.app.state.now(),
        )
        f = await form(request)

        def version(value: str) -> UUID:
            try:
                return UUID(value)
            except ValueError:
                raise ScheduleError("Choose one of your ads.") from None

        try:
            async with request.app.state.db().connection() as conn:
                line = await line_of(request, conn, io_id, line_id)
                v = f.get("version_id")
                try:
                    when = int(f["weekday"]) if part == "week" else date.fromisoformat(f["day"])
                except (KeyError, ValueError):
                    raise ScheduleError("Choose a day this IO still runs on.") from None
                await schedule.toggle(conn, org, line, when, version(v) if v else None, now)
        except (ScheduleError, BookingError) as e:
            kept = {**f, "line": str(line_id)}
            return await deal_page(request, io, 400, say(request, e), kept)
        return RedirectResponse(f"/ios/{io_id}", 303)

    @r.post("/ios/{io_id}/send", dependencies=[Depends(same_origin)], response_model=None)
    async def send(request: Request, io_id: UUID, session: Session = Depends(require_advertiser)):
        assert session.org
        io = await own_io(request, session, io_id)
        f = await form(request)
        try:
            async with request.app.state.db().connection() as conn:  # committed: the page shows it
                repriced = await ios.reprice(conn, session.org.id, io_id)
            if repriced:
                raise IoError(ios.REPRICED)
            async with request.app.state.db().connection() as conn:
                # form() drops blank fields, and a blank value is allowed at send
                values = {v.name: f.get(f"var:{v.name}", "") for v in await ios.io_vars(conn, io)}
                await ios.send(
                    conn, session.org.id, io_id, f.get("name", ""), f.get("reference", ""),
                    f.get("note", ""), values, at=request.app.state.now(),
                    stripe=request.app.state.stripe,
                )  # fmt: skip
        except IoError as e:
            io = await own_io(request, session, io_id)
            if io.status != "draft":  # sent meanwhile (a double-click): its page says how
                return RedirectResponse(f"/ios/{io_id}", 303)
            return await io_page(
                request, io, 400, say(request, e), f,
                short=e.template in (ios.NO_CARD, ios.DECLINED),
            )  # fmt: skip
        except payments.StripeError as e:
            log.warning("stripe refused a hold: %s %s", type(e).__name__, e.request_id)
            io = await own_io(request, session, io_id)
            return await io_page(request, io, 502, unreachable(request), f)
        return RedirectResponse(f"/ios/{io_id}", 303)

    @r.post("/ios/{io_id}/withdraw", dependencies=[Depends(same_origin)], response_model=None)
    async def withdraw(
        request: Request, io_id: UUID, session: Session = Depends(require_advertiser)
    ):
        assert session.org
        io = await own_io(request, session, io_id)
        try:
            async with request.app.state.db().connection() as conn:
                await ios.withdraw(
                    conn, session.org.id, io_id, at=request.app.state.now(),
                    stripe=request.app.state.stripe,
                )  # fmt: skip
        except payments.StripeError as e:
            log.warning("stripe refused a release: %s %s", type(e).__name__, e.request_id)
            io = await own_io(request, session, io_id)
            return await deal_page(request, io, 502, unreachable(request))
        except payments.PaymentsOff:
            io = await own_io(request, session, io_id)
            return await deal_page(request, io, 400, t(ios.NO_PAYMENTS, locale_of(request)))
        except IoError as e:
            io = await own_io(request, session, io_id)
            if io.status == "withdrawn":
                return RedirectResponse(f"/ios/{io_id}", 303)
            page = io_page if io.status == "draft" else deal_page
            return await page(request, io, 400, say(request, e))
        async with request.app.state.db().connection() as conn:
            await settlement.refund_owed(conn, request.app.state.stripe, io_id)
        return RedirectResponse(f"/ios/{io_id}", 303)

    return r
