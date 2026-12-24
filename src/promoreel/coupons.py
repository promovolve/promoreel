"""Coupons: one per member scan, issued at its claim, and used at most once at the owner's
till. Functions take `conn`, never commit."""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from psycopg import AsyncConnection

from promoreel import install
from promoreel.answers import FINAL_AFTER
from promoreel.bookings import Offer
from promoreel.integrations import Integration

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # no 0/O or 1/I, read out at a till


@dataclass(frozen=True)
class Coupon:
    code: str
    until: datetime


def draw() -> str:
    """A coupon code's random part: about a billion per booking code."""
    return "".join(secrets.choice(ALPHABET) for _ in range(6))


# A trillion in minor units: far above any purchase, and a report's sum stays within bigint.
MAX_AMOUNT = 10**12
SKEW = timedelta(minutes=5)  # between the till's clock and Promoreel's, either way
_OF_OWNER = (
    "from scans s join short_links l on l.code = s.short_code "
    "join bookings b on b.id = l.booking_id "
    "join screens sc on sc.id = l.screen_id join slots t on t.id = sc.slot_id "
    "where s.coupon_code = any(%s) and t.integration_id = %s"
)


Use = tuple[str, datetime, int | None, str | None]


def _norm(code: str) -> str:
    """A code as issued, from how it was typed or scanned."""
    return "".join(code.split()).upper()


@dataclass(frozen=True)
class Checked:
    result: str  # usable, used_before, expired or unknown
    offer: Offer | None = None
    until: datetime | None = None
    used_at: datetime | None = None


async def check(conn: AsyncConnection, integration: Integration, code: str) -> Checked:
    """Whether the owner's till can take the coupon now. Records nothing."""
    cur = await conn.execute(
        "select b.offer_title, b.offer_code, b.coupon_days, b.offer_fields, s.coupon_until, s.used_at, s.coupon_until < now() "
        f"{_OF_OWNER}",
        ([_norm(code)], integration.id),
    )
    row = await cur.fetchone()
    if row is None:
        return Checked("unknown")
    *offer, until, used_at, over = row
    result = "used_before" if used_at else "expired" if over else "usable"
    return Checked(result, Offer(*offer), until, used_at)


def moment(value: object) -> datetime | None:
    """An ISO 8601 time with an offset, or None."""
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return at if at and at.tzinfo else None


async def undo(
    conn: AsyncConnection, integration: Integration, code: str, use_at: datetime
) -> str:
    """Takes back the use the till reported at `use_at`, its purchase refunded: the coupon works
    again until it expires. Not once the booking's figures are final (answers.FINAL_AFTER)."""
    cur = await conn.execute(
        "select s.id, s.used_at, s.undone_uses, "
        "now() >= (b.last_day + b.coupon_days + %s)::timestamptz "
        f"{_OF_OWNER} for update of s",
        (FINAL_AFTER, [_norm(code)], integration.id),
    )
    row = await cur.fetchone()
    if row is None:
        return "unknown"
    row_id, used_at, undone, final = row
    if use_at in undone:
        return "undone"
    if use_at != used_at:
        return "not_used"
    if final:
        return "too_late"
    await conn.execute(
        "update scans set undone_uses = undone_uses || used_at, used_at = null, "
        "used_amount = null, used_reported_at = null where id = %s",
        (row_id,),
    )
    return "undone"


def _parse(u: dict[str, object]) -> Use | None:
    """A reported use's code, time, amount and currency, or None if it is malformed."""
    code, amount, currency = u.get("code"), u.get("amount"), u.get("currency")
    when = moment(u.get("at"))
    if not isinstance(code, str) or "\x00" in code or when is None:
        return None
    if amount is not None and (type(amount) is not int or not 0 <= amount < MAX_AMOUNT):
        return None
    if currency is not None and not isinstance(currency, str):
        return None
    return _norm(code), when, amount, currency


async def record_uses(
    conn: AsyncConnection, integration: Integration, uses: list[object], at: datetime | None = None
) -> list[tuple[str | None, str]]:
    """Judges each reported use in order, recording the ones that count; per use, the code as
    sent (None if not a string) and its result. The first recorded use of a code stands."""
    given = [cast(dict[str, object], u) if isinstance(u, dict) else {} for u in uses]
    judged = [(u.get("code"), _parse(u)) for u in given]
    # Every batch locks its coupons in one order, so two with the same coupons can't deadlock.
    await conn.execute(
        f"select 1 {_OF_OWNER} order by s.id for update of s",
        ([p[0] for _, p in judged if p], integration.id),
    )
    results: list[tuple[str | None, str]] = []
    for sent, parsed in judged:
        results.append(
            (sent if isinstance(sent, str) else None, await _judge(conn, integration, parsed, at))
        )
    return results


async def _judge(
    conn: AsyncConnection,
    integration: Integration,
    use: Use | None,
    report_at: datetime | None = None,
) -> str:
    if use is None:
        return "bad"
    code, use_at, amount, currency = use
    cur = await conn.execute(
        "select s.id, s.member_at, s.coupon_until, s.used_at, s.used_amount, s.undone_uses, "
        "coalesce(%s::timestamptz, now()) "
        f"{_OF_OWNER} for update of s",
        (report_at, [code], integration.id),
    )
    row = await cur.fetchone()
    if row is None:
        return "unknown"
    row_id, issued, until, used_at, used_amount, undone, now = row
    if currency is not None and currency.strip().upper() != install.CURRENCY:
        return "wrong_currency"
    if use_at in undone:
        return "undone"
    if used_at is not None:
        return "already_counted" if (used_at, used_amount) == (use_at, amount) else "used_before"
    if not issued - SKEW <= use_at <= now + SKEW:
        return "bad"
    if use_at > until:
        return "expired"
    await conn.execute(
        "update scans set used_at = %s, used_amount = %s, "
        "used_reported_at = coalesce(%s::timestamptz, now()) where id = %s",
        (use_at, amount, report_at, row_id),
    )
    return "counted"
