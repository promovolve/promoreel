"""Stripe as payments.py calls it, without the network: every call is recorded in `calls`."""

from collections.abc import Callable
from types import SimpleNamespace as Ns
from typing import Any

from psycopg import AsyncConnection
from stripe import APIConnectionError, CardError, InvalidRequestError
from stripe.params.v2.core import AccountCreateParams, AccountLinkCreateParams
from typing_extensions import get_type_hints, is_typeddict

from promoreel.accounts import Org
from promoreel.payments import Stripe

Make = Callable[[dict[str, Any]], Ns]


def known(params: dict[str, Any], shape: type, at: str = "") -> None:
    """Refuses a field the installed library's API version doesn't have, as Stripe does (v2)."""
    hints = get_type_hints(shape)
    for k, v in params.items():
        if k == "idempotency_key" and not at:  # an option, merged into the params here
            continue
        if k not in hints:
            raise InvalidRequestError(f"{at}{k}: Unknown field.", f"{at}{k}")
        if isinstance(v, dict) and is_typeddict(hints[k]):
            known(v, hints[k], f"{at}{k}.")


class FakeStripe:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []  # (name, params with options)
        self.down = False  # every call raises APIConnectionError
        self.decline: str | None = None  # payment_intents.create raises CardError(code)
        self.ready = False  # an owner's account can take charges and payouts
        self.available: dict[str, int] = {}  # account → available JPY
        self.pages: dict[str, Ns] = {}  # checkout sessions
        self.elsewhere: dict[str, str] = {}  # intent → status reached outside Promoreel
        self._seen: dict[str, Ns] = {}  # idempotency key → what it made
        self.detached: set[str] = set()  # payment methods detached from their customer
        c = self._call
        self.v1 = Ns(
            customers=Ns(create=c("customers.create", lambda p: Ns(id=self._id("cus")))),
            checkout=Ns(
                sessions=Ns(
                    create=c("checkout.sessions.create", self._page),
                    retrieve=c(
                        "checkout.sessions.retrieve", lambda p: self.pages[p["id"]], by_id=True
                    ),
                )
            ),
            payment_methods=Ns(
                create=c("payment_methods.create", lambda p: Ns(id=self._id("pm"))),
                attach=c(
                    "payment_methods.attach",
                    lambda p: Ns(id=self._id("pm"), card=Ns(brand="visa", last4="4242")),
                    by_id=True,
                ),
                detach=c("payment_methods.detach", self._detach, by_id=True),
                retrieve=c(
                    "payment_methods.retrieve",
                    lambda p: Ns(id=p["id"], customer=None if p["id"] in self.detached else "cus"),
                    by_id=True,
                ),
            ),
            payment_intents=Ns(
                create=c("payment_intents.create", self._hold),
                capture=c("payment_intents.capture", self._capture, by_id=True),
                retrieve=c(
                    "payment_intents.retrieve",
                    lambda p: Ns(
                        id=p["id"],
                        status=self.elsewhere.get(p["id"], "requires_capture"),
                        latest_charge=Ns(id=self._id("ch"), application_fee="fee_elsewhere"),
                    ),
                    by_id=True,
                ),
                cancel=c("payment_intents.cancel", self._cancel, by_id=True),
            ),
            refunds=Ns(create=c("refunds.create", lambda p: Ns(id=self._id("re")))),
            application_fees=Ns(
                refunds=Ns(
                    create=c(
                        "application_fees.refunds.create",
                        lambda p: Ns(id=self._id("fr")),
                        by_id=True,
                    ),
                )
            ),
            balance=Ns(
                retrieve=c(
                    "balance.retrieve",
                    lambda p: Ns(
                        available=[
                            Ns(
                                currency="jpy",
                                amount=self.available.get(p.get("stripe_account", ""), 0),
                            )
                        ]
                    ),
                )
            ),
            payouts=Ns(
                create=c(
                    "payouts.create", lambda p: Ns(id=self._id("po"), arrival_date=1796180400)
                )
            ),
            accounts=Ns(
                retrieve=c(
                    "accounts.retrieve",
                    lambda p: Ns(
                        id=p["id"], charges_enabled=self.ready, payouts_enabled=self.ready
                    ),
                    by_id=True,
                ),
                update=c("accounts.update", lambda p: Ns(id=p["id"]), by_id=True),
                retrieve_current=c(
                    "accounts.retrieve_current", lambda p: Ns(id="acct_platform", country="JP")
                ),
            ),
        )
        self.v2 = Ns(
            core=Ns(
                accounts=Ns(create=c("v2.accounts.create", self._account)),
                account_links=Ns(create=c("v2.account_links.create", self._link)),
            )
        )

    def _account(self, p: dict[str, Any]) -> Ns:
        known(p, AccountCreateParams)
        return Ns(id=self._id("acct"))

    def _link(self, p: dict[str, Any]) -> Ns:
        known(p, AccountLinkCreateParams)
        return Ns(url=f"https://connect.stripe.test/{p['account']}")

    def _id(self, prefix: str) -> str:
        return f"{prefix}_{len(self.calls)}"

    def _call(self, name: str, make: Make, by_id: bool = False) -> Callable[..., Ns]:
        def call(*args: Any) -> Ns:
            rest: list[dict[str, Any] | None] = list(args[1:] if by_id else args)
            params: dict[str, Any] = {}
            for part in rest:
                params |= part or {}
            if by_id:
                params["id"] = args[0]
            key: str | None = params.get("idempotency_key")
            if key in self._seen:
                return self._seen[key]
            if self.down:
                raise APIConnectionError("down")
            self.calls.append((name, params))
            made = make(params)
            if key:
                self._seen[key] = made
            return made

        return call

    def _detach(self, p: dict[str, Any]) -> Ns:
        if p["id"] in self.detached:  # as Stripe: only an attached one can be detached
            raise InvalidRequestError(
                "not attached", None, code="payment_method_unexpected_state"
            )
        self.detached.add(p["id"])
        return Ns(id=p["id"])

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    def _page(self, p: dict[str, Any]) -> Ns:
        assert p["mode"] == "setup" and "/wallet/card?session=" in p["success_url"]
        pid = f"cs_test_{len(self.pages)}"
        self.pages[pid] = Ns(
            id=pid, url=f"https://checkout.stripe.test/{pid}", mode="setup", status="open",
            customer=p["customer"], client_reference_id=p["client_reference_id"],
            setup_intent=None,
        )  # fmt: skip
        return self.pages[pid]

    def finish(self, pid: str, last4: str = "4242") -> None:
        """The advertiser enters a card on Stripe's page."""
        card = Ns(id=f"pm_{last4}", type="card", card=Ns(brand="visa", last4=last4))
        self.pages[pid].status = "complete"
        self.pages[pid].setup_intent = Ns(status="succeeded", payment_method=card)

    def _hold(self, p: dict[str, Any]) -> Ns:
        if self.decline:
            raise CardError("declined", None, self.decline)
        return Ns(id=self._id("pi"), status="requires_capture", amount=p["amount"])

    def _cancel(self, p: dict[str, Any]) -> Ns:
        if status := self.elsewhere.get(p["id"]):  # as Stripe refuses it, the intent attached
            pi = {"id": p["id"], "object": "payment_intent", "status": status}
            code = "payment_intent_unexpected_state"
            raise InvalidRequestError(
                "unexpected state", None, code=code,
                json_body={"error": {"code": code, "payment_intent": pi}},
            )  # fmt: skip
        return Ns(id=p["id"], status="canceled")

    def _capture(self, p: dict[str, Any]) -> Ns:
        if self.elsewhere.get(p["id"]) == "succeeded":
            code = "payment_intent_unexpected_state"
            pi = {"id": p["id"], "object": "payment_intent", "status": "succeeded"}
            raise InvalidRequestError(
                "unexpected state", None, code=code,
                json_body={"error": {"code": code, "payment_intent": pi}},
            )  # fmt: skip
        fee = Ns(id=self._id("fee")) if p.get("application_fee_amount") else None
        return Ns(
            id=p["id"], status="succeeded",
            latest_charge=Ns(id=self._id("ch"), application_fee=fee and fee.id),
        )  # fmt: skip


PAY = Stripe(FakeStripe(), "https://promoreel.test")  # for tests that don't read the calls


async def paying(conn: AsyncConnection, *orgs: Org) -> None:
    """Each advertiser with a saved card (visa 4242), each owner with an account that takes
    charges: `cus_{name}`, `pm_{name}`, `acct_{name}`."""
    for org in orgs:
        name = org.name.lower()
        if org.has("advertiser"):
            await conn.execute(
                "insert into advertiser_cards"
                " (org_id, customer, payment_method, card_brand, last4)"
                " values (%s, %s, %s, 'visa', '4242')",
                (org.id, f"cus_{name}", f"pm_{name}"),
            )
        if org.has("owner"):
            await conn.execute(
                "insert into owner_accounts (org_id, account, charges, payouts)"
                " values (%s, %s, true, true)",
                (org.id, f"acct_{name}"),
            )
