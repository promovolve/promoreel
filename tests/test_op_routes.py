import html
from pathlib import Path
from uuid import UUID, uuid4

from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, ios, slots, venues
from helpers import paired, set_up
from test_account_routes import advertiser_admin, login, ui
from test_slot_routes import make_slot, owner_admin


async def operator(pool: AsyncConnectionPool) -> accounts.User:
    async with pool.connection() as conn:
        return await accounts.make_operator(conn, "op@example.com")


async def org_of(pool: AsyncConnectionPool, user: accounts.User) -> accounts.Org:
    async with pool.connection() as conn:
        m = await accounts.membership(conn, user.id)
    assert m
    return m[0]


async def test_the_operator_approves_and_the_admin_can_sign_in(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool, approve=False)
    org = await org_of(pool, taro)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as guest:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        page = await http.get("/op/orgs")
        assert page.status_code == 200
        assert "Demo Foods" in page.text and "taro@example.com" in page.text
        assert '<span>Organisations</span><span class="n" aria-hidden="true">1<' in page.text
        assert 'name="reason"' in page.text
        r = await http.post(f"/op/orgs/{org.id}/approve")
        assert (r.status_code, r.headers["location"]) == (303, f"/op/orgs?done=org:{org.id}")
        assert '<span>Organisations</span><span class="n"' not in (await http.get("/op/orgs")).text
        assert (await login(pool, guest, taro)).status_code == 200
        again = await http.post(f"/op/orgs/{org.id}/approve")
        assert again.status_code == 400 and "Already decided." in html.unescape(again.text)


async def test_reject_needs_a_reason_and_shows_it_at_sign_in(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool, approve=False)
    org = await org_of(pool, taro)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as guest:
        http.headers["Accept-Language"] = "en"
        guest.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        r = await http.post(f"/op/orgs/{org.id}/reject", data={"reason": ""})
        assert r.status_code == 400 and "Enter a reason." in html.unescape(r.text)
        r = await http.post(f"/op/orgs/{org.id}/reject", data={"reason": "Not an owner"})
        assert (r.status_code, r.headers["location"]) == (303, f"/op/orgs?done=org:{org.id}")
        assert (await login(pool, guest, taro)).status_code == 200  # to apply again
        page = html.unescape((await guest.get("/apply")).text)
        assert "Your organisation was not approved." in page and "Not an owner" in page


async def test_suspend_and_reinstate_on_the_organisations_page(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool)
    org = await org_of(pool, taro)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as guest:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        assert f'action="/op/orgs/{org.id}/suspend"' in (await http.get("/op/orgs")).text
        r = await http.post(f"/op/orgs/{org.id}/suspend", data={"reason": "x"})
        assert (r.status_code, r.headers["location"]) == (303, f"/op/orgs?done=org:{org.id}")
        page = html.unescape((await http.get(r.headers["location"])).text)
        assert "Suspended (reason: x)" in page and f'action="/op/orgs/{org.id}/reinstate"' in page
        assert f"Suspended {org.name} (reason: x)." in page
        assert (await login(pool, guest, taro)).status_code == 200  # a suspended org signs in
        r = await http.post(f"/op/orgs/{org.id}/reinstate")
        assert r.status_code == 303 and (await org_of(pool, taro)).status == "active"
        page = html.unescape((await http.get(r.headers["location"])).text)
        assert f"Reinstated {org.name}." in page and f"Approved {org.name}." not in page


async def test_a_suspended_org_sees_its_pages_but_changes_nothing(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    mart = await owner_admin(pool)
    org = await org_of(pool, mart)
    op = await operator(pool)
    sellable = f"select count(*) from slots s join orgs o on o.id = s.org_id where {ios.SELLABLE}"
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, mart)
        where = await make_slot(http)
        async with pool.connection() as conn:
            await conn.execute("update slots set status = 'active'")
            await paired(conn, UUID(where.rsplit("/", 1)[1]))  # past the setup wizard
            assert (await (await conn.execute(sellable)).fetchone()) == (1,)
            await accounts.suspend_org(conn, org.id, by=op, reason="Unpaid")
            assert (await (await conn.execute(sellable)).fetchone()) == (0,)  # not bookable
        page = html.unescape((await http.get("/slots")).text)
        assert "Suspended" in page and "Unpaid" in page and "Checkout" in page
        r = await http.post("/slots", data={"name": "X", "capacity": "1", "price_day": "1"})
        assert r.status_code == 403
        assert "Your organisation is suspended: nothing can be changed." in html.unescape(r.text)
        async with pool.connection() as conn:
            assert (await (await conn.execute("select count(*) from slots")).fetchone()) == (1,)
            await conn.execute("update orgs set status = 'closing', closing_at = now()")
        page = html.unescape((await http.get("/slots")).text)
        assert "<b>Leaving</b>" in page
        r = await http.post("/slots", data={"name": "X"})
        assert "Your organisation is leaving: nothing can be changed." in html.unescape(
            r.text
        )
        assert (await http.post("/logout")).status_code != 403


