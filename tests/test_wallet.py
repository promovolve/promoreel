from datetime import timedelta

from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, ios, wallet
from promoreel.settlement import decide_review, pay_passed_days
from test_earnings import TUE, WED, to_review
from test_ios import MON, _sent, market
from test_settlement import TOKYO, _line  # pyright: ignore[reportPrivateUsage]
from fake_stripe import PAY


async def test_wallet_cards_sum_to_what_was_held(pool: AsyncConnectionPool) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op2@example.com")
        line = await _line(conn, m)  # accepted: MON settled, TUE part-refunded, WED in review
        now = TOKYO + timedelta(hours=24, minutes=5)
        await pay_passed_days(conn, now, stripe=PAY)
        await to_review(conn, line, TUE)
        await decide_review(conn, line, TUE, refund_pct=30, by=op, stripe=PAY)
        await to_review(conn, line, WED)
        await _sent(conn, m, [("day", MON + timedelta(14), 1)])  # pending, held 1,000
        gone = await _sent(conn, m, [("day", MON + timedelta(21), 2)])  # withdrawn, held 2,000
        await ios.withdraw(conn, m.advertiser.id, gone.id, now, stripe=PAY)
        own = await _sent(conn, m, [("day", MON + timedelta(28), 1)])
        await conn.execute("update ios set owner_org_id = advertiser_id where id = %s", (own.id,))
        rows = await wallet.by_io(conn, m.advertiser.id, now)
    s = wallet.stages(rows)
    assert s.held + s.review + s.spent + s.refunded == sum(r.money.held for r in rows)
    assert (s.held, s.review) == (1000, 1000) and s.refund_unknown and len(rows) == 3
    assert all(r.number != own.number for r in rows) and s.refunded >= 2000
