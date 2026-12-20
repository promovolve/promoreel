"""The installation: its one currency and timezone, chosen once on the first-run setup page,
and its name and logo, which every page shows and the operator changes on サイト.

Stored amounts are bare integers in the currency's smallest unit, so they mean something only
in the currency they were booked in: the currency never changes, and there is no setter."""

import time

from psycopg import AsyncConnection

from promoreel import accounts

CURRENCY = ""  # "" until set up: every page goes to /setup
TIMEZONE = ""
NAME = ""
LOGO = ""  # its /media/ path; "" for none
LOADED = 0.0  # time.monotonic() of the last load
# ponytail: each pod reads the row again after this many seconds; NOTIFY if a rename must
# show on every pod at once
FRESH = 30
NAME_MAX = 60
# code: (symbol, digits after the point); amounts are integers of the smallest unit
CURRENCIES = {
    "JPY": ("¥", 0), "USD": ("$", 2), "EUR": ("€", 2), "GBP": ("£", 2),
    "KRW": ("₩", 0), "CNY": ("CN¥", 2), "TWD": ("NT$", 2),
}  # fmt: skip
ZONES = (
    "UTC",
    "Asia/Tokyo", "Asia/Seoul", "Asia/Shanghai", "Asia/Singapore", "Asia/Kolkata", "Asia/Dubai",
    "Australia/Sydney", "Pacific/Auckland",
    "Europe/London", "Europe/Paris", "Europe/Berlin", "Europe/Madrid", "Europe/Amsterdam",
    "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles",
    "America/Toronto", "America/Sao_Paulo",
)  # fmt: skip


class SetupError(Exception):
    pass


class SetUpAlreadyError(Exception):
    """Already set up."""


def _use(currency: str, timezone: str, name: str, logo: str) -> None:
    global CURRENCY, TIMEZONE, NAME, LOGO, LOADED
    CURRENCY, TIMEZONE, NAME, LOGO = currency, timezone, name, logo  # pyright: ignore[reportConstantRedefinition]
    LOADED = time.monotonic()  # pyright: ignore[reportConstantRedefinition]


def stale() -> bool:
    return time.monotonic() - LOADED > FRESH


async def load(conn: AsyncConnection) -> bool:
    """The row into the globals; False if not set up yet."""
    cur = await conn.execute("select currency, timezone, name, coalesce(logo, '') from install")
    row = await cur.fetchone()
    _use(*(row or ("", "", "", "")))
    return bool(row)


def check_name(name: str) -> str:
    name = name.strip()
    if not 0 < len(name) <= NAME_MAX:
        raise SetupError("Enter a name.")
    return name


async def save(conn: AsyncConnection, name: str, logo: str | None, drop_logo: bool) -> None:
    """A new name; a new logo (its /media/ path), or none with `drop_logo`, or the same."""
    await conn.execute("update install set name = %s", (check_name(name),))
    if logo or drop_logo:
        await conn.execute("update install set logo = %s", (logo or None,))


async def setup(conn: AsyncConnection, email: str, currency: str, timezone: str, name: str) -> str:
    """The first operator, the row and a passkey link (its token), in the caller's transaction.
    The operator's own organisation takes the site's name."""
    name = check_name(name)
    if currency not in CURRENCIES:
        raise SetupError("Choose a currency.")
    if timezone not in ZONES:
        raise SetupError("Choose a timezone.")
    await conn.execute("select pg_advisory_xact_lock(hashtext('promoreel-install'))")
    cur = await conn.execute("select 1 from install")
    if await cur.fetchone():
        raise SetUpAlreadyError
    try:
        user = await accounts.make_operator(conn, email)
    except accounts.AccountError as e:
        raise SetupError(str(e)) from None
    await conn.execute(
        "insert into install (currency, timezone, name) values (%s, %s, %s)",
        (currency, timezone, name),
    )
    await conn.execute("update orgs set name = %s where house", (name,))
    return await accounts.create_passkey_link(conn, user.id)
