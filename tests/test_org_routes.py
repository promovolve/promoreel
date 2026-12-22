import asyncio
import html
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts
from promoreel.accounts import User
from test_account_routes import UI, advertiser_admin, login, register, ui


async def member(
    pool: AsyncConnectionPool, admin: User, email: str = "hanako@example.com"
) -> User:
    async with pool.connection() as conn:
        m = await accounts.membership(conn, admin.id)
        assert m
        token = await accounts.create_invite(conn, m[0].id, by=admin)
        return await accounts.accept_invite(conn, token, email=email, display_name="Hanako")


async def invite(http: httpx.AsyncClient) -> str:
    r = await http.post("/org/invites")
    assert r.status_code == 200
    found = re.search(rf"{UI}/join/([\w-]+)", r.text)
    assert found and "Works once, for 24 hours." in r.text
    return found.group(1)


async def test_an_admin_invites_and_the_invitee_joins(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, admin)
        token = await invite(http)
        async with ui(db_url, schema, tmp_path) as guest:
            guest.headers["Accept-Language"] = "en"
            page = await guest.get(f"/join/{token}")
            assert page.status_code == 200 and "Demo Foods" in page.text
            assert "register:join" in page.text
            body = {"purpose": "join", "token": token, "email": "hanako@example.com",
                    "display_name": "Hanako"}  # fmt: skip
            r = await register(guest, body)
            assert r.status_code == 200 and "set-cookie" in r.headers
        members = await http.get("/org/members")
    assert "taro@example.com" in members.text and "hanako@example.com" in members.text
    assert '<th scope="col">Name</th>' in members.text
    assert """onsubmit='return confirm("Remove this member? Their account is deleted.")'""" in (
        members.text
    )


async def test_a_member_cannot_invite_or_remove(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    hanako = await member(pool, admin)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, hanako)
        assert (await http.get("/org/members")).status_code == 200
        assert (await http.post("/org/invites")).status_code == 403
        assert (await http.post(f"/org/members/{admin.id}/remove")).status_code == 403


async def test_remove_a_member_ends_their_session(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    hanako = await member(pool, admin)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as h2:
        await login(pool, http, admin)
        await login(pool, h2, hanako)
        r = await http.post(f"/org/members/{hanako.id}/remove")
        assert (r.status_code, r.headers["location"]) == (303, "/org/members")
        gone = await h2.get("/")
        assert (gone.status_code, gone.headers["location"]) == (303, "/login")
        http.headers["Accept-Language"] = "en"
        me = await http.post(f"/org/members/{admin.id}/remove")
        assert me.status_code == 400 and "You can't remove yourself." in html.unescape(me.text)


async def test_invite_from_another_origin_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, admin)
        r = await http.post("/org/invites", headers={"Origin": "https://evil.test"})
    assert r.status_code == 403
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from invites")
        assert (await cur.fetchone()) == (0,)


async def test_a_used_join_link_is_gone(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, admin.id)
        assert m
        token = await accounts.create_invite(conn, m[0].id, by=admin)
        await accounts.accept_invite(conn, token, email="h@example.com", display_name="H")
    async with ui(db_url, schema, tmp_path) as http:
        assert (await http.get(f"/join/{token}")).status_code == 404
        assert (await http.get("/join/nonsense")).status_code == 404


async def test_the_operator_sees_the_houses_members_page(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        assert (await http.get("/org/members")).status_code == 200  # the house's admin


async def _count(pool: AsyncConnectionPool, user: User) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from users where id = %s", (user.id,))
        row = await cur.fetchone()
        assert row
        return row[0]


async def test_an_admin_cannot_remove_another_orgs_user(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    async with pool.connection() as conn:
        other = await accounts.sign_up(
            conn, email="b@example.com", display_name="B", org_name="Other", side="advertiser"
        )
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, admin)
        r = await http.post(f"/org/members/{other.id}/remove")
        assert r.status_code == 303
    assert await _count(pool, other) == 1


async def test_remove_from_another_origin_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    hanako = await member(pool, admin)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, admin)
        r = await http.post(
            f"/org/members/{hanako.id}/remove", headers={"Origin": "https://evil.test"}
        )
    assert r.status_code == 403
    assert await _count(pool, hanako) == 1


