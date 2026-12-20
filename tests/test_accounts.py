from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts
from promoreel.accounts import AccountError, Side, User


async def _signup(
    conn: AsyncConnection,
    email: str = "taro@example.com",
    org: str = "Demo Foods",
    side: Side = "advertiser",
) -> User:
    return await accounts.sign_up(conn, email=email, display_name="Taro", org_name=org, side=side)


async def test_sign_up_makes_a_pending_org_with_its_admin(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await _signup(conn, email=" Taro@Example.COM ")
        assert u.email == "taro@example.com" and not u.operator
        m = await accounts.membership(conn, u.id)
        assert m
        org, role = m
        assert (org.name, org.side, org.status, role) == (
            "Demo Foods",
            "advertiser",
            "pending",
            "admin",
        )
        assert accounts.refusal(u, org, role) == "Your organisation is waiting for approval."


async def test_sign_up_refuses_an_email_in_use(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        await _signup(conn)
        with pytest.raises(AccountError, match="That email already has an account."):
            await _signup(conn, email="TARO@example.com ", org="Other")
        assert len(await accounts.list_orgs(conn)) == 1


async def test_sign_up_checks_its_fields(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        for bad in ("taro", "@x.com", "taro@"):
            with pytest.raises(AccountError, match="Enter an email address."):
                await _signup(conn, email=bad)
        with pytest.raises(AccountError, match="Fill in every required field."):
            await _signup(conn, org="  ")


async def test_approve_and_reject(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        a = await _signup(conn)
        b = await _signup(conn, email="b@example.com", org="Shop", side="owner")
        ma, mb = await accounts.membership(conn, a.id), await accounts.membership(conn, b.id)
        assert ma and mb
        org = await accounts.approve_org(conn, ma[0].id, by=op)
        assert org.status == "active" and accounts.refusal(a, org, "admin") is None
        with pytest.raises(AccountError, match="Already decided."):
            await accounts.approve_org(conn, ma[0].id, by=op)
        with pytest.raises(AccountError, match="Enter a reason."):
            await accounts.reject_org(conn, mb[0].id, by=op, reason="")
        org = await accounts.reject_org(conn, mb[0].id, by=op, reason="Not an owner")
        assert (org.status, org.reject_reason) == ("rejected", "Not an owner")
        assert accounts.refusal(b, org, "admin") is None  # signs in to apply again


async def test_list_orgs_puts_pending_first(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        old = await _signup(conn, email="a@example.com", org="Old")
        await conn.execute("update orgs set created_at = now() - interval '1 day'")
        mo = await accounts.membership(conn, old.id)
        assert mo
        await accounts.approve_org(conn, mo[0].id, by=op)
        await _signup(conn, email="b@example.com", org="Pending1")
        await _signup(conn, email="c@example.com", org="Pending2")
        await conn.execute(
            "update orgs set created_at = now() - interval '1 hour' where name = 'Pending1'"
        )
        names = [o.name for o in await accounts.list_orgs(conn)]
        assert names[:2] == ["Pending2", "Pending1"]
        assert names[2:] == ["Old"]  # not the house


async def test_make_operator(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        m0 = await accounts.membership(conn, op.id)
        assert op.operator and m0 and m0[0].name == "Promoreel House"
        assert accounts.refusal(op, None, None) is None
        assert (await accounts.make_operator(conn, "op@example.com")).id == op.id
        m = await _signup(conn)
        with pytest.raises(AccountError, match="That user belongs to an organisation."):
            await accounts.make_operator(conn, m.email)


async def test_make_operator_flags_an_existing_user_without_an_org(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        await conn.execute("insert into users (email) values ('x@example.com')")
        u = await accounts.make_operator(conn, "x@example.com")
        assert u.operator
        again = await accounts.get_user(conn, u.id)
        assert again and again.operator


async def test_passkey_link_works_once_within_a_day(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await _signup(conn)
        t = await accounts.create_passkey_link(conn, u.id)
        assert await accounts.peek_passkey_link(conn, t) == u
        assert await accounts.take_passkey_link(conn, t) == u
        with pytest.raises(AccountError, match="This link is invalid or has expired."):
            await accounts.take_passkey_link(conn, t)
        assert await accounts.peek_passkey_link(conn, t) is None
        old = await accounts.create_passkey_link(
            conn, u.id, at=datetime.now(UTC) - timedelta(hours=25)
        )
        assert await accounts.peek_passkey_link(conn, old) is None
        with pytest.raises(AccountError, match="This link is invalid or has expired."):
            await accounts.take_passkey_link(conn, old)


async def test_no_org_is_refused() -> None:
    u = User(uuid4(), "a@example.com", "A", False)
    assert accounts.refusal(u, None, None) == "This account has no organisation."


async def _org_id(conn: AsyncConnection, user: User):
    m = await accounts.membership(conn, user.id)
    assert m
    return m[0].id


async def test_invite_adds_a_member_once(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        admin = await _signup(conn)
        org_id = await _org_id(conn, admin)
        token = await accounts.create_invite(conn, org_id, by=admin)
        hanako = await accounts.accept_invite(
            conn, token, email="Hanako@example.com", display_name="Hanako"
        )
        assert hanako.email == "hanako@example.com"
        m = await accounts.membership(conn, hanako.id)
        assert m and m[0].id == org_id and m[1] == "member"
        with pytest.raises(AccountError, match="This link is invalid or has expired."):
            await accounts.accept_invite(conn, token, email="b@example.com", display_name="B")


async def test_invite_expires_after_a_day(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        admin = await _signup(conn)
        token = await accounts.create_invite(
            conn,
            await _org_id(conn, admin),
            by=admin,
            at=datetime.now(UTC) - timedelta(hours=25),
        )
        with pytest.raises(AccountError, match="This link is invalid or has expired."):
            await accounts.accept_invite(conn, token, email="h@example.com", display_name="H")
        assert await accounts.get_user_by_email(conn, "h@example.com") is None


async def test_invite_refuses_an_email_in_use(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        admin = await _signup(conn)
        token = await accounts.create_invite(conn, await _org_id(conn, admin), by=admin)
        with pytest.raises(AccountError, match="That email already has an account."):
            await accounts.accept_invite(
                conn, token, email="taro@example.com", display_name="Again"
            )
        other = await accounts.accept_invite(conn, token, email="h@example.com", display_name="H")
        assert other.email == "h@example.com"


async def test_remove_member(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        admin = await _signup(conn)
        org_id = await _org_id(conn, admin)
        token = await accounts.create_invite(conn, org_id, by=admin)
        hanako = await accounts.accept_invite(
            conn, token, email="hanako@example.com", display_name="Hanako"
        )
        await conn.execute(
            "insert into credentials (credential_id, user_id, public_key) values (%s, %s, %s)",
            (b"cred", hanako.id, b"key"),
        )
        await conn.execute(
            "insert into sessions (token_hash, user_id) values ('s', %s)", (hanako.id,)
        )
        with pytest.raises(AccountError, match="You can't remove yourself."):
            await accounts.remove_member(conn, org_id, admin.id, by=admin)
        await accounts.remove_member(conn, org_id, hanako.id, by=admin)
        assert await accounts.get_user(conn, hanako.id) is None
        for table in ("credentials", "sessions"):
            cur = await conn.execute(f"select count(*) from {table}")
            row = await cur.fetchone()
            assert row and row[0] == 0


async def test_remove_member_ignores_another_orgs_user(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        a = await _signup(conn)
        b = await _signup(conn, email="b@example.com", org="Other")
        await accounts.remove_member(conn, await _org_id(conn, a), b.id, by=a)
        assert await accounts.get_user(conn, b.id) == b


async def test_list_members_admins_first(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        admin = await _signup(conn, email="zed@example.com")
        org_id = await _org_id(conn, admin)
        for email in ("b@example.com", "a@example.com"):
            t = await accounts.create_invite(conn, org_id, by=admin)
            await accounts.accept_invite(conn, t, email=email, display_name="")
        members = await accounts.list_members(conn, org_id)
        assert [(m.user.email, m.role) for m in members] == [
            ("zed@example.com", "admin"),
            ("a@example.com", "member"),
            ("b@example.com", "member"),
        ]


async def test_an_operator_joins_the_house_which_holds_both_sides(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        m = await accounts.membership(conn, op.id)
        assert m
        org, role = m
        assert (org.name, org.side, org.status, role) == (
            "Promoreel House",
            "both",
            "active",
            "admin",
        )
        assert org.sides == ("advertiser", "owner") and org.has("advertiser") and org.has("owner")
        op2 = await accounts.make_operator(conn, "op2@example.com")
        m2 = await accounts.membership(conn, op2.id)
        assert m2 and m2[0].id == org.id  # one house
        again = await accounts.make_operator(conn, "op@example.com")  # idempotent
        assert again.id == op.id
        h = await accounts.house(conn)
        assert h and h.id == org.id


async def _approved(conn: AsyncConnection) -> tuple[accounts.Org, User, User]:
    op = await accounts.make_operator(conn, "op@example.com")
    admin = await _signup(conn)
    m = await accounts.membership(conn, admin.id)
    assert m
    return await accounts.approve_org(conn, m[0].id, by=op), admin, op


async def test_a_side_request_is_reviewed_like_an_organisation(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org, admin, op = await _approved(conn)
        assert org.sides == ("advertiser",)
        req = await accounts.request_side(
            conn, org, "owner", by=admin, message="We have screens"
        )
        assert (req.side, req.status, req.requested_by) == ("owner", "pending", admin.email)
        assert req.org_name == "Demo Foods"
        assert await accounts.count_pending(conn) == (0, 1)
        assert [r.id for r in await accounts.list_side_requests(conn)] == [req.id]
        with pytest.raises(AccountError, match="A request is already waiting for review."):
            await accounts.request_side(conn, org, "owner", by=admin)
        with pytest.raises(AccountError, match="Your organisation already has that side."):
            await accounts.request_side(conn, org, "advertiser", by=admin)
        latest = await accounts.latest_side_request(conn, org.id)
        assert latest and (latest.id, latest.status) == (req.id, "pending")
        assert (await accounts.approve_side(conn, req.id, by=op)).side == "both"
        with pytest.raises(AccountError, match="Already decided."):
            await accounts.approve_side(conn, req.id, by=op)
        latest = await accounts.latest_side_request(conn, org.id)
        assert latest and latest.status == "approved"
        assert await accounts.count_pending(conn) == (0, 0)


async def test_a_side_request_needs_an_approved_org_and_a_rejection_a_reason(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        pend = await _signup(conn, email="p@example.com", org="Pending Co")
        pm = await accounts.membership(conn, pend.id)
        assert pm
        with pytest.raises(AccountError, match="Only an approved organisation can ask."):
            await accounts.request_side(conn, pm[0], "owner", by=pend)
        org, admin, op = await _approved(conn)
        req = await accounts.request_side(conn, org, "owner", by=admin)
        with pytest.raises(AccountError, match="Enter a reason."):
            await accounts.reject_side(conn, req.id, by=op, reason="  ")
        done = await accounts.reject_side(conn, req.id, by=op, reason="No screens yet.")
        assert (done.status, done.reject_reason) == ("rejected", "No screens yet.")
        m = await accounts.membership(conn, admin.id)
        assert m and m[0].side == "advertiser"
        await accounts.request_side(conn, org, "owner", by=admin)  # may ask again


async def test_the_operator_suspends_with_a_reason_and_reinstates(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        a = await _signup(conn)
        m = await accounts.membership(conn, a.id)
        assert m
        await accounts.approve_org(conn, m[0].id, by=op)
        org = await accounts.suspend_org(conn, m[0].id, by=op, reason=" Fraud ")
        assert (org.status, org.reject_reason) == ("suspended", "Fraud")
        assert accounts.refusal(a, org, "admin") is None  # signs in, read-only
        org = await accounts.reinstate_org(conn, m[0].id, by=op)
        assert (org.status, org.reject_reason) == ("active", "")


async def test_suspend_needs_a_reason_and_an_active_org(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        a = await _signup(conn)
        m = await accounts.membership(conn, a.id)
        assert m
        with pytest.raises(AccountError, match="This organisation can't be suspended now."):
            await accounts.suspend_org(conn, m[0].id, by=op, reason="x")  # still pending
        await accounts.approve_org(conn, m[0].id, by=op)
        with pytest.raises(AccountError, match="Enter a reason."):
            await accounts.suspend_org(conn, m[0].id, by=op, reason=" ")
        with pytest.raises(AccountError, match="This organisation isn't suspended."):
            await accounts.reinstate_org(conn, m[0].id, by=op)
        house = await accounts.membership(conn, op.id)
        assert house
        with pytest.raises(AccountError, match="This organisation can't be suspended now."):
            await accounts.suspend_org(conn, house[0].id, by=op, reason="x")


async def test_apply_again_only_from_rejected(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        a = await _signup(conn)
        m = await accounts.membership(conn, a.id)
        assert m
        with pytest.raises(AccountError, match="Already decided."):
            await accounts.apply_again(conn, m[0].id, "Demo")  # pending
        await accounts.reject_org(conn, m[0].id, by=op, reason="No")
        with pytest.raises(AccountError, match="Fill in every required field."):
            await accounts.apply_again(conn, m[0].id, " ")
        org = await accounts.apply_again(conn, m[0].id, " Demo 2 ")
        assert (org.status, org.name, org.reject_reason) == ("pending", "Demo 2", "")
        assert [o.id for o in await accounts.list_orgs(conn)][0] == org.id  # waiting first


async def test_a_stopped_orgs_side_request_cant_be_approved(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        a = await _signup(conn)
        m = await accounts.membership(conn, a.id)
        assert m
        org = await accounts.approve_org(conn, m[0].id, by=op)
        req = await accounts.request_side(conn, org, "owner", by=a)
        await accounts.suspend_org(conn, org.id, by=op, reason="x")
        with pytest.raises(AccountError, match="This organisation can't take a side now."):
            await accounts.approve_side(conn, req.id, by=op)
