"""Money of an accepted IO: each line split into days, each day decided once: paid (nothing
moves, the charge already went to the owner) or refunded, wholly or in part, on the charge
once the decision has committed (`refund_owed`). Each owner is paid out from its Stripe
balance (`pay_out`).
Functions take `conn` and never commit. Never imports `ios`."""

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus

from promoreel import bookings, dayparts, delivery
from promoreel.accounts import User
from promoreel.i18n import TemplateError
from promoreel.payments import PaymentsOff, Stripe, StripeError, set_state


log = logging.getLogger(__name__)

REVIEW_HOUR = 6  # a short day waits until then on the next local day, for offline screens


class SettlementError(TemplateError):
    pass


Status = Literal["waiting", "paid", "released", "part"]


@dataclass(frozen=True)
class Day:
    line_id: UUID
    day: date
    amount: int
    fee: int
    status: Status
    release_pct: int


_COLS = "line_id, day, amount, fee, status, release_pct"


def split(amount: int, fee_pct: int, days: int) -> list[tuple[int, int]]:
    """(amount, fee) per day: evenly, the remainder on the last day, each fee on its own day."""
    each, rest = divmod(amount, days)
    amounts = [each] * (days - 1) + [each + rest]
    return [(a, a * fee_pct // 100) for a in amounts]


def shares(amount: int, fee: int, release_pct: int) -> tuple[int, int, int]:
    """(released, owner, fee) of a day with `release_pct`% going back to the advertiser."""
    released = amount * release_pct // 100
    fee_part = fee * (100 - release_pct) // 100
    return released, amount - released - fee_part, fee_part


async def make_days(
    conn: AsyncConnection, line_id: UUID, days: list[date], amount: int, fee_pct: int
) -> None:
    """The line's amount split over `days`: its running days, so no money sits on a day it
    can't play."""
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into io_days (line_id, day, amount, fee) values (%s, %s, %s, %s)",
            [(line_id, d, a, f) for d, (a, f) in zip(days, split(amount, fee_pct, len(days)))],
        )


async def close_day(
    conn: AsyncConnection,
    d: Day,
    *,
    status: Literal["paid", "released", "part"],
    release_pct: int,
    at: datetime,
    stripe: Stripe | None,
) -> Day:
    """Records the outcome; a day already decided is returned as it is. What goes back to the
    advertiser is refunded after the decision commits (`refund_owed`), so a refund Stripe made is
    never rolled back with the decision. Without Stripe a paid IO's day that goes back is refused
    (PaymentsOff) before any write. The caller holds the row lock."""
    pct = {"paid": 0, "released": 100}.get(status, release_pct)
    if stripe is None and shares(d.amount, d.fee, pct)[0]:
        cur = await conn.execute(
            "select i.id, i.payment_intent from io_lines l join ios i on i.id = l.io_id"
            " where l.id = %s",
            (d.line_id,),
        )
        io = await cur.fetchone()
        if io and io[1]:
            raise PaymentsOff(io[0])
    cur = await conn.execute(
        "update io_days set status = %s, release_pct = %s, decided_at = %s "
        f"where line_id = %s and day = %s and status = 'waiting' returning {_COLS}",
        (status, pct, at, d.line_id, d.day),
    )
    row = await cur.fetchone()
    if not row:
        cur = await conn.execute(
            f"select {_COLS} from io_days where line_id = %s and day = %s", (d.line_id, d.day)
        )
        row = await cur.fetchone()
        assert row
    return Day(*row)


# A decided day of a paid IO whose charge refund or fee refund is still owed (`d` the day, `i`
# its IO): what `refund_owed` makes, and what keeps a leaving organisation from closing.
OWED = (
    "d.status <> 'waiting' and i.payment_intent is not null and d.amount * d.release_pct / 100 > 0"
    " and (d.refund is null or (d.fee_refund is null"
    " and d.fee - d.fee * (100 - d.release_pct) / 100 > 0))"  # `shares`: fee_back > 0
)


async def refund_owed(conn: AsyncConnection, stripe: Stripe | None, of: UUID | None = None) -> int:
    """Refunds what each decided day of a paid IO owes the advertiser and hasn't been refunded yet
    (only the days of IO or line `of`, if given): `released` on the charge, then `fee - fee_part`
    of the application fee, from the stored decision. Each refund commits with its stored id in
    its own transaction, so one made is never made again; one Stripe refuses is logged and owed
    until a later call (the sweep's). Returns how many days are now refunded in full. `conn`
    must not be in a transaction."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("refund_owed commits each refund: call it outside a transaction")
    async with conn.transaction():
        cur = await conn.execute(
            "select d.line_id, d.day from io_days d join io_lines l on l.id = d.line_id"
            f" join ios i on i.id = l.io_id where {OWED}"
            " and (%(of)s::uuid is null or l.io_id = %(of)s or l.id = %(of)s)"
            " order by d.day, d.line_id",
            {"of": of},
        )
        owed = await cur.fetchall()
    n = 0
    for line_id, day in owed:
        try:
            for col in ("refund", "fee_refund"):
                async with conn.transaction():
                    cur = await conn.execute(
                        "select d.amount, d.fee, d.release_pct, i.id, i.stripe_account,"
                        " i.payment_intent, i.application_fee from io_days d"
                        " join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id"
                        f" where d.line_id = %s and d.day = %s and d.{col} is null"
                        " for update of d skip locked",
                        (line_id, day),
                    )
                    row = await cur.fetchone()
                    if row is None:  # made, or being made meanwhile
                        continue
                    amount, fee, pct, io_id, account, intent, fee_id = row
                    if stripe is None:
                        raise PaymentsOff(io_id)
                    back, _, fee_part = shares(amount, fee, pct)
                    if col == "refund":
                        made = await asyncio.to_thread(
                            stripe.refund_charge, line_id, day, account, intent, back
                        )
                    elif fee - fee_part:
                        made = await asyncio.to_thread(
                            stripe.refund_fee, line_id, day, fee_id, fee - fee_part
                        )
                    else:
                        continue
                    await conn.execute(
                        f"update io_days set {col} = %s where line_id = %s and day = %s",
                        (made, line_id, day),
                    )
            n += 1
        except (StripeError, PaymentsOff) as e:
            log.warning("line %s's refund on %s is still owed: %s %s", line_id, day,
                        type(e).__name__, getattr(e, "request_id", None))  # fmt: skip
    return n


async def refresh_accounts(conn: AsyncConnection, stripe: Stripe) -> None:
    """Re-reads from Stripe each owner account not yet ready for charges and payouts: Stripe
    often enables payouts only after its own checks, long after the onboarding return. One Stripe
    refuses is logged and left as it was. Each read commits, so `pay_out` after it on the same
    connection still commits each payout."""
    async with conn.transaction():
        cur = await conn.execute(
            "select org_id, account from owner_accounts where not (charges and payouts)"
            " order by org_id"
        )
        rows = await cur.fetchall()
    for org_id, account in rows:
        try:
            charges, payouts = await asyncio.to_thread(stripe.account_state, account)
            async with conn.transaction():
                await set_state(conn, org_id, charges, payouts)
        except StripeError as e:
            log.warning("owner %s's account state wasn't read: %s %s", org_id,
                        type(e).__name__, getattr(e, "request_id", None))  # fmt: skip


async def pay_out(conn: AsyncConnection, stripe: Stripe, at: datetime) -> int:
    """Pays each owner whose account can be paid out its available Stripe balance less what
    may still go back from it: `amount - fee` of each waiting day of its accepted IOs, and
    `released` of each decided day whose charge refund is still owed (`refund_owed`). Each
    owner in its own transaction (a savepoint when `conn` is in one): one Stripe refuses is
    logged and tried again on the next sweep. A suspended owner is held; a closed one is paid by
    Stripe's own schedule. Returns how many payouts
    were made."""
    async with conn.transaction():
        cur = await conn.execute(
            "select org_id, account from owner_accounts a where payouts and not exists"
            " (select from orgs where id = a.org_id and status in ('suspended', 'closed'))"
            " order by org_id"
        )
        ready = await cur.fetchall()
    n = 0
    for org_id, account in ready:
        try:
            async with conn.transaction():
                # read before the balance: a refund made between them only lowers the payout
                cur = await conn.execute(
                    "select coalesce(sum(case when d.status = 'waiting' then d.amount - d.fee"
                    " else d.amount * d.release_pct / 100 end), 0)"  # `shares`: released
                    " from io_days d join io_lines l on l.id = d.line_id"
                    " join ios i on i.id = l.io_id where i.owner_org_id = %s"
                    " and ((d.status = 'waiting' and i.status = 'accepted')"
                    " or (d.status <> 'waiting' and d.refund is null"
                    " and i.payment_intent is not null))",
                    (org_id,),
                )
                reserve = int((await cur.fetchone() or (0,))[0])
                amount = await asyncio.to_thread(stripe.available, account) - reserve
                if amount <= 0:
                    continue
                key = f"promoreel-payout-{org_id}-{at:%Y%m%d%H%M}"
                po, arrival = await asyncio.to_thread(stripe.payout, org_id, account, amount, key)
                cur = await conn.execute(
                    "insert into stripe_payouts (id, owner_org_id, amount, arrival)"
                    " values (%s, %s, %s, %s) on conflict do nothing",
                    (po, org_id, amount, arrival),
                )
                n += cur.rowcount
        except StripeError as e:
            log.warning("owner %s's payout waits for the next sweep: %s %s", org_id,
                        type(e).__name__, e.request_id)  # fmt: skip
    return n


def _now(at: datetime | None) -> datetime:
    return at or datetime.now(UTC)


async def pay_passed_days(
    conn: AsyncConnection, at: datetime | None = None, *, stripe: Stripe | None
) -> int:
    """Pays every waiting day that has passed in its slot's timezone; returns how many. A venue-
    screen day pays only once delivered; short at REVIEW_HOUR the next day, it goes to review and
    waits for the operator (`decide_review`), measured again on every sweep. Each day is decided
    in its own savepoint: one that fails is logged and stays waiting. Own lines, which have no
    days to pay, are measured too (`measure_own_days`)."""
    now = _now(at)
    cur = await conn.execute(
        f"select {', '.join('d.' + c for c in _COLS.split(', '))}, s.timezone,"
        " l.screens is null "  # set only on a screen slot's line at send; the slot may change
        "from io_days d join io_lines l on l.id = d.line_id join slots s on s.id = l.slot_id "
        "where d.status = 'waiting' and d.day < (%s at time zone 'UTC')::date + 1 "
        "order by d.day, d.line_id for update of d skip locked",
        (now,),
    )
    n = 0
    for *cols, tz, unmeasured in await cur.fetchall():
        d = Day(*cols)
        if d.day >= bookings.today_in(tz, now):
            continue
        try:
            async with conn.transaction():  # a savepoint: the select opened the transaction
                if unmeasured or (await delivery.rollup(conn, d.line_id, d.day)).pays:
                    await close_day(conn, d, status="paid", release_pct=0, at=now, stripe=stripe)
                    n += 1
                elif now >= datetime.combine(
                    d.day + timedelta(1), time(REVIEW_HOUR), tzinfo=ZoneInfo(tz)
                ):
                    await conn.execute(
                        "update io_days set review_at = %s"
                        " where line_id = %s and day = %s and review_at is null",
                        (now, d.line_id, d.day),
                    )
        except Exception:
            log.exception("Settling line %s on %s failed", d.line_id, d.day)
            if not unmeasured and now >= datetime.combine(
                d.day + timedelta(1), time(REVIEW_HOUR), tzinfo=ZoneInfo(tz)
            ):
                # a venue-screen day that never measures must still reach the operator
                try:
                    async with conn.transaction():
                        await conn.execute(
                            "update io_days set review_at = %s"
                            " where line_id = %s and day = %s and review_at is null",
                            (now, d.line_id, d.day),
                        )
                except Exception:
                    log.exception("Sending line %s on %s to review failed", d.line_id, d.day)
    await measure_own_days(conn, now)
    return n


async def measure_own_days(conn: AsyncConnection, now: datetime) -> None:
    """Measures the passed running days of accepted own venue-screen lines (no `io_days`, no
    money): a day is measured again on every sweep until it is delivered or a day past its
    REVIEW_HOUR, when the operator would have decided a paid one."""
    # ponytail: only lines that ended in the last 3 days (UTC); a sweep outage longer than that
    # leaves their unmeasured days so; widen the window if outages happen.
    cur = await conn.execute(
        "select l.id, l.slot_id, l.daypart_id, l.first_day, least(l.last_day,"
        " coalesce(l.cancelled_from, case when b.status = 'cancelled' then b.first_day end) - 1),"
        " s.timezone from io_lines l join ios i on i.id = l.io_id"
        " join bookings b on b.id = l.booking_id join slots s on s.id = l.slot_id"
        " where i.status = 'accepted' and i.advertiser_id = i.owner_org_id"
        " and l.screens is not null and l.first_day < (%(now)s at time zone 'UTC')::date + 1"
        " and l.last_day >= (%(now)s at time zone 'UTC')::date - 3",
        {"now": now},
    )
    for line_id, slot, daypart, first, end, tz in await cur.fetchall():
        last = min(end, bookings.today_in(tz, now) - timedelta(1))
        if last < first:
            continue
        w = await dayparts.days(conn, slot, first, last)
        got = await conn.execute(
            "select day, bought_s = 0 or delivered_pct >= %s from delivery_days"
            " where line_id = %s and day >= %s",
            (int(delivery.MATCH * 100), line_id, first),
        )
        done: dict[date, bool] = dict(await got.fetchall())
        for day in dayparts.running_days(w, daypart):
            close = datetime.combine(day + timedelta(2), time(REVIEW_HOUR), tzinfo=ZoneInfo(tz))
            if day in done and (done[day] or now >= close):
                continue
            try:
                async with conn.transaction():
                    await delivery.rollup(conn, line_id, day)
            except Exception:
                log.exception("Measuring own line %s on %s failed", line_id, day)


async def decide_review(
    conn: AsyncConnection,
    line_id: UUID,
    day: date,
    *,
    refund_pct: int,
    by: User,
    at: datetime | None = None,
    stripe: Stripe | None,
) -> Day:
    """The operator settles a day under review: `refund_pct`% back to the advertiser, the rest
    paid as usual (0 pays it, 100 releases it)."""
    if not by.operator:
        raise SettlementError("Only the operator can decide a review.")
    if not 0 <= refund_pct <= 100:
        raise SettlementError("Back to the advertiser is 0 to 100 %.")
    cur = await conn.execute(
        f"select {_COLS}, review_at from io_days where line_id = %s and day = %s for update",
        (line_id, day),
    )
    row = await cur.fetchone()
    if row and row[4] != "waiting":
        raise SettlementError("This day is already decided.")
    if not row or row[-1] is None:
        raise SettlementError("This day isn't under review.")
    status: Literal["paid", "released", "part"] = (
        "paid" if refund_pct == 0 else "released" if refund_pct == 100 else "part"
    )
    return await close_day(
        conn, Day(*row[:-1]), status=status, release_pct=refund_pct, at=_now(at),
        stripe=stripe,
    )  # fmt: skip


async def cancel_from(
    conn: AsyncConnection,
    line_id: UUID,
    *,
    first: date,
    pct: int,
    reason: str,
    by: User,
    at: datetime | None = None,
    stripe: Stripe | None,
) -> None:
    """The operator ends a line from `first`: its waiting days from then go back to the advertiser
    (`pct`%, the rest as usual) and the booking stops."""
    if not by.operator:
        raise SettlementError("Only the operator can cancel a line.")
    reason = reason.strip()
    if not reason:
        raise SettlementError("Give a reason.")
    if not 0 <= pct <= 100:
        raise SettlementError("Back to the advertiser is 0 to 100 %.")
    now = _now(at)
    cur = await conn.execute(
        "select l.io_id, l.first_day, l.last_day, l.booking_id, s.timezone "
        "from io_lines l join slots s on s.id = l.slot_id where l.id = %s",
        (line_id,),
    )
    row = await cur.fetchone()
    if not row:
        raise SettlementError("No running booking for this line.")
    io_id, first_day, last_day, booking, tz = row
    cur = await conn.execute("select status from ios where id = %s for update", (io_id,))
    io = await cur.fetchone()
    running = False
    if io and io[0] == "accepted" and booking:
        cur = await conn.execute(
            "select 1 from bookings where id = %s and status = 'active'", (booking,)
        )
        running = bool(await cur.fetchone())
    if not running:
        raise SettlementError("No running booking for this line.")
    if not bookings.today_in(tz, now) <= first <= last_day:
        raise SettlementError("Cancel from today or a later day of the line.")
    # the line was read before the IO lock: a stale or concurrent cancel must not undo a release
    cur = await conn.execute(
        "select l.cancelled_from, b.last_day from io_lines l "
        "join bookings b on b.id = l.booking_id "
        "where l.id = %s and b.status = 'active'",
        (line_id,),
    )
    now_row = await cur.fetchone()
    if not now_row:
        raise SettlementError("No running booking for this line.")
    if (now_row[0] and first >= now_row[0]) or first > now_row[1]:
        raise SettlementError("This line is already cancelled from that day.")
    cur = await conn.execute(
        f"select {_COLS} from io_days where line_id = %s and day >= %s order by day for update",
        (line_id, first),
    )
    status = "released" if pct == 100 else "part"
    for d in [Day(*r) for r in await cur.fetchall()]:
        if d.status == "waiting":
            await close_day(conn, d, status=status, release_pct=pct, at=now, stripe=stripe)
    await end_line(conn, line_id, booking, first_day, first)
    await conn.execute(
        "update io_lines set cancel_reason = %s, cancelled_by = %s where id = %s",
        (reason, by.id, line_id),
    )


async def end_line(
    conn: AsyncConnection, line_id: UUID, booking: UUID, first_day: date, first: date
) -> None:
    """Stops a line's active booking from `first`; the days before it stay as they ran."""
    if first <= first_day:
        await bookings.cancel(conn, booking, from_io=True)
    else:
        await bookings.end_before(conn, booking, first)
    await conn.execute(
        "update io_lines set cancelled_from = %s where id = %s", (max(first, first_day), line_id)
    )


@dataclass(frozen=True)
class CancelSums:
    days: int
    back: int
    owner: int
    fee: int


def cancel_sums(days: Iterable[Day], pct: int | None = None) -> CancelSums:
    """What the days split into: `pct`% back to the advertiser, or each day's own `release_pct`."""
    n = back = owner = fee = 0
    for d in days:
        b, r, f = shares(d.amount, d.fee, d.release_pct if pct is None else pct)
        n, back, owner, fee = n + 1, back + b, owner + r, fee + f
    return CancelSums(n, back, owner, fee)


async def _days_from(conn: AsyncConnection, line_id: UUID, first: date, *status: str) -> list[Day]:
    cur = await conn.execute(
        f"select {_COLS} from io_days where line_id = %s and day >= %s and status = any(%s) "
        "order by day",
        (line_id, first, list(status)),
    )
    return [Day(*r) for r in await cur.fetchall()]


async def cancel_preview(
    conn: AsyncConnection, line_id: UUID, first: date, pct: int
) -> CancelSums:
    """What `cancel_from` would close and record: the waiting days from `first`, at `pct`."""
    return cancel_sums(await _days_from(conn, line_id, first, "waiting"), pct)


@dataclass(frozen=True)
class Cancelled:
    first: date
    pct: int | None
    reason: str
    by: str | None
    sums: CancelSums


async def cancelled(conn: AsyncConnection, line_id: UUID) -> Cancelled | None:
    """The operator's cancel of a line as recorded: None unless it was cancelled."""
    cur = await conn.execute(
        "select l.cancelled_from, l.cancel_reason, u.email from io_lines l"
        " left join users u on u.id = l.cancelled_by where l.id = %s",
        (line_id,),
    )
    row = await cur.fetchone()
    if not row or row[0] is None:
        return None
    first, reason, by = row
    days = await _days_from(conn, line_id, first, "released", "part")
    return Cancelled(first, days[0].release_pct if days else None, reason, by, cancel_sums(days))