async def test_only_the_operator_sees_op_pages(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool)  # an admin, active
    org = await org_of(pool, taro)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as anon:
        r = await anon.get("/op/orgs")
        assert (r.status_code, r.headers["location"]) == (303, "/login?next=%2Fop%2Forgs")
        await login(pool, http, taro)
        assert (await http.get("/op/orgs")).status_code == 403
        for what, data in (("approve", None), ("reject", {"reason": "x"})):
            r = await http.post(f"/op/orgs/{org.id}/{what}", data=data)
            assert r.status_code == 403
    assert (await org_of(pool, taro)).status == "active"


async def test_approve_from_another_origin_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool, approve=False)
    org = await org_of(pool, taro)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        for origin in ({"Origin": "https://evil.test"}, {"Origin": ""}):
            r = await http.post(f"/op/orgs/{org.id}/approve", headers=origin)
            assert r.status_code == 403
        r = await http.post(f"/op/orgs/{org.id}/reject", headers={"Origin": "https://evil.test"})
        assert r.status_code == 403
    assert (await org_of(pool, taro)).status == "pending"


async def test_an_org_without_an_admin_still_lists(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool, approve=False)
    op = await operator(pool)
    async with pool.connection() as conn:
        await conn.execute("delete from users where id = %s", (taro.id,))
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        r = await http.get("/op/orgs")
    assert r.status_code == 200 and "Demo Foods" in r.text


async def pending_slot(pool: AsyncConnectionPool) -> tuple[accounts.User, slots.Slot]:
    r = await owner_admin(pool)
    org = await org_of(pool, r)
    async with pool.connection() as conn:
        await conn.execute("update orgs set name = 'Demo Drug' where id = %s", (org.id,))
        slot = await slots.create_org_slot(
            conn, org, slots.Terms("Checkout", "Asia/Tokyo", 2, 5000, None, None)
        )
    return r, slot


