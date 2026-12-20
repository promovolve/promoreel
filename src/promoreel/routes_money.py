"""The operator's money pages: under-delivered days and settings. An advertiser's wallet and an
owner's earnings, each its own org's."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from psycopg import AsyncConnection

from promoreel import closing, delivery, earnings, ios, market, payments, settlement, wallet
from promoreel.i18n import TemplateError, t
from promoreel.pages import (
    PageError, _no_access, form, locale_of, read_only_line, render,  # pyright: ignore[reportPrivateUsage]
    require_advertiser, require_operator, require_org_admin, require_owner, same_origin,
)  # fmt: skip
from promoreel.sessions import Session

log = logging.getLogger(__name__)
Work = Callable[[AsyncConnection], Awaitable[object]]
Page = Callable[[Request, int, str], Awaitable[HTMLResponse]]
BAD_SETTINGS = "Enter whole numbers for the fee and the deadline."
BAD_REFUND = "Enter a whole percentage."


async def op_counts(conn: AsyncConnection) -> int:
    """Days waiting for the operator's check: the nav badge."""
    return len(await delivery.review_days(conn))


def router() -> APIRouter:
    r = APIRouter(dependencies=[Depends(require_operator)])

    async def review_page(request: Request, status: int = 200, error: str = "") -> HTMLResponse:
        async with request.app.state.db().connection() as conn:
            review = await delivery.review_days(conn)
        shown = {
            (d.line_id, d.day): settlement.shares(d.amount, d.fee, d.refund_pct)[:2]
            for d in review
        }
        return render(request, "op_review.html", status, error=error, review=review, shown=shown)

    async def settings_page(request: Request, status: int = 200, error: str = "") -> HTMLResponse:
        async with request.app.state.db().connection() as conn:
            cfg = await market.settings(conn)
        return render(request, "op_settings.html", status, error=error, cfg=cfg)

    async def act(request: Request, work: Work, page: Page, to: str):
        """Run `work`, then back to `to`; a refusal shows on `page`."""
        try:
            async with request.app.state.db().connection() as conn:
                await work(conn)
        except (TemplateError, ValueError) as e:
            msg = e.translated(locale_of(request)) if isinstance(e, TemplateError) else str(e)
            return await page(request, 400, msg)
        return RedirectResponse(to, 303)

    def post(path: str):  # noqa: ANN202
        return r.post(path, dependencies=[Depends(same_origin)], response_model=None)

    @r.get("/op/money/review", response_class=HTMLResponse)
    async def money_review(request: Request):
        return await review_page(request)

    @r.get("/op/money/settings", response_class=HTMLResponse)
    async def money_settings(request: Request):
        return await settings_page(request)

    @post("/op/money/settings")
    async def settings(request: Request):
        f = await form(request)
        try:
            fee, deadline = int(f.get("fee_pct", "")), int(f.get("deadline_h", ""))
        except ValueError:
            return await settings_page(request, 400, t(BAD_SETTINGS, locale_of(request)))
        return await act(
            request, lambda c: market.set_settings(c, fee, deadline),
            settings_page, "/op/money/settings",
        )  # fmt: skip

    @post("/op/money/days/{line_id}/{day}")
    async def decide(
        request: Request, line_id: UUID, day: date, s: Session = Depends(require_operator)
    ):
        f = await form(request)
        try:
            pct = int(f.get("refund_pct", ""))
        except ValueError:
            return await review_page(request, 400, t(BAD_REFUND, locale_of(request)))
        try:
            done = await act(
                request,
                lambda c: settlement.decide_review(
                    c, line_id, day, refund_pct=pct, by=s.user, at=request.app.state.now(),
                    stripe=request.app.state.stripe,
                ),
                review_page,
                "/op/money/review",
            )  # fmt: skip
        except payments.PaymentsOff:
            return await review_page(request, 400, t(ios.NO_PAYMENTS, locale_of(request)))
        async with request.app.state.db().connection() as conn:
            await settlement.refund_owed(conn, request.app.state.stripe, line_id)
        return done

    return r


