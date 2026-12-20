"""The market's settings: Promoreel's fee and the reply deadline. Functions take `conn` and never
commit: the caller owns the transaction."""

from dataclasses import dataclass

from psycopg import AsyncConnection

from promoreel.i18n import TemplateError


class MoneyError(TemplateError):
    """User-facing: an English template (see TemplateError)."""


@dataclass(frozen=True)
class Settings:
    fee_pct: int
    deadline_h: int  # the offer deadline, in hours


async def settings(conn: AsyncConnection) -> Settings:
    cur = await conn.execute("select fee_pct, offer_deadline_h from market_settings")
    row = await cur.fetchone()
    assert row
    return Settings(*row)


async def set_settings(conn: AsyncConnection, fee_pct: int, deadline_h: int) -> None:
    if not 0 <= fee_pct <= 100:
        raise MoneyError("The fee is 0 to 100 %.")
    if deadline_h < 1:
        raise MoneyError("The deadline is at least 1 hour.")
    if deadline_h > 144:  # a card hold lasts about 7 days
        raise MoneyError("The deadline is at most 144 hours (6 days).")
    await conn.execute(
        "update market_settings set fee_pct = %s, offer_deadline_h = %s", (fee_pct, deadline_h)
    )
