from uuid import UUID

import httpx
from psycopg_pool import AsyncConnectionPool

from promoreel import screens
from helpers import as_screen
from test_account_routes import login
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import make_slot, market


async def test_an_owner_finds_a_screen_by_the_id_it_shows(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    m = await market(pool)
    a, b, c = (UUID(f"abcd0000-0000-4000-8000-00000000000{i}") for i in (1, 2, 3))
    async with pool.connection() as conn:
        mine = [await make_slot(conn, m.owner, n) for n in ("Register", "Door")]
        theirs = await make_slot(conn, m.kiosk, "Gate")
        for slot, name, id_ in ((mine[0], "test", a), (mine[1], "test", b), (theirs, "x", c)):
            await as_screen(conn, slot.id)
            assert await screens.pair(conn, slot.id, id_, name)  # the id given at its claim
        await conn.execute("update screens set id = %s where id = %s", (UUID(int=7), b))
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    page = (await ui_at.get(f"/slots/{mine[0].id}/screens")).text
    assert f'id="screen-{a}"' in page and "ABCD" in page and screens.short(a) == "ABCD"
    r = await ui_at.get("/slots", params={"find": " abcd "})  # Kiosk's ABCD is not found
    opened = f"/slots/{mine[0].id}/screens#screen-{a}"
    assert (r.status_code, r.headers["location"]) == (303, opened)
    async with pool.connection() as conn:  # two of mine show 0000
        await conn.execute("update screens set id = %s where id = %s", (UUID(int=8), a))
    page = (await ui_at.get("/slots", params={"find": "0000"})).text
    assert f'href="/slots/{mine[0].id}/screens#screen-{UUID(int=8)}"' in page
    assert f'href="/slots/{mine[1].id}/screens#screen-{UUID(int=7)}"' in page
    for q in ("abcd", "zz", "", "%"):
        page = (await ui_at.get("/slots", params={"find": q})).text
        assert "No screen has that ID." in page
