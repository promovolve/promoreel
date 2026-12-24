"""Closing a leaving organisation: once MIN_CLOSING has passed and nothing is open, the sweep
removes what acts for it or identifies its people, and keeps its records (7 years)."""

import asyncio
import logging
from datetime import datetime
from typing import LiteralString
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus

from promoreel import payments
from promoreel.accounts import MIN_CLOSING
from promoreel.payments import PaymentsOff, Stripe
from promoreel.settlement import OWED

log = logging.getLogger("promoreel")

# Open: an IO still waiting for an answer, a booked day not yet decided, or a refund owed.
def _open(who: LiteralString) -> LiteralString:
    """Something open for `o`, as `who` names it (a condition on `i`)."""
    return (
        f"exists (select from ios i where ({who}) and i.status = 'pending')"
        " or exists (select from io_days d join io_lines l on l.id = d.line_id"
        f" join ios i on i.id = l.io_id where ({who})"
        f" and ((d.status = 'waiting' and i.status = 'accepted') or ({OWED})))"
    )


_DUE = (
    "select o.id from orgs o where o.status = 'closing' and o.closing_at <= %s"
    f" and not ({_open('i.advertiser_id = o.id or i.owner_org_id = o.id')}) order by o.id"
)


class CardInUseError(ValueError):
    pass


async def remove_card(conn: AsyncConnection, org_id: UUID, stripe: Stripe) -> bool:
    """Stripe forgets the advertiser's card, unless something is held on it or still to be
    charged (CardInUseError). False when there is no card. The customer stays."""
    cur = await conn.execute(
        "select payment_method from advertiser_cards"
        " where org_id = %s and payment_method is not null for update",
        (org_id,),
    )
    if (card := await cur.fetchone()) is None:
        return False
    cur = await conn.execute(
        f"select {_open('i.advertiser_id = o.id')} from orgs o where o.id = %s", (org_id,)
    )
    if (await cur.fetchone() or (False,))[0]:
        raise CardInUseError("Something is held on this card or still to be charged.")
    await asyncio.to_thread(stripe.forget_card, card[0])
    await conn.execute(
        "update advertiser_cards set payment_method = null where org_id = %s",
        (org_id,),
    )
    return True


async def close_finished(conn: AsyncConnection, at: datetime, *, stripe: Stripe | None) -> int:
    """Closes each leaving organisation with nothing open, in its own transaction; one Stripe
    refuses stays closing for the next run. `conn` must not be in a transaction. Returns how
    many closed."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("close_finished commits each close: call it outside a transaction")
    async with conn.transaction():
        cur = await conn.execute(_DUE, (at - MIN_CLOSING,))
        due = await cur.fetchall()
    n = 0
    for (org_id,) in due:
        try:
            n += await _close(conn, org_id, stripe)
        except (payments.StripeError, PaymentsOff) as e:
            log.warning("Organisation %s wasn't closed: %s %s", org_id, type(e).__name__,
                        getattr(e, "request_id", None))  # fmt: skip
    return n


async def _close(conn: AsyncConnection, org_id: UUID, stripe: Stripe | None) -> bool:
    """One transaction holding the org's row: a Stay pressed since it was listed wins, and one
    pressed now waits, then finds it closed. A Stripe refusal rolls it all back (a card already
    detached counts as detached on the next run)."""
    async with conn.transaction():
        cur = await conn.execute(
            "select from orgs where id = %s and status = 'closing' for update", (org_id,)
        )
        if await cur.fetchone() is None:
            return False
        await _close_locked(conn, org_id, stripe)
    return True


async def _close_locked(conn: AsyncConnection, org_id: UUID, stripe: Stripe | None) -> None:
    cur = await conn.execute(
        "select payment_method from advertiser_cards"
        " where org_id = %s and payment_method is not null",
        (org_id,),
    )
    if card := await cur.fetchone():
        if stripe is None:
            raise PaymentsOff(org_id)
        await asyncio.to_thread(stripe.forget_card, card[0])
    await conn.execute("delete from advertiser_cards where org_id = %s", (org_id,))  # detached
    cur = await conn.execute("select account from owner_accounts where org_id = %s", (org_id,))
    if account := await cur.fetchone():
        if stripe is None:
            raise PaymentsOff(org_id)
        await asyncio.to_thread(stripe.automatic_payouts, org_id, account[0])
    members = "(select user_id from org_members where org_id = %(org)s)"
    for sql in (
        f"delete from credentials where user_id in {members}",
        f"delete from sessions where user_id in {members}",
        f"delete from passkey_links where user_id in {members}",
        "delete from invites where org_id = %(org)s",
        f"update users set email = 'closed-' || id || '@invalid', display_name = ''"
        f" where id in {members}",
        "update screens set removed_at = now() where removed_at is null"
        " and slot_id in (select id from slots where org_id = %(org)s)",
        "update integrations set key_hash = 'closed:' || id, old_key_hash = null"  # no key fits
        " where org_id = %(org)s",
        "delete from side_requests where org_id = %(org)s and status = 'pending'",
        "delete from library where org_id = %(org)s",  # the shared files stay (assets)
        "update orgs set status = 'closed' where id = %(org)s",
    ):
        await conn.execute(sql, {"org": org_id})  # pyright: ignore[reportArgumentType]
