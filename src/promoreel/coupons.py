"""Coupons: one per member scan, issued at its claim, and used at most once at the owner's
till. Functions take `conn`, never commit."""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from psycopg import AsyncConnection

from promoreel import install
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
    "join screens sc on sc.id = l.screen_id join slots t on t.id = sc.slot_id "
    "where s.coupon_code = %s and t.integration_id = %s"
)


Use = tuple[str, datetime, int | None, str | None]


def _parse(u: dict[str, object]) -> Use | None:
    """A reported use's code, time, amount and currency, or None if it is malformed."""
    code, at, amount, currency = u.get("code"), u.get("at"), u.get("amount"), u.get("currency")
    if not isinstance(code, str) or "\x00" in code or not isinstance(at, str):
        return None
    try:
        when = datetime.fromisoformat(at)
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    if amount is not None and (type(amount) is not int or not 0 <= amount < MAX_AMOUNT):
        return None
    if currency is not None and not isinstance(currency, str):
        return None
    return code, when, amount, currency


async def record_uses(
    conn: AsyncConnection, integration: Integration, uses: list[object], at: datetime | None = None
) -> list[tuple[str | None, str]]:
    """Judges each reported use in order, recording the ones that count; per use, the code as
    sent (None if not a string) and its result. The first recorded use of a code stands."""
    results: list[tuple[str | None, str]] = []
    for use in uses:
        u = cast(dict[str, object], use) if isinstance(use, dict) else None
        sent = None if u is None else u.get("code")
        parsed = None if u is None else _parse(u)
        results.append(
            (sent if isinstance(sent, str) else None, await _judge(conn, integration, parsed, at))
        )
    return results


async def _judge(
    conn: AsyncConnection,
    integration: Integration,
    use: tuple[str, datetime, int | None, str | None] | None,
    report_at: datetime | None = None,
) -> str:
    if use is None:
        return "bad"
    code, use_at, amount, currency = use
    cur = await conn.execute(
        "select s.id, s.member_at, s.coupon_until, s.used_at, s.used_amount, "
        "coalesce(%s::timestamptz, now()) "
        f"{_OF_OWNER} for update of s",
        (report_at, "".join(code.split()).upper(), integration.id),
    )
    row = await cur.fetchone()
    if row is None:
        return "unknown"
    row_id, issued, until, used_at, used_amount, now = row
    if currency is not None and currency.strip().upper() != install.CURRENCY:
        return "wrong currency"
    if used_at is not None:
        return "already counted" if (used_at, used_amount) == (use_at, amount) else "used before"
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
