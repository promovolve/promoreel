"""An owner's slots: terms, the page snippet, and pairing its screens."""

import json
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg.errors
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from promoreel import (
    bookings,
    coupon_fields,
    dayparts,
    install,
    integrations,
    networks,
    news,
    playlist,
    routes_start,
    sales,
    screens,
    site_map,
    sites,
    slots,
    venues,
    widgets,
    routes_owner,
)
from promoreel.addresses import client_address
from promoreel.bookings import Offer
from promoreel.i18n import t
from promoreel.loop import most_ads
from promoreel.pages import (
    form,
    local,
    locale_of,
    missing,
    render,
    require_owner,
    require_owner_admin,
    same_origin,
)
from promoreel.pairing import TooMany
from promoreel.sessions import Session
from promoreel.screens import PAIRING_TTL
from promoreel.slots import Slot


class Claimed(NamedTuple):
    """A claimed code: the screen's name (empty for a new device) and the id it pairs as."""

    name: str
    screen_id: UUID


TOO_MANY = "Too many wrong codes. Try again in a few minutes."


def _fields(s: Slot) -> dict[str, Any]:
    return {"name": s.name, "timezone": s.timezone}


def router() -> APIRouter:
    r = APIRouter()

    async def own_slot(request: Request, session: Session, slot_id: UUID) -> Slot:
        assert session.org
        async with request.app.state.db().connection() as conn:
            slot = await slots.org_slot(conn, session.org.id, slot_id)
        if slot is None:
            raise missing(request)
        return slot

    async def slot_page(
        request: Request,
        slot: Slot,
        status: int = 200,
        fields: dict[str, Any] | None = None,
        tab: str = "sell",
        **ctx: Any,
    ) -> HTMLResponse:
        """One tab of the slot page; a page slot has no screens tab, so its errors show on 販売."""
        if tab == "screens" and slot.placement != "screen":
            tab = "sell"
        origin = request.app.state.origin
        now = request.app.state.now()
        today = bookings.today_in(slot.timezone, now)
        async with request.app.state.db().connection() as conn:
            if tab == "sell":
                kinds = await dayparts.live(conn, slot.id)
                ctx |= dict(
                    dayparts=kinds, byid={d.id: d for d in kinds}, today=today, now=now,
                    sold={d.id: await dayparts.sold_until(conn, d.id, today) for d in kinds},
                    week=await dayparts.week(conn, slot.id),
                    summary=await sales.summary(conn, slot.id, today),
                    rows=await sales.grid(conn, slot.id, today, 14),
                    runs=await sales.runs(conn, slot.id, today, today + timedelta(29)),
                    frozen=await dayparts.frozen_ahead(conn, slot.id, today),
                    hours_text=dayparts.hours_text,
                )  # fmt: skip
                if slot.org_id:  # what copying to the other slots would replace, and leave
                    ctx["replaced"], ctx["skipped"] = await dayparts.copy_plan(
                        conn, slot.org_id, slot.id
                    )
            elif tab == "own":
                named = await playlist.reels(conn, slot.id)
                ads = await playlist.addable(conn, slot.org_id) if slot.org_id else []
                tz = ZoneInfo(slot.timezone)  # the add list's dates, and the hour now
                local = now.astimezone(tz)
                ctx |= dict(
                    # the default reel (None) first, then the named ones, each with its items
                    reels=[(r, await playlist.items(conn, slot.id, r.id if r else None))
                           for r in [None, *named]],
                    ads=ads, rw=await playlist.reel_week(conn, slot.id),
                    widget_names=widgets.NAMES, offered=widgets.offered(),
                    placed=await screens.placed(conn, slot.id),
                    fed=bool(await slots.news_url(conn, slot.id)),
                    week=await dayparts.week(conn, slot.id),  # the kinds, striped under the reels
                    byid={d.id: d for d in await dayparts.live(conn, slot.id)},
                    hours_text=dayparts.hours_text, now_cell=(local.weekday(), local.hour), tz=tz,
                )  # fmt: skip
            elif tab == "settings":
                ctx["type_locked"] = await dayparts.placement_locked(conn, slot.id, today)
                ctx.setdefault("news_url", await slots.news_url(conn, slot.id))
                if slot.placement == "screen":
                    ctx["screens"] = await screens.slot_screens(conn, slot.id)
                    ctx["addresses"] = await networks.of_slot(conn, slot.id)
                else:
                    mine = await sites.org_sites(conn, slot.org_id) if slot.org_id else []
                    ticked = await sites.slot_site_ids(conn, slot.id)
                    ctx |= dict(
                        org_sites=mine, ticked=ticked, known={s.host for s in mine},
                        plays=any(
                            s.id in ticked and (s.verified_at or sites.is_test(s.host))
                            for s in mine
                        ),
                        refused=await sites.refused(conn, slot.id),
                        is_test=sites.is_test, origin_host=sites.origin_host,
                    )  # fmt: skip
            elif tab == "screens":
                typed = fields or {}  # a claim sent back with its error, or a code from /pair
                last = await screens.last_venue(conn, slot.org_id) if slot.org_id else None
                ctx |= dict(
                    places=await venues.org_venues(conn, slot.org_id) if slot.org_id else [],
                    place_in=typed.get("venue_id") or str(last or ""),
                    screens=await screens.slot_screens(conn, slot.id),
                    offline=await screens.offline_periods(conn, slot.id, now),
                    screen_url=f"{origin}/screen",
                    code_in=typed.get("code") or request.query_params.get("code", "")[:64],
                    name_in=typed.get("name", ""),
                )
        snippet = (
            f'<script type="module" src="{origin}/static/design/player.js"></script>\n'
            f'<cuelay-video slot="{origin}/slot/{slot.id}"></cuelay-video>'
        )
        name = "slot.html" if tab == "sell" else f"slot_{tab}.html"
        return render(
            request, name, status, slot=slot, f=fields or _fields(slot), tab=tab,
            snippet=snippet, **ctx,
        )  # fmt: skip

    async def list_page(
        request: Request, session: Session, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        assert session.org
        now = request.app.state.now()
        async with request.app.state.db().connection() as conn:
            mine = await slots.org_slots(conn, session.org.id)
            kinds = {s.id: await dayparts.live(conn, s.id) for s in mine}
            sold = {
                s.id: await sales.summary(conn, s.id, bookings.today_in(s.timezone, now))
                for s in mine
            }
            paired = {
                s.id: await screens.paired_count(conn, s.id)
                for s in mine
                if s.placement == "screen"
            }
            n = await screens.connected_count(conn, session.org.id)
        ctx.setdefault("f", {"capacity": 8, "timezone": install.TIMEZONE})
        return render(
            request, "slots.html", status, slots=mine, dayparts=kinds, sold=sold, paired=paired,
            n=n, **ctx,
        )  # fmt: skip

    @r.get("/slots", response_class=HTMLResponse)
    async def list_slots(request: Request, session: Session = Depends(require_owner)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            if not (await screens.setup_of(conn, session.org.id)).done:  # the wizard first
                raise HTTPException(303, headers={"Location": "/start"})
            n = str(await screens.connected_count(conn, session.org.id))
        if request.query_params.get("n") == n:
            return Response(status_code=204)  # the list a poll asks about hasn't changed
        q = request.query_params.get("find")
        if q is None:
            return await list_page(request, session)
        async with request.app.state.db().connection() as conn:
            found = await screens.find(conn, session.org.id, q)
        if len(found) == 1:
            id_, _, slot_id, _ = found[0]
            return RedirectResponse(f"/slots/{slot_id}/screens#screen-{id_}", 303)
        return await list_page(request, session, found=found, find=q)

    @r.get("/slots/loop", response_class=HTMLResponse, dependencies=[Depends(require_owner)])
    async def loop(request: Request):
        """The picker of a screen's advertisers and the owner's share, drawn again on a press."""
        q = request.query_params
        field = "capacity" if "capacity" in q else "positions"
        value, every = q.get(field, "")[:4], q.get("own_every", "")
        page = q.get("placement") == "page"  # it has no loop, so no share to keep
        every = int(every) if every in ("1", "2", "3", "4") and not page else 4
        note, top = "", most_ads(every)
        if value.isdecimal() and int(value) > top:
            value = str(top)
            note = t("At most {n} advertisers with yours this often.", locale_of(request))
            note = note.format(n=top)
        return render(request, "loop.html", field=field, value=value, every=every, note=note)

    @r.post("/slots", dependencies=[Depends(same_origin)], response_model=None)
    async def create(request: Request, session: Session = Depends(require_owner)):
        assert session.org
        fields = await form(request)
        try:
            terms = slots.parse_terms(fields)
            async with request.app.state.db().connection() as conn:
                if terms.placement == "screen" and not (
                    await venues.org_venues(conn, session.org.id)
                ):
                    raise slots.SlotError(screens.VENUE_FIRST)
                slot = await slots.create_org_slot(
                    conn, session.org, terms, t("All day", locale_of(request))
                )
        except slots.SlotError as e:
            error = e.translated(locale_of(request))
            if fields.get("next") == "/start":  # the setup wizard's step
                kind = "web" if fields.get("placement") == "page" else "screen"
                return await routes_start.page(request, session, 400, kind, error=error, f=fields)
            return await list_page(request, session, 400, error=error, f=fields)
        return RedirectResponse(local(fields.get("next", ""), f"/slots/{slot.id}"), 303)

    async def pair_form(
        request: Request,
        session: Session,
        fields: dict[str, str],
        status: int = 200,
        error: str | None = None,
        claim: tuple[str, str, str] | None = None,
    ) -> HTMLResponse:
        """The phone's one page: the org's screen slots that can still take a screen (approved
        or waiting for it), and its venues. `claim`: a claimed screen's state (waiting, paired
        or failed), the link that asks about it, and the slot it connected to."""
        assert session.org
        async with request.app.state.db().connection() as conn:
            mine = await slots.org_slots(conn, session.org.id)
            places = await venues.org_venues(conn, session.org.id)
        mine = [s for s in mine if s.placement == "screen" and s.status in ("pending", "active")]
        error = t(error, locale_of(request)) if error else None
        shown = screens.normalize_code(fields.get("code", ""))  # as the screen shows it
        if len(shown) == screens.CODE_LEN:
            shown = f"{shown[:4]}-{shown[4:]}"
        return render(
            request, "pair.html", status,
            slots=mine, places=places, fields=fields, error=error, claim=claim, shown=shown,
        )  # fmt: skip

    @r.get("/pair", response_class=HTMLResponse, response_model=None)
    async def pair_page(
        request: Request,
        code: str = "",
        screen: str = "",
        at: int = 0,
        poll: str = "",
        session: Session = Depends(require_owner),
    ) -> Response:
        """Where a phone lands from a screen's QR: the code, to pair it as a new screen; and,
        after the claim (`screen` the id it pairs as, `at` when), whether the screen connected.
        While it hasn't, a poll gets 204."""
        assert session.org
        claim = None
        if screen:
            link = "/pair?" + urlencode({"screen": screen, "at": at})
            got = None
            with suppress(ValueError):
                async with request.app.state.db().connection() as conn:
                    got = await screens.connected(conn, session.org.id, UUID(screen))
            late = request.app.state.now().timestamp() > at + PAIRING_TTL.total_seconds()
            state = "paired" if got else "failed" if late else "waiting"
            if poll and state == "waiting":
                return Response(status_code=204)
            claim = (state, link, got[1] if got else "")
        return await pair_form(request, session, {"code": code[:64]}, claim=claim)

    @r.get("/slots/{slot_id}", response_class=HTMLResponse)
    async def show(request: Request, slot_id: UUID, session: Session = Depends(require_owner)):
        q, locale = request.query_params, locale_of(request)
        notice = None
        if q.get("copied", "").isdecimal():  # back from a copy to the other slots
            notice = t("Copied to {n} slots.", locale).format(n=int(q["copied"]))
            if q.get("skipped", "").isdecimal() and int(q["skipped"]):
                left = "{n} slots were not copied: they have sales still to come."
                notice += "\n" + t(left, locale).format(n=int(q["skipped"]))
        return await slot_page(request, await own_slot(request, session, slot_id), notice=notice)

    async def count(request: Request, slot: Slot) -> int:
        async with request.app.state.db().connection() as conn:
            return await screens.paired_count(conn, slot.id)

    for tab in ("own", "screens", "settings"):

        @r.get(f"/slots/{{slot_id}}/{tab}", response_class=HTMLResponse, name=f"slot_{tab}")
        async def _(
            request: Request,
            slot_id: UUID,
            session: Session = Depends(require_owner),
            tab: str = tab,
        ):
            slot = await own_slot(request, session, slot_id)
            locale = locale_of(request)
            if tab == "screens" and slot.placement != "screen":
                raise missing(request)
            if tab == "screens" and request.query_params.get("n") == str(
                await count(request, slot)
            ):
                return Response(status_code=204)  # the list a poll asks about hasn't changed
            waiting = tab == "screens" and "waiting" in request.query_params
            return await slot_page(request, slot, tab=tab, waiting=waiting)

    @r.post("/slots/{slot_id}", dependencies=[Depends(same_origin)], response_model=None)
    async def update(request: Request, slot_id: UUID, session: Session = Depends(require_owner)):
        assert session.org
        slot = await own_slot(request, session, slot_id)
        fields = await form(request)
        try:
            name, timezone = slots.parse_place(fields)
            async with request.app.state.db().connection() as conn:
                await slots.update_slot(conn, session.org.id, slot_id, name, timezone)
        except slots.SlotError as e:
            error = t(str(e), locale_of(request))
            return await slot_page(request, slot, 400, fields, "settings", error=error)
        return RedirectResponse(f"/slots/{slot_id}/settings", 303)

    @r.post("/slots/{slot_id}/end", dependencies=[Depends(same_origin)], response_model=None)
    async def end(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        assert session.org
        slot = await own_slot(request, session, slot_id)
        try:
            async with request.app.state.db().connection() as conn:
                await slots.end_slot(conn, session.org.id, slot_id, request.app.state.now())
        except slots.SlotError as e:
            error = t(str(e), locale_of(request))
            return await slot_page(request, slot, 400, tab="settings", error=error)
        return RedirectResponse("/slots", 303)

    @r.post("/slots/{slot_id}/news", dependencies=[Depends(same_origin)], response_model=None)
    async def news_feed(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        """The feed for the slot's ニュース widget; empty clears it."""
        assert session.org
        slot = await own_slot(request, session, slot_id)
        url = (await form(request)).get("url", "").strip()
        try:
            checked = await news.check_url(url) if url else None
        except news.NewsError as e:
            error = t(str(e), locale_of(request))
            return await slot_page(request, slot, 400, tab="settings", error=error, news_url=url)
        async with request.app.state.db().connection() as conn:
            await slots.set_news_url(conn, session.org.id, slot_id, checked)
            await bookings.notify_slot(conn, slot_id)
        return RedirectResponse(f"/slots/{slot_id}/settings", 303)

    @r.post("/slots/{slot_id}/placement", dependencies=[Depends(same_origin)], response_model=None)
    async def placement(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        assert session.org
        slot = await own_slot(request, session, slot_id)
        value = (await form(request)).get("placement", "")
        try:
            async with request.app.state.db().connection() as conn:
                await dayparts.set_placement(conn, session.org.id, slot_id, value)
        except slots.SlotError as e:
            error = t(str(e), locale_of(request))
            return await slot_page(request, slot, 400, tab="settings", error=error)
        return RedirectResponse(f"/slots/{slot_id}/settings", 303)

    async def claim_code(
        request: Request,
        session: Session,
        slot: Slot,
        fields: dict[str, str],
        screen_id: UUID | None,
    ) -> tuple[int, str] | Claimed:
        """Claims the code a screen shows: for a new screen named now (`screen_id` None), or as a
        new device for one already listed; the screen then pairs by itself. The Screens tab's and
        /pair's one way: the screen's name and id, or the status and the message to show."""
        if slot.status == "rejected":
            return 400, "This slot was not approved."
        if slot.status == "ended":
            return 400, "This slot has ended."
        venue_id = None
        if screen_id is None:  # one of the org's venues, added in Settings
            with suppress(ValueError):
                venue_id = UUID(fields.get("venue_id", ""))
        try:
            async with request.app.state.db().connection() as conn:
                if screen_id and screen_id not in [
                    x[0] for x in await screens.slot_screens(conn, slot.id)
                ]:
                    raise missing(request)
                name = await screens.check_claim(
                    conn, slot.id, name=fields.get("name", ""), screen_id=screen_id,
                    venue_id=venue_id,
                )  # fmt: skip
            got = await request.app.state.pairings.claim(
                fields.get("code", ""), slot.id,
                client_address(request), f"user:{session.user.id}",  # wrong codes count for both
                name=name, screen_id=screen_id, venue_id=venue_id if name else None,
            )  # fmt: skip
        except screens.ScreenError as e:
            return 400, str(e)
        except TooMany:
            return 429, TOO_MANY
        except TimeoutError:  # ohra's AskTimeoutError is one: the page, not a bare 504
            return 503, "Something went wrong. Please try again."
        if got is None:
            return 400, screens.BAD_CODE
        return Claimed(name or "", got)

    async def claim_act(
        request: Request, session: Session, slot_id: UUID, screen_id: UUID | None
    ) -> Response:
        """The Screens tab's claim: back to the tab, waiting for the screen."""
        slot = await own_slot(request, session, slot_id)
        fields = await form(request)
        got = await claim_code(request, session, slot, fields, screen_id)
        if not isinstance(got, Claimed):
            error = t(got[1], locale_of(request))
            return await slot_page(request, slot, got[0], fields, "screens", error=error)
        return RedirectResponse(f"/slots/{slot_id}/screens?waiting=1", 303)

    @r.post("/pair", dependencies=[Depends(same_origin)], response_model=None)
    async def pair_claim(request: Request, session: Session = Depends(require_owner)) -> Response:
        """A phone pairs a new screen: the Screens tab's claim, answered on this page."""
        fields = await form(request)
        if not fields.get("slot_id"):  # "Choose…" sent by hand: the form again
            return await pair_form(request, session, fields, 400)
        try:
            slot_id = UUID(fields["slot_id"])
        except ValueError:
            raise missing(request) from None
        slot = await own_slot(request, session, slot_id)
        if slot.placement != "screen":
            raise missing(request)
        got = await claim_code(request, session, slot, fields, None)
        if not isinstance(got, Claimed):
            return await pair_form(request, session, fields, got[0], got[1])
        # to a page of its own: a reload or a second tap doesn't post the used code again
        at = int(request.app.state.now().timestamp())
        return RedirectResponse("/pair?" + urlencode({"screen": got.screen_id, "at": at}), 303)

    @r.post(
        "/slots/{slot_id}/screens/{screen_id}/venue",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def screen_venue(
        request: Request,
        slot_id: UUID,
        screen_id: UUID,
        session: Session = Depends(require_owner),
    ):
        """Moves a screen to another of the org's places."""
        assert session.org
        slot = await own_slot(request, session, slot_id)
        try:
            venue_id = UUID((await form(request)).get("venue_id", ""))
            async with request.app.state.db().connection() as conn:
                await screens.set_venue(conn, session.org.id, slot_id, screen_id, venue_id)
                await bookings.notify_slot(conn, slot_id)  # the messages at its new place
        except (ValueError, screens.ScreenError):  # a bad id, or not the org's place or screen
            error = t(venues.NO_VENUE, locale_of(request))
            return await slot_page(request, slot, 400, tab="screens", error=error)
        return RedirectResponse(f"/slots/{slot_id}/screens#screen-{screen_id}", 303)

    @r.post("/slots/{slot_id}/screens", dependencies=[Depends(same_origin)], response_model=None)
    async def claim_new(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        return await claim_act(request, session, slot_id, None)

    @r.post(
        "/slots/{slot_id}/screens/{screen_id}/device",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def claim_device(
        request: Request,
        slot_id: UUID,
        screen_id: UUID,
        session: Session = Depends(require_owner),
    ):
        return await claim_act(request, session, slot_id, screen_id)

    @r.post(
        "/slots/{slot_id}/screens/{screen_id}/remove",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def remove_screen(
        request: Request,
        slot_id: UUID,
        screen_id: UUID,
        session: Session = Depends(require_owner),
    ):
        slot = await own_slot(request, session, slot_id)
        async with request.app.state.db().connection() as conn:
            removed = await screens.remove(conn, slot.id, screen_id)
        if not removed:
            raise missing(request)
        return RedirectResponse(f"/slots/{slot_id}/screens", 303)

    async def sites_act(
        request: Request, session: Session, slot_id: UUID, act: Any
    ) -> Response:
        """A change to the slot's sites: `act(conn, slot)` (it opens its transactions), then the
        map on the same connection after the commit; a refusal shows in the Sites part."""
        slot = await own_slot(request, session, slot_id)
        if slot.placement != "page":
            raise missing(request)
        try:
            async with request.app.state.db().connection() as conn:
                await act(conn, slot)
                await site_map.publish(request.app.state, conn, [slot.id])
        except sites.SiteError as e:
            error = e.translated(locale_of(request))
            return await slot_page(request, slot, 400, tab="settings", sites_error=error)
        return RedirectResponse(f"/slots/{slot_id}/settings", 303)

    @r.post(
        "/slots/{slot_id}/sites", dependencies=[Depends(same_origin)], response_model=None
    )
    async def slot_sites(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        assert session.org
        body = (await request.body()).decode(errors="replace")
        raw = [v for k, v in parse_qsl(body) if k == "site"]

        async def act(conn: Any, slot: Slot) -> None:
            assert session.org
            try:
                ids = {UUID(v) for v in raw}
            except ValueError:
                raise sites.SiteError("No such site.") from None
            async with conn.transaction():
                await sites.set_slot_sites(
                    conn, session.org.id, slot.id, ids, session.user, request.app.state.now()
                )

        return await sites_act(request, session, slot_id, act)

    @r.post(
        "/slots/{slot_id}/sites/refused",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def refused_site(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner_admin)
    ):
        origin = (await form(request)).get("origin", "")
        host = ""

        async def act(conn: Any, slot: Slot) -> None:
            nonlocal host
            assert session.org
            now = request.app.state.now()
            async with conn.transaction():
                site = await sites.add(conn, session.org.id, origin, session.user, now)
            host = site.host
            async with conn.transaction():  # after add's log: no row lock in its transaction
                have = await sites.slot_site_ids(conn, slot.id)
                await sites.set_slot_sites(
                    conn, session.org.id, slot.id, have | {site.id}, session.user, now
                )

        res = await sites_act(request, session, slot_id, act)
        if res.status_code == 303 and not sites.is_test(host):
            where = f"/settings/sites#{host}"
            if request.headers.get("hx-request"):  # a followed 303 would be swapped, not shown
                return Response(status_code=200, headers={"HX-Redirect": where})
            res.headers["location"] = where
        return res

    def network_route(action: str) -> None:
        @r.post(
            "/slots/{slot_id}/screens/{screen_id}/networks"
            + ("/remove" if action == "remove" else ""),
            dependencies=[Depends(same_origin)],
            response_model=None,
            name=f"network_{action}",
        )
        async def _(
            request: Request,
            slot_id: UUID,
            screen_id: UUID,
            session: Session = Depends(require_owner_admin),
        ):
            slot = await own_slot(request, session, slot_id)
            network = (await form(request)).get("network", "")
            change = networks.add if action == "add" else networks.remove
            locale = locale_of(request)
            try:
                async with request.app.state.db().connection() as conn:
                    await change(
                        conn, slot.id, screen_id, network, session.user, datetime.now(UTC)
                    )
            except networks.NoScreenError as e:
                raise missing(request) from e
            except networks.NetworkError as e:
                error = e.translated(locale)
                return await slot_page(request, slot, 400, tab="settings", error=error)
            return RedirectResponse(f"/slots/{slot_id}/settings", 303)

    for action in ("add", "remove"):
        network_route(action)

    async def playlist_act(
        request: Request, slot_id: UUID, session: Session, act: Any
    ) -> RedirectResponse | HTMLResponse:
        """Runs act(conn, org_id, fields); a missing item is a 404, other errors re-render."""
        assert session.org
        slot = await own_slot(request, session, slot_id)
        fields = await form(request)
        locale = locale_of(request)
        try:
            async with request.app.state.db().connection() as conn:
                await act(conn, session.org.id, fields)
        except playlist.PlaylistError as e:
            if str(e) == "No such item.":
                raise missing(request) from e
            return await slot_page(request, slot, 400, tab="own", error=t(str(e), locale))
        return RedirectResponse(f"/slots/{slot_id}/own", 303)

    @r.post("/slots/{slot_id}/playlist", dependencies=[Depends(same_origin)], response_model=None)
    async def playlist_add(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
            widget = f.get("widget")
            try:
                ad_id = UUID(f.get("ad_id", "")) if not widget else None
            except ValueError:
                raise playlist.PlaylistError("Choose one of your videos.") from None
            try:
                reel_id = UUID(r) if (r := f.get("reel_id", "")) else None
            except ValueError:
                raise playlist.PlaylistError("No such reel.") from None
            if widget:
                await playlist.add_widget(conn, org_id, slot_id, widget, reel_id)
                return
            assert ad_id
            if f.get("everywhere") and reel_id is None:
                await playlist.add_everywhere(conn, org_id, ad_id)
            else:
                await playlist.add(conn, org_id, slot_id, ad_id, reel_id)

        return await playlist_act(request, slot_id, session, act)

    def item_route(action: str) -> None:
        @r.post(
            f"/slots/{{slot_id}}/playlist/{{item_id}}/{action}",
            dependencies=[Depends(same_origin)],
            response_model=None,
            name=f"playlist_{action}",
        )
        async def _(
            request: Request,
            slot_id: UUID,
            item_id: UUID,
            session: Session = Depends(require_owner),
        ):
            async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
                if action == "remove":
                    await playlist.remove(conn, org_id, item_id)
                    return
                try:  # the arrows' ±1, or how far a tile was dragged
                    by = int(f.get("by", ""))
                except ValueError:
                    raise playlist.PlaylistError("Move it by a number of places.") from None
                await playlist.move(conn, org_id, item_id, by)

            return await playlist_act(request, slot_id, session, act)

    for action in ("remove", "move"):
        item_route(action)

    @r.post("/slots/{slot_id}/reels", dependencies=[Depends(same_origin)], response_model=None)
    async def reel_add(request: Request, slot_id: UUID, session: Session = Depends(require_owner)):
        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
            await playlist.create_reel(conn, org_id, slot_id, *playlist.parse_reel(f))

        return await playlist_act(request, slot_id, session, act)

    @r.post(
        "/slots/{slot_id}/own/timetable", dependencies=[Depends(same_origin)], response_model=None
    )
    async def reel_timetable(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
            await playlist.save_reel_week(conn, org_id, slot_id, playlist.parse_reel_week(f))

        return await playlist_act(request, slot_id, session, act)

    @r.post(
        "/slots/{slot_id}/reels/{reel_id}/remove",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def reel_remove(
        request: Request,
        slot_id: UUID,
        reel_id: UUID,
        session: Session = Depends(require_owner),
    ):
        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
            await playlist.remove_reel(conn, org_id, reel_id)

        return await playlist_act(request, slot_id, session, act)

    async def daypart_act(
        request: Request, slot_id: UUID, session: Session, act: Any, keep: bool = False
    ) -> RedirectResponse | HTMLResponse:
        """Runs act(conn, org_id, fields); its error re-renders the slot page (with the new
        kind's form as typed, if `keep`), a text it returns is shown as a notice."""
        assert session.org
        slot = await own_slot(request, session, slot_id)
        fields = await form(request)
        try:
            async with request.app.state.db().connection() as conn:
                notice = await act(conn, session.org.id, fields)
        except dayparts.DaypartError as e:
            error = e.translated(locale_of(request))
            kf = fields if keep else None
            return await slot_page(request, slot, 400, error=error, kf=kf)
        where = f"/slots/{slot_id}"
        if notice:  # counts only, shown by the page it lands on
            where += "?" + urlencode(notice)
        return RedirectResponse(where, 303)

    @r.post("/slots/{slot_id}/dayparts", dependencies=[Depends(same_origin)], response_model=None)
    async def daypart_create(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
            await dayparts.create(conn, org_id, slot_id, dayparts.parse(f))

        return await daypart_act(request, slot_id, session, act, keep=True)

    def daypart_route(action: str) -> None:
        @r.post(
            f"/slots/{{slot_id}}/dayparts/{{dp_id}}{'' if action == 'edit' else '/' + action}",
            dependencies=[Depends(same_origin)],
            response_model=None,
            name=f"daypart_{action}",
        )
        async def _(
            request: Request,
            slot_id: UUID,
            dp_id: UUID,
            session: Session = Depends(require_owner),
        ):
            async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
                dp = await dayparts.get(conn, dp_id)
                if dp is None or dp.slot_id != slot_id:  # the org is checked by each function
                    raise dayparts.DaypartError("No such kind.")
                if action == "edit":
                    await dayparts.edit(conn, org_id, dp_id, dayparts.parse(f))
                elif action == "remove":
                    await dayparts.archive(conn, org_id, dp_id)
                else:
                    await dayparts.set_closed(conn, org_id, dp_id, action == "close")

            return await daypart_act(request, slot_id, session, act)

    for action in ("edit", "close", "reopen", "remove"):
        daypart_route(action)

    @r.post("/slots/{slot_id}/timetable", dependencies=[Depends(same_origin)], response_model=None)
    async def timetable(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):
        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> None:
            await dayparts.save_week(conn, org_id, slot_id, dayparts.parse_week(f))

        return await daypart_act(request, slot_id, session, act)

    @r.post(
        "/slots/{slot_id}/timetable/copy", dependencies=[Depends(same_origin)], response_model=None
    )
    async def timetable_copy(
        request: Request, slot_id: UUID, session: Session = Depends(require_owner)
    ):

        async def act(conn: Any, org_id: UUID, f: dict[str, str]) -> dict[str, int]:
            n, skipped = await dayparts.copy_to_all(conn, org_id, slot_id)
            return {"copied": n, "skipped": len(skipped)}

        return await daypart_act(request, slot_id, session, act)

    async def integration_page(
        request: Request, session: Session, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        assert session.org
        async with request.app.state.db().connection() as conn:
            integration = await integrations.org_integration(conn, session.org.id)
            held = await integrations.valid_coupons(conn, integration.id) if integration else 0
            fields = await coupon_fields.of_owner(conn, session.org.id)
        offer = Offer("10% off", "SAVE10", fields=[
            {"key": f.key, "name": f.name, "value": f.example} for f in fields
        ])  # fmt: skip
        ctx.setdefault("g", {})
        ctx.setdefault("f", {"scan_page": ""})
        resp = render(
            request, "integration.html", status, integration=integration, held=held,
            fields=fields, kinds=coupon_fields.KINDS,
            sample=json.dumps({"offer": offer.json()}, indent=2, ensure_ascii=False),
            api_base=f"{request.app.state.origin}{routes_owner.BASE}/", **ctx,
        )  # fmt: skip
        if ctx.get("key"):
            resp.headers["Cache-Control"] = "no-store"  # a key is shown once
        return resp

    guard = Depends(require_owner_admin)
    ok = Depends(same_origin)

    async def with_integration(
        request: Request, session: Session, act: Any, where: str = "error", **kept: Any
    ) -> Any:
        """Runs act(conn, integration) for the org's integration; its error re-renders the page."""
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                integration = await integrations.org_integration(conn, session.org.id)
                if integration is None:
                    raise integrations.IntegrationError("The integration is off.")
                return await act(conn, integration)
        except integrations.IntegrationError as e:
            error = t(str(e), locale_of(request))
            return await integration_page(request, session, 400, **{where: error}, **kept)

    @r.get("/settings/integration", response_class=HTMLResponse)
    async def integration(request: Request, session: Session = guard):
        return await integration_page(request, session)

    @r.post("/settings/integration", dependencies=[ok], response_model=None)
    async def turn_on(request: Request, session: Session = guard):
        assert session.org
        fields = await form(request)
        error, key = "", ""
        try:
            async with request.app.state.db().connection() as conn:
                _, key = await integrations.turn_on_integration(
                    conn,
                    session.org,
                    fields.get("scan_page", "").strip(),
                )
        except integrations.IntegrationError as e:
            error = t(str(e), locale_of(request))
        except psycopg.errors.UniqueViolation:  # two admins at once; caught outside the block
            error = t("The integration is already on.", locale_of(request))
        if error:
            return await integration_page(request, session, 400, error=error, f=fields)
        return await integration_page(request, session, key=key)

    @r.post("/settings/integration/off", dependencies=[ok], response_model=None)
    async def turn_off(request: Request, session: Session = guard):
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                await integrations.turn_off_integration(conn, session.org, request.app.state.now())
        except integrations.IntegrationError as e:
            error = t(str(e), locale_of(request))
            return await integration_page(request, session, 400, error=error)
        return RedirectResponse("/settings/integration", 303)

    @r.post("/settings/integration/scan-page", dependencies=[ok], response_model=None)
    async def scan_page(request: Request, session: Session = guard):
        page = (await form(request)).get("scan_page", "").strip()

        async def act(conn: Any, integration: Any) -> RedirectResponse:
            await integrations.set_scan_page(conn, integration.id, page)
            return RedirectResponse("/settings/integration", 303)

        return await with_integration(request, session, act)

    @r.post("/settings/integration/key", dependencies=[ok], response_model=None)
    async def rotate(request: Request, session: Session = guard):
        async def act(conn: Any, integration: Any) -> str:
            return await integrations.rotate_key(conn, integration.id)

        key = await with_integration(request, session, act)
        if isinstance(key, str):  # else the error page; render after the commit
            return await integration_page(request, session, key=key)
        return key

    @r.post("/settings/integration/fields", dependencies=[ok], response_model=None)
    async def add_field(request: Request, session: Session = guard):
        """A coupon field this owner's till needs: `name`, `key`, `kind`, `digits`, `required`."""
        f = await form(request)
        kind, digits = f.get("kind", ""), f.get("digits", "")
        n = int(digits) if kind == "digits" and re.fullmatch("[0-9]{1,2}", digits) else None
        name, key = f.get("name", "").strip(), f.get("key", "").strip()
        new = coupon_fields.Field(key, name, kind, n, "required" in f)

        async def act(conn: Any, integration: Any) -> RedirectResponse:
            await coupon_fields.add(conn, integration.id, new)
            return RedirectResponse("/settings/integration", 303)

        return await with_integration(request, session, act, "field_error", g=f)

    @r.post("/settings/integration/fields/{key}/remove", dependencies=[ok], response_model=None)
    async def remove_field(request: Request, key: str, session: Session = guard):
        async def act(conn: Any, integration: Any) -> RedirectResponse:
            await coupon_fields.remove(conn, integration.id, key)
            return RedirectResponse("/settings/integration", 303)

        return await with_integration(request, session, act)

    @r.post("/settings/integration/old-key/stop", dependencies=[ok], response_model=None)
    async def stop_old_key(request: Request, session: Session = guard):
        async def act(conn: Any, integration: Any) -> RedirectResponse:
            await integrations.stop_old_key(conn, integration.id)
            return RedirectResponse("/settings/integration", 303)

        return await with_integration(request, session, act)

    return r
