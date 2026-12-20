"""What the browser look at the money pages showed."""

import re

import httpx
from psycopg_pool import AsyncConnectionPool

from conftest import FIXED
from promoreel.ios import accept
from fake_stripe import PAY
from test_account_routes import login
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import MON, _sent, market  # pyright: ignore


def _unlabelled(page: str) -> list[str]:
    return re.findall(r"<td(?![^>]*data-label)[^>]*>", page)


async def test_wallet_has_a_title_and_every_money_cell_is_labelled(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 2)])
        await accept(conn, m.owner.id, io.id, {"price": "¥1"}, FIXED, stripe=PAY)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    ui_at.headers["Accept-Language"] = "ja"
    wallet = (await ui_at.get("/wallet")).text
    assert "<title>ウォレット · Promoreel</title>" in wallet
    assert _unlabelled(wallet) == []
    assert _unlabelled((await ui_at.get(f"/ios/{io.id}")).text) == []
    ui_at.cookies.clear()
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    payable = (await ui_at.get("/payable")).text
    assert "<td" in payable and _unlabelled(payable) == []
    assert _unlabelled((await ui_at.get(f"/inbox/{io.id}")).text) == []
