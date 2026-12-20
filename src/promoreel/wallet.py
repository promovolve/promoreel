"""An advertiser's wallet in stages, per IO and in all: 確保中 (waiting days and IOs not yet
answered), 確認中 (days under review, their full held amount), 支払済み and 返金済み. Own IOs
show no money and are left out. Reads only."""

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import accounts, deal, ios


@dataclass(frozen=True)
class WalletIo:
    io_id: UUID
    number: str
    owner: str
    slots: list[str]
    first: date | None
    last: date | None
    state: deal.State
    money: deal.AdvertiserMoney
    n_days: dict[str, int]  # keys: waiting, review, settled


@dataclass(frozen=True)
class Stages:
    held: int
    review: int
    refund_due: int
    refund_unknown: bool
    spent: int
    refunded: int
    n_held: int  # IOs with something held
    n_review: int  # days being checked
    n_spent: int  # settled days that kept something
    n_refunded: int  # IOs with something refunded


async def by_io(conn: AsyncConnection, advertiser_id: UUID, now: datetime) -> list[WalletIo]:
    """The advertiser's IOs that are not its own and not drafts, newest sent first."""
    out: list[WalletIo] = []
    for io in await ios.org_ios(conn, advertiser_id):
        own = io.owner_org_id == advertiser_id
        if io.advertiser_id != advertiser_id or own or io.status == "draft":
            continue
        owner = await accounts.org_name(conn, io.owner_org_id)
        days = await deal.money_days(conn, io.id)
        cur = await conn.execute(
            "select distinct s.name from io_lines l join slots s on s.id = l.slot_id"
            " where l.io_id = %s order by s.name",
            (io.id,),
        )
        slots = [r[0] for r in await cur.fetchall()]
        money = deal.advertiser_money(io, days)
        n = {"waiting": 0, "review": 0, "settled": 0}
        for d in days:
            n["review" if d.review else "waiting" if d.status == "waiting" else "settled"] += 1
        # ponytail: N+1 (a few queries per IO); batch when an advertiser has pages of IOs
        out.append(
            WalletIo(
                io.id, io.number or "", owner, slots,
                min((d.day for d in days), default=None),
                max((d.day for d in days), default=None),
                await deal.state_of(conn, io, now), money, n,
            )
        )  # fmt: skip
    return out


def stages(rows: list[WalletIo]) -> Stages:
    m = [r.money for r in rows]
    return Stages(
        held=sum(x.waiting for x in m),
        review=sum(x.review for x in m),
        refund_due=sum(x.refund_due for x in m),
        refund_unknown=any(x.refund_unknown for x in m),
        spent=sum(x.spent for x in m),
        refunded=sum(x.refunded for x in m),
        n_held=sum(x.waiting > 0 for x in m),
        n_review=sum(r.n_days["review"] for r in rows),
        n_spent=sum(x.spent_days for x in m),
        n_refunded=sum(x.refunded > 0 for x in m),
    )