def member_router() -> APIRouter:
    """An advertiser's wallet and an owner's payable: each side sees only its own org."""
    r = APIRouter()

    @r.get("/wallet", response_class=HTMLResponse)
    async def wallet_page(request: Request, session: Session = Depends(require_advertiser)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            rows = await wallet.by_io(conn, session.org.id, request.app.state.now())
            card = await payments.card(conn, session.org.id)
        return render(
            request, "wallet.html", money=wallet.stages(rows), rows=rows,
            cards=request.app.state.stripe is not None, card=card,
        )  # fmt: skip

    async def stripe_admin(
        request: Request, side: Callable[[Request], Awaitable[Session]] = require_owner
    ) -> tuple[Session, payments.Stripe]:
        """An admin of the `side` (owner by default), on a Promoreel that uses Stripe. Advertisers'
        members see the card; only admins change it."""
        await require_org_admin(request)
        session = await side(request)
        stripe: payments.Stripe | None = request.app.state.stripe
        if stripe is None or session.org is None:
            raise HTTPException(404)
        return session, stripe

    def card_error(request: Request, status: int, line: str) -> PageError:
        loc = locale_of(request)
        return PageError(
            status, t("Card not saved", loc), t(line, loc), ("/wallet", t("Wallet", loc))
        )

    @r.post("/wallet/card", dependencies=[Depends(same_origin)], response_model=None)
    async def card_start(request: Request) -> RedirectResponse:
        """To Stripe's page, which saves the card; it comes back to GET /wallet/card."""
        session, stripe = await stripe_admin(request, require_advertiser)
        org = session.org
        assert org
        try:
            async with request.app.state.db().connection() as conn:
                customer = await payments.customer(conn, org.id)
                if customer is None:
                    made = await asyncio.to_thread(stripe.new_customer, org.id, org.name)
                    customer = await payments.add_customer(conn, org.id, made)
                page_id, url = await asyncio.to_thread(stripe.card_page, org.id, customer)
                await payments.sent_to(conn, org.id, page_id)
        except payments.StripeError as e:
            log.warning("stripe refused a card page: %s %s", type(e).__name__, e.request_id)
            raise card_error(request, 502, "Couldn't reach Stripe. Try again.") from None
        return RedirectResponse(url, status_code=303)

    @r.get("/wallet/card", response_model=None)
    async def card_done(request: Request, session_id: str = Query("", alias="session")):
        """Back from Stripe's page: the card is saved only when this is the page the advertiser was
        last sent to and Stripe says it saved a card there, for this advertiser."""
        session, stripe = await stripe_admin(request, require_advertiser)
        org = session.org
        assert org
        if session.read_only:  # a GET that saves: the write guard doesn't see it
            raise _no_access(request, read_only_line(session))
        async with request.app.state.db().connection() as conn:
            customer = await payments.customer(conn, org.id)
            if customer is None or not await payments.expected(conn, org.id, session_id):
                raise card_error(request, 400, "This card page has been used or isn't yours.")
            try:
                pm, card = await asyncio.to_thread(stripe.saved_card, session_id, org.id, customer)
            except payments.CardError:
                raise card_error(request, 400, "Stripe didn't save a card.") from None
            except payments.StripeError as e:
                log.warning("stripe refused a card check: %s %s", type(e).__name__, e.request_id)
                raise card_error(request, 502, "Couldn't reach Stripe. Try again.") from None
            if not await payments.save(conn, org.id, session_id, pm, card, session.user.id):
                raise card_error(request, 400, "This card page has been used or isn't yours.")
        return RedirectResponse("/wallet", status_code=303)

    @r.post("/wallet/card/remove", dependencies=[Depends(same_origin)], response_model=None)
    async def card_remove(request: Request) -> RedirectResponse:
        session, stripe = await stripe_admin(request, require_advertiser)
        assert session.org
        loc = locale_of(request)
        try:
            async with request.app.state.db().connection() as conn:
                await closing.remove_card(conn, session.org.id, stripe)
        except closing.CardInUseError as e:
            raise PageError(
                409, t("Card not removed", loc), t(str(e), loc), ("/wallet", t("Wallet", loc))
            ) from None
        except payments.StripeError as e:
            log.warning("stripe refused a card removal: %s %s", type(e).__name__, e.request_id)
            raise PageError(
                502, t("Card not removed", loc), t("Couldn't reach Stripe. Try again.", loc),
                ("/wallet", t("Wallet", loc)),
            ) from None  # fmt: skip
        return RedirectResponse("/wallet", status_code=303)

    @r.get("/payable", response_class=HTMLResponse)
    async def payable(request: Request, session: Session = Depends(require_owner)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            money = await earnings.stages(conn, session.org.id)
            acct = await payments.owner_account(conn, session.org.id)
            rows = await earnings.by_io(conn, session.org.id)
            payouts = await earnings.payouts(conn, session.org.id)
        return render(
            request,
            "payable.html",
            money=money,
            rows=rows,
            payouts=payouts,
            stripe=request.app.state.stripe is not None,
            account=acct,
        )

    def stripe_error(request: Request) -> PageError:
        loc = locale_of(request)
        return PageError(
            502, t("Stripe", loc), t("Couldn't reach Stripe. Try again.", loc),
            ("/payable", t("Earnings", loc)),
        )  # fmt: skip

    @r.post("/payable/stripe", dependencies=[Depends(same_origin)], response_model=None)
    async def stripe_start(request: Request) -> RedirectResponse:
        """To Stripe's onboarding page; the account is made once."""
        session, stripe = await stripe_admin(request)
        org = session.org
        assert org
        try:
            async with request.app.state.db().connection() as conn:
                found = await payments.owner_account(conn, org.id)
                if found is None:
                    made = await asyncio.to_thread(
                        stripe.new_account, org.id, org.name, session.user.email
                    )
                    account = await payments.add_account(conn, org.id, made)
                else:
                    account = found[0]
            url = await asyncio.to_thread(stripe.onboarding_link, account)
        except payments.StripeError as e:
            log.warning("stripe refused an account step: %s %s", type(e).__name__, e.request_id)
            raise stripe_error(request) from None
        return RedirectResponse(url, status_code=303)

    @r.get("/payable/stripe", response_model=None)
    async def stripe_back(request: Request) -> RedirectResponse:
        """Back from Stripe: what the account can do now."""
        session, stripe = await stripe_admin(request)
        org = session.org
        assert org
        try:
            async with request.app.state.db().connection() as conn:
                found = await payments.owner_account(conn, org.id)
                if found:
                    charges, payouts = await asyncio.to_thread(stripe.account_state, found[0])
                    await payments.set_state(conn, org.id, charges, payouts)
        except payments.StripeError as e:
            log.warning("stripe refused an account check: %s %s", type(e).__name__, e.request_id)
            raise stripe_error(request) from None
        return RedirectResponse("/payable", status_code=303)

    return r
