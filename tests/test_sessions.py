from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, sessions
from promoreel.accounts import User, token_hash

T0 = datetime(2026, 1, 1, tzinfo=UTC)


async def _admin(conn: AsyncConnection) -> User:
    return await accounts.sign_up(
        conn, email="a@example.com", display_name="A", org_name="Org", side="advertiser"
    )


async def _operator(conn: AsyncConnection) -> User:
    return await accounts.make_operator(conn, "op@example.com")


async def _approve(conn: AsyncConnection, user: User) -> None:
    m = await accounts.membership(conn, user.id)
    assert m
    op = await _operator(conn)
    await accounts.approve_org(conn, m[0].id, by=op)


async def test_a_session_resolves_until_idle_for_14_days(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await _admin(conn)
        await _approve(conn, u)
        tok = await sessions.create(conn, u.id, at=T0)
        s = await sessions.resolve(conn, tok, at=T0 + timedelta(days=13))
        assert s and s.user.id == u.id and s.org and s.role == "admin" and s.token == tok
        assert await sessions.resolve(conn, tok, at=T0 + timedelta(days=27, seconds=1)) is None


async def test_a_session_ends_90_days_after_sign_in(pool: AsyncConnectionPool) -> None:
    assert sessions.MAX_AGE == timedelta(days=90)
    async with pool.connection() as conn:
        u = await _admin(conn)
        await _approve(conn, u)
        tok = await sessions.create(conn, u.id, at=T0)
        for day in range(1, 90):  # used daily, so never idle
            assert await sessions.resolve(conn, tok, at=T0 + timedelta(days=day)), day
        assert await sessions.resolve(conn, tok, at=T0 + timedelta(days=90, seconds=1)) is None


async def test_only_the_hash_is_stored(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await _admin(conn)
        tok = await sessions.create(conn, u.id)
        cur = await conn.execute("select token_hash from sessions")
        assert await cur.fetchall() == [(token_hash(tok),)]


async def test_a_pending_org_or_removed_member_resolves_to_none(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await _admin(conn)
        tok = await sessions.create(conn, u.id)
        assert await sessions.resolve(conn, tok) is None
        await _approve(conn, u)
        assert await sessions.resolve(conn, tok)
        m = await accounts.membership(conn, u.id)
        assert m
        inv = await accounts.create_invite(conn, m[0].id, by=u)
        mem = await accounts.accept_invite(conn, inv, email="m@example.com", display_name="M")
        mtok = await sessions.create(conn, mem.id)
        assert await sessions.resolve(conn, mtok)
        await accounts.remove_member(conn, m[0].id, mem.id, by=u)
        assert await sessions.resolve(conn, mtok) is None


async def test_end(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await _admin(conn)
        await _approve(conn, u)
        tok = await sessions.create(conn, u.id)
        assert await sessions.resolve(conn, tok)
        await sessions.end(conn, tok)
        assert await sessions.resolve(conn, tok) is None


async def test_an_operator_session_has_the_house(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await _operator(conn)
        s = await sessions.resolve(conn, await sessions.create(conn, op.id))
        assert (
            s
            and s.user.operator
            and s.org
            and s.org.name == "Promoreel House"
            and s.role == "admin"
        )


async def test_the_session_keeps_its_side_and_falls_back_when_it_is_gone(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        op = await _operator(conn)
        tok = await sessions.create(conn, op.id)
        s = await sessions.resolve(conn, tok)
        # staff hold the operator side first, then the house organisation's two
        assert s and s.sides == ("operator", "advertiser", "owner") and s.side == "operator"
        await sessions.set_side(conn, tok, "owner")
        s = await sessions.resolve(conn, tok)
        assert s and s.side == "owner"
        # a side the account no longer has falls back to the first it has
        u = await _admin(conn)
        await _approve(conn, u)
        utok = await sessions.create(conn, u.id)
        await conn.execute(
            "update sessions set side = 'owner' where token_hash = %s", (token_hash(utok),)
        )
        s = await sessions.resolve(conn, utok)
        assert s and s.side == "advertiser" and s.sides == ("advertiser",)
        await conn.execute(
            "update sessions set side = 'operator' where token_hash = %s", (token_hash(tok),)
        )
        await conn.execute("update users set operator = false where id = %s", (op.id,))
        s = await sessions.resolve(conn, tok)
        assert s and s.side == "advertiser"
