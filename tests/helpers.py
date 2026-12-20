import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from datetime import date, timedelta
from uuid import UUID, uuid4

import httpx
import uvicorn
from fastapi import FastAPI
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel.accounts import User
from promoreel.screens import Screen, pair


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncGenerator[str]:
    """The app under uvicorn on a free port, lifespan and all; yields its base URL. For
    server-sent events, which httpx's ASGITransport can't stream, since it buffers responses.
    Copied from koi-market's tests/helpers.py."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                task.result()
                raise RuntimeError("uvicorn did not start")
            await asyncio.sleep(0.01)  # poll; the test timeout bounds it
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def paint(
    conn: AsyncConnection, slot: UUID, cells: dict[tuple[int, int], str]
) -> dict[str, UUID]:
    """Replace the slot's week with `cells` ((weekday, hour) -> kind name), by direct SQL; kinds
    are reused or made as needed (positions 2). Returns the kinds by name."""
    await conn.execute("delete from timetable where slot_id = %s", (slot,))
    ids: dict[str, UUID] = {}
    for name in set(cells.values()):
        cur = await conn.execute(
            "select id from dayparts where slot_id = %s and name = %s and archived_at is null",
            (slot, name),
        )
        row = (
            await cur.fetchone()
            or await (
                await conn.execute(
                    "insert into dayparts (slot_id, name, color, positions, price_day)"
                    " values (%s, %s, '#112233', 2, 100) returning id",
                    (slot, name),
                )
            ).fetchone()
        )
        assert row
        ids[name] = row[0]
    for (wd, h), name in cells.items():
        await conn.execute(
            "insert into timetable (slot_id, weekday, hour, daypart_id) values (%s, %s, %s, %s)",
            (slot, wd, h, ids[name]),
        )
    return ids


async def as_screen(conn: AsyncConnection, slot_id: UUID) -> None:
    """Make the slot a venue-screen slot, by direct SQL."""
    await conn.execute("update slots set placement = 'screen' where id = %s", (slot_id,))


async def pair_screen(conn: AsyncConnection, slot_id: UUID, venue_id: UUID | None = None) -> None:
    """Pair one screen to the slot, at place `venue_id`, by direct SQL."""
    await conn.execute(
        "insert into screens (slot_id, name, token_hash, venue_id) values (%s, 'Test', %s, %s)",
        (slot_id, uuid4().hex, venue_id),
    )


def days_of(
    week: dict[tuple[int, int], UUID], first: date, last: date
) -> dict[date, dict[int, UUID]]:
    """A weekly template expanded onto each date in [first, last]."""
    return {
        d: {h: dp for (wd, h), dp in week.items() if wd == d.weekday()}
        for d in (first + timedelta(i) for i in range((last - first).days + 1))
    }


async def house_hand(pool: AsyncConnectionPool, email: str = "hand@example.com") -> User:
    """An admin of the house organisation who isn't staff: an account holding both sides,
    advertiser and owner, as any organisation approved for both does."""
    from promoreel import accounts  # noqa: PLC0415

    async with pool.connection() as conn:
        h = await accounts.house(conn)
        assert h, "make an operator first: the house organisation is made with one"
        user = await accounts.get_user_by_email(conn, email)
        if user is None:
            user = await accounts._insert_user(conn, email, "")  # pyright: ignore[reportPrivateUsage]
        await conn.execute(
            "insert into org_members (org_id, user_id, role) values (%s, %s, 'admin')"
            " on conflict do nothing",
            (h.id, user.id),
        )
    return user


async def paired(conn: AsyncConnection, slot_id: UUID, name: str = "Till") -> tuple[Screen, str]:
    """A new screen of the slot, paired as its device would be once its code is claimed."""
    got = await pair(conn, slot_id, uuid4(), name)
    assert got
    return got


async def paired_over_http(
    http: httpx.AsyncClient, slot_id: UUID, name: str = "Till", app: FastAPI | None = None
) -> tuple[UUID, dict[str, str]]:
    """A device pairs over the routes: asks for a code, waits, and is answered with its token once
    the code is claimed, here straight through the app's pairings. Returns the screen's id and
    its auth header. `app` is for a client of `serve`; an ASGI client's own is found."""
    r = await http.post("/screen/pair")
    assert r.status_code == 200, r.text
    code, secret = r.json()["code"], r.json()["secret"]
    app = app or http._transport.app  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue, reportUnknownMemberType]
    assert await app.state.pairings.claim(code, slot_id, "test", name=name)
    r = await http.post("/screen/pair/wait", json={"code": code, "secret": secret})
    assert r.status_code == 200, r.text
    sid = r.json()["screen"]
    assert r.json()["name"] == f"{name} · {sid[:4].upper()}"  # its owner can look the ID up
    return UUID(sid), {"Authorization": f"Bearer {r.json()['token']}"}


SITE = {"Origin": "https://example.com"}  # the header of a page on `plays_on`'s site


async def plays_on(pool: AsyncConnectionPool, slot_id: UUID, host: str = "example.com") -> None:
    """The slot plays on a verified site (its own org's, if it has one), so its views, plays and
    answers count from `SITE`'s Origin."""
    async with pool.connection() as conn:
        cur = await conn.execute("select org_id from slots where id = %s", (slot_id,))
        row = await cur.fetchone()
        assert row
        if row[0] is None:  # a slot made without an owner organization
            cur = await conn.execute(
                "insert into orgs (name, side, status) values ('Sites', 'owner', 'active') "
                "returning id"
            )
            row = await cur.fetchone()
            assert row
        cur = await conn.execute(
            "insert into sites (org_id, host, token, added_at, verified_at) "
            "values (%s, %s, 't', now(), now()) on conflict (org_id, host) where removed_at is null do update"
            " set verified_at = coalesce(sites.verified_at, now()) returning id",
            (row[0], host),
        )
        site = await cur.fetchone()
        assert site
        await conn.execute(
            "insert into slot_sites (slot_id, site_id, added_at) values (%s, %s, now())"
            " on conflict do nothing",
            (slot_id, site[0]),
        )


async def set_up(pool: AsyncConnectionPool, user: User) -> None:
    """The user's organisation is past the setup wizard: it has a web slot, by direct SQL. The
    slot is ended, so no page shows it."""
    async with pool.connection() as conn:
        await conn.execute(
            "insert into slots (name, timezone, placement, status, org_id)"
            " select 'Old', 'UTC', 'page', 'ended', org_id from org_members where user_id = %s",
            (user.id,),
        )