async def test_an_admin_asks_for_the_other_side(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    hanako = await member(pool, admin)
    async with (
        ui(db_url, schema, tmp_path) as http,
        ui(db_url, schema, tmp_path) as plain,
        ui(db_url, schema, tmp_path) as house,
    ):
        for c in (http, plain, house):
            c.headers["Accept-Language"] = "en"
        await login(pool, http, admin)
        assert "Ask to also be an owner" in (await http.get("/org/members")).text
        r = await http.post(
            "/org/side-request", data={"side": "owner", "message": "We have screens"}
        )
        assert r.status_code == 200
        assert "Request sent. The operator will review it." in r.text
        assert "Your request is waiting for review." in r.text
        assert "Ask to also be an owner" not in r.text
        again = await http.post("/org/side-request", data={"side": "owner"})
        assert again.status_code == 400
        assert "A request is already waiting for review." in html.unescape(again.text)
        long = await http.post(
            "/org/side-request", data={"side": "owner", "message": "x" * 501}
        )
        assert long.status_code == 400 and "One of the fields is too long." in long.text
        bad = await http.post("/org/side-request", data={"side": "operator"})
        assert bad.status_code == 400
        await login(pool, plain, hanako)
        assert (
            await plain.post("/org/side-request", data={"side": "owner"})
        ).status_code == 403
        async with pool.connection() as conn:
            op = await accounts.make_operator(conn, "op@example.com")
        await login(pool, house, op)
        await house.post("/account/side", data={"side": "advertiser"})
        page = await house.get("/org/members")
        assert page.status_code == 200 and "Ask to also be" not in page.text


async def test_an_operator_is_not_removed_and_a_rejection_reason_is_shown(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        op2 = await accounts.make_operator(conn, "op2@example.com")
        m = await accounts.membership(conn, admin.id)
        assert m
        req = await accounts.request_side(conn, m[0], "owner", by=admin)
        await accounts.reject_side(conn, req.id, by=op, reason="No screens yet.")
    async with ui(db_url, schema, tmp_path) as house, ui(db_url, schema, tmp_path) as http:
        for c in (house, http):
            c.headers["Accept-Language"] = "en"
        await login(pool, house, op)
        await house.post("/account/side", data={"side": "advertiser"})
        page = await house.get("/org/members")
        assert f"/org/members/{op2.id}/remove" not in page.text
        r = await house.post(f"/org/members/{op2.id}/remove")
        assert r.status_code == 400 and "An operator can&#39;t be removed here." in r.text
        async with pool.connection() as conn:
            assert await accounts.get_user_by_email(conn, "op2@example.com")
        await login(pool, http, admin)
        page = await http.get("/org/members")
        assert "Your request was not approved: No screens yet." in page.text
        assert "Ask to also be an owner" in page.text


async def test_an_admin_leaves_and_stays(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool)
    hanako = await member(pool, taro)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as other:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, taro)
        assert 'href="/org/leave"' in (await http.get("/org/members")).text
        page = html.unescape((await http.get("/org/leave")).text)
        assert "14 days" in page and 'href="/help#account"' in page
        r = await http.post("/org/leave")
        assert (r.status_code, r.headers["location"]) == (303, "/")
        async with pool.connection() as conn:
            m = await accounts.membership(conn, taro.id)
            assert m and m[0].status == "closing" and m[0].closing_at
        assert 'action="/org/stay"' in (await http.get("/org/members")).text
        r = await http.post("/org/stay")
        assert (r.status_code, r.headers["location"]) == (303, "/")
        async with pool.connection() as conn:
            m = await accounts.membership(conn, taro.id)
            assert m and (m[0].status, m[0].closing_at) == ("active", None)
        await login(pool, other, hanako)
        assert (await other.get("/org/leave")).status_code == 403
        assert (await other.post("/org/leave")).status_code == 403


async def test_an_admin_changes_roles_and_one_admin_always_remains(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool)
    hanako = await member(pool, taro)

    async def role_of(user: User) -> str:
        async with pool.connection() as conn:
            m = await accounts.membership(conn, user.id)
            assert m
            return m[1]

    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as h2:
        for c in (http, h2):
            c.headers["Accept-Language"] = "en"
        await login(pool, http, taro)
        await login(pool, h2, hanako)
        of_taro, of_hanako = (f"/org/members/{u.id}/role" for u in (taro, hanako))
        assert (await h2.post(of_hanako, data={"role": "admin"})).status_code == 403
        page = (await http.get("/org/members")).text
        assert "Make admin" in page and "Make member" not in page  # not for the only admin
        only = await http.post(of_taro, data={"role": "member"})
        assert only.status_code == 400
        assert "An organisation needs at least one admin." in only.text
        assert (await http.post(of_hanako, data={"role": "operator"})).status_code == 400
        evil = {"Origin": "https://evil.test"}
        r = await http.post(of_hanako, data={"role": "admin"}, headers=evil)
        assert r.status_code == 403 and await role_of(hanako) == "member"

        r = await http.post(of_hanako, data={"role": "admin"})
        assert (r.status_code, r.headers["location"]) == (303, "/org/members")
        assert await role_of(hanako) == "admin"
        assert "Make member" in (await h2.get("/org/members")).text  # at once, still signed in
        assert (await h2.post(of_taro, data={"role": "member"})).status_code == 303
        assert await role_of(taro) == "member"
        assert (await http.post("/org/invites")).status_code == 403


async def test_roles_of_operators_and_other_orgs_stay(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await advertiser_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        op2 = await accounts.make_operator(conn, "op2@example.com")
    async with ui(db_url, schema, tmp_path) as house:
        house.headers["Accept-Language"] = "en"
        await login(pool, house, op)
        r = await house.post(f"/org/members/{op2.id}/role", data={"role": "member"})
        assert r.status_code == 400
        assert "An operator's role can't be changed here." in html.unescape(r.text)
        await house.post(f"/org/members/{admin.id}/role", data={"role": "member"})
    async with pool.connection() as conn:
        for user in (admin, op2):
            m = await accounts.membership(conn, user.id)
            assert m and m[1] == "admin"


async def test_an_admin_demoted_meanwhile_cannot_remove_the_last_one(
    pool: AsyncConnectionPool,
) -> None:
    taro = await advertiser_admin(pool)
    hanako = await member(pool, taro)  # sent the request while still an admin
    async with pool.connection() as conn:
        m = await accounts.membership(conn, taro.id)
        assert m
        with pytest.raises(accounts.AccountError, match="at least one admin"):
            await accounts.remove_member(conn, m[0].id, taro.id, by=hanako)


async def test_operators_are_made_and_revoked_by_operators_only(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    outsider = await advertiser_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        orgs = [await accounts.membership(conn, u.id) for u in (op, outsider)]
        assert orgs[0] and orgs[1]
        house, other = orgs[0][0].id, orgs[1][0].id
    staff = await member(pool, op, "staff@example.com")

    async def now(user: User) -> tuple[bool, str]:
        async with pool.connection() as conn:
            u, m = await accounts.get_user(conn, user.id), await accounts.membership(conn, user.id)
            assert u and m
            return u.operator, m[1]

    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as h2:
        for c in (http, h2):
            c.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        await login(pool, h2, staff)
        of_op, of_staff, of_outsider = (
            f"/org/members/{u.id}/operator" for u in (op, staff, outsider)
        )
        # an admin of the house is no operator, and can't become one alone
        async with pool.connection() as conn:
            await accounts.set_role(conn, house, staff.id, "admin")
        assert "Make operator" not in (await h2.get("/org/members")).text
        assert (await h2.post(of_staff, data={"operator": "yes"})).status_code == 403
        assert (await h2.post(of_op, data={"operator": "no"})).status_code == 403
        async with pool.connection() as conn:
            await accounts.set_role(conn, house, staff.id, "member")

        page = (await http.get("/org/members")).text
        assert "Make operator" in page and "Revoke operator" not in page  # the only one
        last = await http.post(of_op, data={"operator": "no"})
        assert last.status_code == 400 and "There must be at least one operator." in last.text
        no = await http.post(of_outsider, data={"operator": "yes"})
        assert no.status_code == 400 and "That user belongs to an organisation." in no.text
        assert (await http.post(of_staff, data={"operator": "x"})).status_code == 400
        evil = {"Origin": "https://evil.test"}
        r = await http.post(of_staff, data={"operator": "yes"}, headers=evil)
        assert r.status_code == 403 and await now(staff) == (False, "member")

        r = await http.post(of_staff, data={"operator": "yes"})
        assert (r.status_code, r.headers["location"]) == (303, "/org/members")
        assert await now(staff) == (True, "admin")
        assert "Revoke operator" in (await http.get("/org/members")).text

        # revoked while viewing an organisation: the view ends at once
        assert (await h2.get("/op/orgs")).status_code == 200
        async with pool.connection() as conn:
            cur = await conn.execute(
                "update sessions set viewing = %s where user_id = %s", (other, staff.id)
            )
            assert cur.rowcount
            await conn.execute(
                "insert into staff_views (staff_id, org_id) values (%s, %s)", (staff.id, other)
            )
        viewed = (await h2.get("/org/members")).text
        assert "Demo Foods" in viewed and "/org/leave" not in viewed  # an operator never leaves
        assert (await h2.get("/org/leave")).status_code == 303
        assert (await http.post(of_staff, data={"operator": "no"})).status_code == 303
        assert await now(staff) == (False, "admin")
        page = await h2.get("/org/members")
        assert page.status_code == 200 and "Demo Foods" not in page.text
        assert "/org/leave" not in page.text  # the house can't leave
        assert (await h2.get("/org/leave")).status_code == 303
        assert (await h2.get("/op/orgs")).status_code == 403
        async with pool.connection() as conn:
            cur = await conn.execute("select count(*) from staff_views where ended_at is null")
            assert await cur.fetchone() == (0,)
        assert (await http.post(f"/org/members/{staff.id}/remove")).status_code == 303
        assert await _count(pool, staff) == 0


async def test_a_member_removed_meanwhile_is_not_made_an_operator(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        m = await accounts.membership(conn, op.id)
        assert m
    staff = await member(pool, op, "staff@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        async with pool.connection() as conn:
            await accounts.remove_member(conn, m[0].id, staff.id, by=op)
            press = asyncio.create_task(
                http.post(f"/org/members/{staff.id}/operator", data={"operator": "yes"})
            )
            await asyncio.sleep(0.3)  # pressed before the removal is saved
        r = await press
    assert r.status_code == 400 and "That person is no longer a member." in r.text
    async with pool.connection() as conn:
        assert await accounts.get_user_by_email(conn, "staff@example.com") is None


async def test_an_operator_made_during_a_demotion_is_an_admin(
    pool: AsyncConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        m = await accounts.membership(conn, op.id)
        assert m
    staff = await member(pool, op, "staff@example.com")
    making: list[asyncio.Task[None]] = []

    async def make() -> None:
        async with pool.connection() as conn:
            await accounts.make_operator(conn, staff.email)

    async with pool.connection() as conn:
        execute = conn.execute

        async def pressed_between(query: Any, params: Any = None) -> Any:
            """Make operator, after the demotion has read that they are none."""
            if query.startswith("update org_members"):
                making.append(asyncio.create_task(make()))
                await asyncio.sleep(0.3)
            return await execute(query, params)

        monkeypatch.setattr(conn, "execute", pressed_between)
        await accounts.set_role(conn, m[0].id, staff.id, "member")
        monkeypatch.undo()
    await making[0]
    async with pool.connection() as conn:
        user = await accounts.get_user(conn, staff.id)
        m = await accounts.membership(conn, staff.id)
        assert user and user.operator and m and m[1] == "admin"
