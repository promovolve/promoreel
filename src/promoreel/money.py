import re
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo

from promoreel import install

MAX = 999_999_999_999  # smallest units, well inside BIGINT
_AMOUNT = re.compile(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,15})(?:\.([0-9]{1,15}))?")
BAD_AMOUNT = "Enter a positive amount."


def parse_amount(text: str) -> int | None:
    """Blank is None (not offered); otherwise a positive amount in the installation's currency,
    as an integer of its smallest unit (cents, whole yen), at most MAX."""
    text = unicodedata.normalize("NFKC", text).strip()
    if not text:
        return None
    symbol, digits = install.CURRENCIES[install.CURRENCY]
    if install.CURRENCY == "JPY":
        text = text.removesuffix("円").rstrip()
    text = text.removeprefix(unicodedata.normalize("NFKC", symbol)).strip()
    m = _AMOUNT.fullmatch(text)
    if not m or len(frac := m[2] or "") > digits:
        raise ValueError(BAD_AMOUNT)
    n = int(m[1].replace(",", "") + frac.ljust(digits, "0"))
    if not 0 < n <= MAX:
        raise ValueError(BAD_AMOUNT)
    return n


def plain(minor: int | str | None) -> str:
    """For a form's box or a CSV: 12.50, 3360; what was typed stays as typed, none is blank."""
    if minor is None or isinstance(minor, str):
        return minor or ""
    digits = install.CURRENCIES[install.CURRENCY][1]
    return f"{minor / 10**digits:.{digits}f}"


def amount(minor: int) -> str:
    """¥3,360, $1,234.56; a real minus sign."""
    symbol, digits = install.CURRENCIES[install.CURRENCY]
    whole, frac = divmod(abs(minor), 10**digits)
    text = f"{symbol}{whole:,}" + (f".{frac:0{digits}d}" if digits else "")
    return f"−{text}" if minor < 0 else text


def local(at: datetime) -> datetime:
    """An instant on the installation's clock."""
    return at.astimezone(ZoneInfo(install.TIMEZONE))


def mdw(d: date | datetime) -> str:
    """M/D（曜）; an instant is read in the installation's timezone."""
    if isinstance(d, datetime):
        d = local(d)
    return f"{d.month}/{d.day}（{'月火水木金土日'[d.weekday()]}）"
