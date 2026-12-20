"""Stripe, and the only file that talks to it. An advertiser saves its card on Stripe's own page
(Checkout, setup mode): the card's number never reaches Promoreel, which keeps Stripe's ids and
what it shows (the card's brand and last 4 digits).

Each operator runs its own Stripe account: PROMOREEL_STRIPE_SECRET_KEY, a restricted key (rk_) with
only what this file uses is best. Unset, there are no cards."""

import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from stripe import CardError as StripeCardError
from stripe import InvalidRequestError, StripeClient, StripeError

from promoreel import install

__all__ = ["StripeError"]  # Stripe unreachable or refusing: the routes show it, nothing is saved

KEY_VAR = "PROMOREEL_STRIPE_SECRET_KEY"
_SESSION = re.compile(r"cs_(test|live)_[A-Za-z0-9]{1,200}")


class CardError(Exception):
    """Nothing was saved: the return didn't match the page this advertiser was sent to, or Stripe
    didn't save a card."""


class Declined(Exception):  # noqa: N818
    """Stripe refused the card (or wants the cardholder present): nothing is held."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PaymentsOff(Exception):  # noqa: N818
    """An IO holds money on a card, and this Promoreel has no Stripe key to release it."""


@dataclass(frozen=True)
class Card:
    brand: str  # "visa", "jcb", …
    last4: str


@dataclass(frozen=True)
class Stripe:
    client: Any  # a stripe.StripeClient; a stub in tests
    origin: str  # where Stripe sends the advertiser back

    def new_customer(self, org_id: UUID, name: str) -> str:
        c = self.client.v1.customers.create(
            {"name": name, "metadata": {"promoreel_org": str(org_id)}},
            {"idempotency_key": f"promoreel-customer-{org_id}"},  # a double press makes one
        )
        return str(c.id)

    def card_page(self, org_id: UUID, customer: str) -> tuple[str, str]:
        """A Stripe page that saves a card to `customer`: its id and URL. It lapses in 30
        minutes (Stripe's shortest)."""
        s = self.client.v1.checkout.sessions.create(
            {
                "mode": "setup",
                "currency": install.CURRENCY.lower(),
                "customer": customer,
                "client_reference_id": str(org_id),
                "success_url": f"{self.origin}/wallet/card?session={{CHECKOUT_SESSION_ID}}",
                "cancel_url": f"{self.origin}/wallet",
                "expires_at": int(time.time()) + 30 * 60,
            }
        )
        return str(s.id), str(s.url)

    def saved_card(self, session_id: str, org_id: UUID, customer: str) -> tuple[str, Card]:
        """The card the page saved (its payment method id), once Stripe confirms the page was this
        advertiser's, for this customer, and finished; else CardError."""
        s = self.client.v1.checkout.sessions.retrieve(
            session_id, {"expand": ["setup_intent.payment_method"]}
        )
        si = s.setup_intent
        if (
            s.mode != "setup"
            or s.status != "complete"
            or s.customer != customer
            or s.client_reference_id != str(org_id)
            or si is None
            or si.status != "succeeded"
            or si.payment_method is None
            or si.payment_method.type != "card"
        ):
            raise CardError(session_id)
        pm = si.payment_method
        return str(pm.id), Card(str(pm.card.brand), str(pm.card.last4))

    def new_account(self, org_id: UUID, name: str, email: str) -> str:
        """An owner's own Stripe account (it is the seller), in the platform's country."""
        country = self.client.v1.accounts.retrieve_current().country
        a = self.client.v2.core.accounts.create(
            {
                "contact_email": email,
                "display_name": name,
                "dashboard": "full",
                "defaults": {
                    "currency": install.CURRENCY.lower(),
                    "responsibilities": {"fees_collector": "stripe", "losses_collector": "stripe"},
                },
                "configuration": {
                    "merchant": {"capabilities": {"card_payments": {"requested": True}}}
                },
                "identity": {"country": str(country).lower()},
            },
            {"idempotency_key": f"promoreel-account-{org_id}"},
        )
        self.manual_payouts(org_id, a.id)
        return str(a.id)

    def manual_payouts(self, org_id: UUID, account: str) -> None:
        """Only Promoreel pays the account out (`settlement.pay_out`), keeping back what may go
        back to advertisers. Set before the onboarding link, after which Stripe may refuse it."""
        self.client.v1.accounts.update(
            account,
            {"settings": {"payouts": {"schedule": {"interval": "manual"}}}},
            {"idempotency_key": f"promoreel-account-{org_id}-manual"},
        )

    def automatic_payouts(self, org_id: UUID, account: str) -> None:
        """Stripe pays the account out on its own again: Promoreel stops (a closed owner)."""
        self.client.v1.accounts.update(
            account,
            {"settings": {"payouts": {"schedule": {"interval": "daily"}}}},
            {"idempotency_key": f"promoreel-account-{org_id}-automatic"},
        )

    def forget_card(self, payment_method: str) -> None:
        """The advertiser's saved card is detached: by this call, or already (a close that detached
        it and then rolled back)."""
        try:
            self.client.v1.payment_methods.detach(payment_method)
        except InvalidRequestError:
            if self.client.v1.payment_methods.retrieve(payment_method).customer is not None:
                raise

    def attach_test_card(self, org_id: UUID, customer: str) -> tuple[str, Card]:
        """The demo's advertiser: Stripe's test visa attached to `customer` (sandbox keys only)."""
        pm = self.client.v1.payment_methods.attach(
            "pm_card_visa",
            {"customer": customer},
            {"idempotency_key": f"promoreel-customer-{org_id}-demo-card"},
        )
        return str(pm.id), Card(str(pm.card.brand), str(pm.card.last4))

    def onboarding_link(self, account: str) -> str:
        """Stripe's page where the owner gives its details; it comes back to /payable/stripe."""
        link = self.client.v2.core.account_links.create(
            {
                "account": account,
                "use_case": {
                    "type": "account_onboarding",
                    "account_onboarding": {
                        "return_url": f"{self.origin}/payable/stripe",
                        "refresh_url": f"{self.origin}/payable",
                    },
                },
            }
        )
        return str(link.url)

    def hold(self, io_id: UUID, customer: str, card: str, account: str, amount: int) -> str:
        """`amount` held on the advertiser's card, on the owner's account (it is the seller): the
        card is cloned there and charged with manual capture. Its PaymentIntent's id; Declined if
        the card is refused. The keys name the card (and the hold its amount), so a changed card
        or total is a fresh attempt."""
        key = f"promoreel-io-{io_id}-{card}-{amount}"
        try:
            pm = self.client.v1.payment_methods.create(
                {"customer": customer, "payment_method": card},
                {"stripe_account": account, "idempotency_key": f"{key}-clone"},
            )
            pi = self.client.v1.payment_intents.create(
                {
                    "amount": amount,
                    "currency": install.CURRENCY.lower(),
                    "payment_method": pm.id,
                    "capture_method": "manual",
                    "confirm": True,
                    "off_session": True,
                    "automatic_payment_methods": {"enabled": True, "allow_redirects": "never"},
                    "metadata": {"promoreel_io": str(io_id)},
                },
                {"stripe_account": account, "idempotency_key": f"{key}-hold"},
            )
        except StripeCardError as e:
            raise Declined(e.code or "") from None
        return str(pi.id)

    def cancel(self, io_id: UUID, account: str, intent: str) -> None:
        """The hold released: by this call, or already (Stripe lets an uncaptured one lapse after
        about 7 days, and the owner can cancel it on its dashboard)."""
        try:
            self.client.v1.payment_intents.cancel(
                intent,
                {},
                {"stripe_account": account, "idempotency_key": f"promoreel-io-{io_id}-cancel"},
            )
        except InvalidRequestError as e:
            if e.code != "payment_intent_unexpected_state":
                raise
            pi = e.error and e.error.payment_intent
            if pi is None:
                pi = self.client.v1.payment_intents.retrieve(
                    intent, {}, {"stripe_account": account}
                )
            if pi.status != "canceled":
                raise

    def capture(self, io_id: UUID, account: str, intent: str, fee: int) -> str | None:
        """The hold charged, `fee` of it to the operator: the fee's id, None when `fee` is 0.
        A capture that already went through (its reply lost, the key since expired) counts."""
        opts = {"stripe_account": account, "idempotency_key": f"promoreel-io-{io_id}-capture"}
        params: dict[str, Any] = {"expand": ["latest_charge"]}
        if fee:
            params["application_fee_amount"] = fee
        try:
            pi = self.client.v1.payment_intents.capture(intent, params, opts)
        except InvalidRequestError as e:
            if e.code != "payment_intent_unexpected_state":
                raise
            pi = self.client.v1.payment_intents.retrieve(
                intent, {"expand": ["latest_charge"]}, {"stripe_account": account}
            )
            if pi.status != "succeeded":
                raise
        return pi.latest_charge.application_fee and str(pi.latest_charge.application_fee)

    def refund_charge(self, line_id: UUID, day: date, account: str, intent: str, back: int) -> str:
        """`back` of the charge refunded for a day that goes back to the advertiser: the refund's
        id."""
        r = self.client.v1.refunds.create(
            {
                "payment_intent": intent,
                "amount": back,
                "metadata": {"promoreel_line": str(line_id), "promoreel_day": day.isoformat()},
            },
            {
                "stripe_account": account,
                "idempotency_key": f"promoreel-day-{line_id}-{day}-refund",
            },
        )
        return str(r.id)

    def refund_fee(self, line_id: UUID, day: date, fee_id: str, fee_back: int) -> str:
        """`fee_back` of the operator's fee refunded, on the platform where the fee is: its id."""
        r = self.client.v1.application_fees.refunds.create(
            fee_id, {"amount": fee_back}, {"idempotency_key": f"promoreel-day-{line_id}-{day}-fee"}
        )
        return str(r.id)

    def available(self, account: str) -> int:
        """The account's available balance (the installation's currency): what can be paid out."""
        b = self.client.v1.balance.retrieve({}, {"stripe_account": account})
        here = install.CURRENCY.lower()
        return sum(int(a.amount) for a in b.available if a.currency == here)

    def payout(self, org_id: UUID, account: str, amount: int, key: str) -> tuple[str, date]:
        """`amount` paid out to the owner's bank: the payout's id and its expected arrival."""
        p = self.client.v1.payouts.create(
            {
                "amount": amount,
                "currency": install.CURRENCY.lower(),
                "metadata": {"promoreel_org": str(org_id)},
            },
            {"stripe_account": account, "idempotency_key": key},
        )
        return str(p.id), datetime.fromtimestamp(p.arrival_date, UTC).date()

    def account_state(self, account: str) -> tuple[bool, bool]:
        """(can take charges, can be paid out)"""
        a = self.client.v1.accounts.retrieve(account)
        return bool(a.charges_enabled), bool(a.payouts_enabled)


def stripe_from_env(origin: str) -> Stripe | None:
    """None when the key is unset. A live key only behind https: a card page that comes back to
    plain http would carry its session over the open network."""
    key = os.environ.get(KEY_VAR, "")
    if not key:
        return None
    if not key.startswith(("sk_", "rk_")):
        raise ValueError(f"{KEY_VAR} is not a Stripe secret or restricted key")
    if "_live_" in key and not origin.startswith("https://"):
        raise ValueError(f"a live {KEY_VAR} needs an https PROMOREEL_ORIGIN")
    return Stripe(StripeClient(key, max_network_retries=2), origin)


async def card(conn: AsyncConnection, org_id: UUID) -> Card | None:
    cur = await conn.execute(
        "select card_brand, last4 from advertiser_cards"
        " where org_id = %s and payment_method is not null",
        (org_id,),
    )
    row = await cur.fetchone()
    return Card(*row) if row else None


async def card_for(conn: AsyncConnection, org_id: UUID) -> tuple[str, str] | None:
    """(customer, payment method) of the advertiser's saved card"""
    cur = await conn.execute(
        "select customer, payment_method from advertiser_cards"
        " where org_id = %s and payment_method is not null for share",  # closing.remove_card waits
        (org_id,),
    )
    row = await cur.fetchone()
    return (row[0], row[1]) if row else None


async def customer(conn: AsyncConnection, org_id: UUID) -> str | None:
    cur = await conn.execute("select customer from advertiser_cards where org_id = %s", (org_id,))
    row = await cur.fetchone()
    return row[0] if row else None


async def add_customer(conn: AsyncConnection, org_id: UUID, customer_id: str) -> str:
    """The org's customer: this one, or the one a concurrent press already stored."""
    await conn.execute(
        "insert into advertiser_cards (org_id, customer) values (%s, %s) on conflict do nothing",
        (org_id, customer_id),
    )
    found = await customer(conn, org_id)
    assert found
    return found


async def sent_to(conn: AsyncConnection, org_id: UUID, session_id: str) -> None:
    """The page this advertiser was just sent to: only its return may save a card."""
    await conn.execute(
        "update advertiser_cards set checkout = %s where org_id = %s", (session_id, org_id)
    )


async def expected(conn: AsyncConnection, org_id: UUID, session_id: str) -> bool:
    """The return names the page this advertiser was last sent to (and looks like Stripe's id)."""
    if not _SESSION.fullmatch(session_id):
        return False
    cur = await conn.execute(
        "select 1 from advertiser_cards where org_id = %s and checkout = %s", (org_id, session_id)
    )
    return await cur.fetchone() is not None


async def save(
    conn: AsyncConnection, org_id: UUID, session_id: str, payment_method: str, c: Card,
    by: UUID,
) -> bool:  # fmt: skip
    """The card, once: the page's id is used up, so a replayed return saves nothing."""
    cur = await conn.execute(
        "update advertiser_cards set payment_method = %s, card_brand = %s, last4 = %s,"
        " checkout = null,"
        " set_by = %s, set_at = now() where org_id = %s and checkout = %s",
        (payment_method, c.brand, c.last4, by, org_id, session_id),
    )
    return cur.rowcount == 1


async def owner_account(conn: AsyncConnection, org_id: UUID) -> tuple[str, bool] | None:
    """(Stripe account, can take charges)"""
    cur = await conn.execute(
        "select account, charges from owner_accounts where org_id = %s", (org_id,)
    )
    row = await cur.fetchone()
    return (row[0], row[1]) if row else None


async def add_account(conn: AsyncConnection, org_id: UUID, account: str) -> str:
    """The org's account: this one, or the one a concurrent press already stored."""
    await conn.execute(
        "insert into owner_accounts (org_id, account) values (%s, %s) on conflict do nothing",
        (org_id, account),
    )
    found = await owner_account(conn, org_id)
    assert found
    return found[0]


async def set_state(conn: AsyncConnection, org_id: UUID, charges: bool, payouts: bool) -> None:
    await conn.execute(
        "update owner_accounts set charges = %s, payouts = %s, checked_at = now()"
        " where org_id = %s",
        (charges, payouts, org_id),
    )
