from uuid import uuid4

import httpx
from psycopg_pool import AsyncConnectionPool

from test_account_routes import login
from test_inbox_routes import _sent  # pyright: ignore[reportPrivateUsage]
from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]
from test_ios import market

H = {"HX-Request": "true"}


async def test_htmx_is_loaded(pool: AsyncConnectionPool, ui_at: httpx.AsyncClient) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert '<script src="/static/htmx.min.js" defer></script>' in (await ui_at.get("/inbox")).text
    js = await ui_at.get("/static/htmx.min.js")
    assert js.status_code == 200
    assert 'version="4.0.2"' in js.text


async def test_a_lapsed_session_reloads_the_window(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _sent(pool, await market(pool))
    r = await ui_at.get(f"/inbox/{io}", headers=H)
    assert (r.status_code, r.headers["HX-Refresh"], r.text) == (200, "true", "")
    assert "location" not in r.headers


async def test_a_missing_io_reloads_the_window(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.get(f"/inbox/{uuid4()}", headers=H)
    assert (r.status_code, r.headers["HX-Refresh"]) == (200, "true")


async def test_a_plain_request_is_unchanged(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    await market(pool)
    r = await ui_at.get("/inbox")
    assert (r.status_code, r.headers["location"]) == (303, "/login?next=%2Finbox")
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    assert (await ui_at.get(f"/inbox/{uuid4()}")).status_code == 404


async def test_a_refused_htmx_post_shows_its_message(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    io = await _sent(pool, await market(pool))
    await login(pool, ui_at, await _user(pool, "r@example.com"))
    r = await ui_at.post(
        f"/inbox/{io}/decline", data={"reason": "No"}, headers={**H, "Origin": "http://elsewhere"}
    )
    assert r.status_code == 403 and "Open this site at" in r.text
    assert (r.headers["HX-Retarget"], r.headers["HX-Reswap"]) == ("body", "outerHTML")
    assert "HX-Refresh" not in r.headers