async def test_the_operator_approves_a_slot(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    r, slot = await pending_slot(pool)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as shop:
        http.headers["Accept-Language"] = "en"
        shop.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        page = await http.get("/op/slots")
        assert page.status_code == 200
        assert "Demo Drug" in page.text and "Checkout" in page.text and "¥5,000" in page.text
        assert "Waiting for approval (1)" in page.text
        res = await http.post(f"/op/slots/{slot.id}/approve")
        assert (res.status_code, res.headers["location"]) == (
            303,
            f"/op/slots?done=slot:{slot.id}",
        )
        assert '<span>Slots</span><span class="n"' not in (await http.get("/op/slots")).text
        again = await http.post(f"/op/slots/{slot.id}/approve")
        assert again.status_code == 400 and "Already decided." in html.unescape(again.text)
        await login(pool, shop, r)
        mine = await shop.get(f"/slots/{slot.id}")
        assert "Waiting for approval" not in mine.text and "Approved" in mine.text


async def test_slot_reject_needs_a_reason_and_the_owner_sees_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    r, slot = await pending_slot(pool)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as shop:
        http.headers["Accept-Language"] = "en"
        shop.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        res = await http.post(f"/op/slots/{slot.id}/reject", data={"reason": " "})
        assert res.status_code == 400 and "Enter a reason." in html.unescape(res.text)
        res = await http.post(f"/op/slots/{slot.id}/reject", data={"reason": "Too small"})
        assert (res.status_code, res.headers["location"]) == (
            303,
            f"/op/slots?done=slot:{slot.id}",
        )
        await login(pool, shop, r)
        assert "Rejected (reason: Too small)" in (await shop.get(f"/slots/{slot.id}")).text


async def test_only_the_operator_sees_op_slots(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    r, slot = await pending_slot(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, r)
        assert (await http.get("/op/slots")).status_code == 403
        for what, data in (("approve", None), ("reject", {"reason": "x"})):
            assert (await http.post(f"/op/slots/{slot.id}/{what}", data=data)).status_code == 403
    async with pool.connection() as conn:
        assert (await slots.org_slot(conn, slot.org_id, slot.id)).status == "pending"  # type: ignore


async def test_cross_site_slot_approve_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, slot = await pending_slot(pool)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        res = await http.post(
            f"/op/slots/{slot.id}/approve", headers={"Origin": "https://evil.test"}
        )
        assert res.status_code == 403
    async with pool.connection() as conn:
        assert (await slots.org_slot(conn, slot.org_id, slot.id)).status == "pending"  # type: ignore


async def test_the_operator_reviews_side_requests(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool)
    mart = await owner_admin(pool)
    async with pool.connection() as conn:
        org, mart_org = await org_of(pool, taro), await org_of(pool, mart)
        one = await accounts.request_side(
            conn, org, "owner", by=taro, message="We have screens"
        )
        two = await accounts.request_side(conn, mart_org, "advertiser", by=mart)
    op = await operator(pool)
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as guest:
        http.headers["Accept-Language"] = "en"
        guest.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        page = await http.get("/op/orgs")
        assert (
            "Requests to add a side" in page.text
            and '<span>Organisations</span><span class="n" aria-hidden="true">2<' in page.text
        )
        for text in ("Demo Foods", "We have screens", "taro@example.com"):
            assert text in page.text
        assert '<h2 id="sides">' in page.text
        assert '<a href="/op/orgs#sides">' in (await http.get("/")).text  # home opens the requests
        r = await http.post(f"/op/side-requests/{one.id}/approve")
        assert (r.status_code, r.headers["location"]) == (303, f"/op/orgs?done=side:{one.id}")
        assert "Advertiser and owner" in (await http.get("/op/orgs")).text
        await login(pool, guest, taro)
        assert "Owner" in (await guest.get("/")).text
        await guest.post("/account/side", data={"side": "owner"})
        r = await guest.get("/slots")  # its new side starts at the setup wizard
        assert (r.status_code, r.headers["location"]) == (303, "/start")
        assert (await guest.get("/start")).status_code == 200
        r = await http.post(f"/op/side-requests/{two.id}/reject", data={"reason": ""})
        assert r.status_code == 400 and "Enter a reason." in html.unescape(r.text)
        r = await http.post(
            f"/op/side-requests/{two.id}/reject", data={"reason": "No screens yet."}
        )
        assert (r.status_code, r.headers["location"]) == (303, f"/op/orgs?done=side:{two.id}")
        assert (await org_of(pool, mart)).side == "owner"


async def _en(pool, db_url, schema, tmp_path, stack):
    http = await stack.enter_async_context(ui(db_url, schema, tmp_path))
    http.headers["Accept-Language"] = "en"
    await login(pool, http, await operator(pool))
    return http


async def test_approve_says_what_it_did(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    org = await org_of(pool, await advertiser_admin(pool, approve=False))
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        r = await http.post(f"/op/orgs/{org.id}/approve")
        assert r.status_code == 303 and r.headers["location"] == f"/op/orgs?done=org:{org.id}"
        page = (await http.get(r.headers["location"])).text
        assert "Approved Demo Foods." in page and 'role="status"' in page


async def test_reject_says_the_reason_and_who_sees_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    org = await org_of(pool, await advertiser_admin(pool, approve=False))
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        form = (await http.get("/op/orgs")).text
        assert f'popovertarget="reject-{org.id}"' in form  # Reject opens the panel by it
        assert "It can&#39;t sign in" in form or "It can't sign in" in form  # what follows
        assert "The applicant will see this reason." in form
        r = await http.post(f"/op/orgs/{org.id}/reject", data={"reason": ""})
        assert r.status_code == 400 and "Enter a reason." in html.unescape(r.text)
        r = await http.post(f"/op/orgs/{org.id}/reject", data={"reason": "No company number"})
        page = (await http.get(r.headers["location"])).text
        assert "Rejected Demo Foods (reason: No company number)." in page


async def test_pending_orgs_come_first_and_decided_fold(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    await advertiser_admin(pool)  # Demo Foods, approved
    async with pool.connection() as conn:
        await accounts.sign_up(
            conn, email="new@example.com", display_name="N", org_name="New Co", side="advertiser"
        )
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        page = (await http.get("/op/orgs")).text
    assert "Waiting for approval" in page
    assert (
        page.index("New Co")
        < page.index("<h2>Approved and rejected")
        < page.index("Demo Foods")
    )
    assert "Not approved" not in page


async def test_a_done_id_that_names_nothing_shows_nothing(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack
    from uuid import uuid4

    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        for q in (f"org:{uuid4()}", "org:junk", f"side:{uuid4()}", "x", ""):
            r = await http.get(f"/op/orgs?done={q}")
            assert r.status_code == 200 and 'role="status"' not in r.text


async def test_side_request_approve_says_what_it_did(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    taro = await advertiser_admin(pool)
    async with pool.connection() as conn:
        one = await accounts.request_side(
            conn, await org_of(pool, taro), "owner", by=taro, message="screens"
        )
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        r = await http.post(f"/op/side-requests/{one.id}/approve")
        assert "Approved Demo Foods as an owner." in (await http.get(r.headers["location"])).text


async def test_a_refused_reject_reopens_its_row_with_one_alert(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    org = await org_of(pool, await advertiser_admin(pool, approve=False))
    async with pool.connection() as conn:
        await accounts.sign_up(
            conn, email="b@example.com", display_name="B", org_name="Other Co", side="advertiser"
        )
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        r = await http.post(f"/op/orgs/{org.id}/reject", data={"reason": "   "})
    assert r.status_code == 400
    assert f'id="reject-{org.id}" class="decide-panel" data-open' in r.text  # reopened
    assert r.text.count("data-open") == 1
    assert r.text.count("Enter a reason.") == 1
    assert ">   </textarea>" in r.text


async def test_decided_orgs_and_requests_show_their_reason(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    taro = await advertiser_admin(pool, approve=False)
    mart = await owner_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        await accounts.reject_org(conn, (await org_of(pool, taro)).id, by=op, reason="No number")
        q = await accounts.request_side(conn, await org_of(pool, mart), "advertiser", by=mart)
        await accounts.reject_side(conn, q.id, by=op, reason="No advertiser yet")
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        page = (await http.get("/op/orgs")).text
    assert "Rejected (reason: No number)" in page
    assert "Rejected (reason: No advertiser yet)" in page


async def _screen_slot(pool, name: str, placement: str, screens: int = 0) -> slots.Slot:
    r = await owner_admin(pool, f"{name.lower()}@example.com")
    async with pool.connection() as conn:
        slot = await slots.create_org_slot(
            conn,
            await org_of(pool, r),
            slots.Terms(name, "Asia/Tokyo", 1, 5000, None, None, placement),  # type: ignore
        )
        for i in range(screens):
            await conn.execute(
                "insert into screens (slot_id, name, token_hash) values (%s, 'S', %s)",
                (slot.id, f"h{name}{i}"),
            )
    return slot


async def test_a_pending_slot_shows_its_evidence(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    await _screen_slot(pool, "Front", "screen", 2)
    await _screen_slot(pool, "Blog", "page")
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        page = (await http.get("/op/slots")).text
    pending = page.split("<summary>Changes to")[0]
    wants = ("Mart", "Front", "Screen", "Web page", "Asia/Tokyo", "2 screens", "Approve")
    for want in wants:
        assert want in pending
    assert "Waiting for approval (2)" in pending and "<title>Slots" in page


async def test_slot_approve_and_reject_say_what_they_did(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    a = await _screen_slot(pool, "Front", "screen")
    b = await _screen_slot(pool, "Side", "screen")
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        r = await http.post(f"/op/slots/{a.id}/reject", data={"reason": "Blurry photo"})
        assert r.headers["location"] == f"/op/slots?done=slot:{a.id}"
        page = (await http.get(r.headers["location"])).text
        assert "Rejected Front (reason: Blurry photo)." in page and 'role="status"' in page
        r = await http.post(f"/op/slots/{b.id}/approve")
        assert "Approved Side." in (await http.get(r.headers["location"])).text
        for q in (f"slot:{uuid4()}", "slot:junk"):
            assert 'role="status"' not in (await http.get(f"/op/slots?done={q}")).text


async def test_a_refused_slot_reject_keeps_its_reason_in_the_row(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from contextlib import AsyncExitStack

    a = await _screen_slot(pool, "Front", "screen")
    await _screen_slot(pool, "Side", "screen")
    async with AsyncExitStack() as stack:
        http = await _en(pool, db_url, schema, tmp_path, stack)
        r = await http.post(f"/op/slots/{a.id}/reject", data={"reason": "  "})
    assert r.status_code == 400
    assert f'id="reject-{a.id}" class="decide-panel" data-open' in r.text
    assert r.text.count("data-open") == 1 and r.text.count("Enter a reason.") == 1
    assert ">  </textarea>" in r.text


async def test_the_owner_sees_the_same_words(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    r, slot = await pending_slot(pool)
    async with pool.connection() as conn:
        await slots.reject_slot(conn, slot.id, "Blurry photo")
    await set_up(pool, r)
    async with ui(db_url, schema, tmp_path) as shop:
        shop.headers["Accept-Language"] = "en"
        await login(pool, shop, r)
        page = (await shop.get("/slots")).text
    assert "Rejected (reason: Blurry photo)" in page and "Not approved" not in page


async def test_the_operator_edits_the_venue_types(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    owner = await owner_admin(pool)
    op = await operator(pool)
    async with pool.connection() as conn:
        kinds = {k.en: k.id for k in await venues.venue_kinds(conn)}
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as shop:
        http.headers["Accept-Language"] = shop.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        page = (await http.get("/op/venue-kinds")).text
        assert "学校" in page and 'value="School"' in page
        assert '#kinds"' in page  # ヘルプ opens at its chapter
        assert "Delete this venue type? Its venues are left with no type." in html.unescape(page)
        r = await http.post("/op/venue-kinds", data={"ja": "病院", "en": "Hospital"})
        assert (r.status_code, r.headers["location"]) == (303, "/op/venue-kinds")
        r = await http.post(f"/op/venue-kinds/{kinds['School']}",
                            data={"ja": "学校・大学", "en": "School or university"})  # fmt: skip
        assert r.status_code == 303
        assert (await http.post(f"/op/venue-kinds/{kinds['Office']}/delete")).status_code == 303
        for url in ("/op/venue-kinds", f"/op/venue-kinds/{kinds['Other']}"):
            r = await http.post(url, data={"ja": "病院", "en": " "})
            assert r.status_code == 400
            assert "A venue type needs a Japanese and an English name." in html.unescape(r.text)
        r = await http.post(f"/op/venue-kinds/{uuid4()}", data={"ja": "a", "en": "b"})
        assert r.status_code == 400 and "No such venue type." in r.text
        await login(pool, shop, owner)
        form = (await shop.get("/settings/venues")).text
        assert "Hospital" in form and "School or university" in form and "Office" not in form
        assert (await shop.get("/op/venue-kinds")).status_code == 403
        r = await shop.post("/op/venue-kinds", data={"ja": "x", "en": "x"})
        assert r.status_code == 403


async def test_the_operator_sees_each_site_change(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from datetime import UTC, datetime

    from promoreel import sites
    from test_ios import market  # pyright: ignore[reportPrivateUsage]

    m = await market(pool, sited=False)
    op = await operator(pool)
    at = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)  # 03:30 the next day in Tokyo
    async with pool.connection() as conn:
        by = await accounts.get_user_by_email(conn, "r@example.com")
        assert by
        s = await sites.add(conn, m.owner.id, "example.com", by, at)
        await sites.set_slot_sites(conn, m.owner.id, m.slot.id, {s.id}, by, at)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        page = html.unescape((await http.get("/op/slots")).text)
    assert "Changes to sites" in page
    row = page.split("Changes to sites")[1]
    assert "Ticked" in row and "example.com" in row and "Home" in row and "Mart" in row
    assert "X</td>" in row and "12/02 03:30" in row
