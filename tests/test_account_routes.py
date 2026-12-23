import html
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from uuid import UUID, uuid4

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, addresses, ads
from promoreel.accounts import User
from promoreel.app import create_app
from promoreel.media import Media
from promoreel.passkeys import NewCredential, save_credential
from promoreel.sessions import COOKIE
from fake_webauthn import credential, fake_webauthn
from helpers import house_hand, set_up
from fake_stripe import PAY

UI = "https://promoreel.test"


@asynccontextmanager
async def ui(db_url: str, schema: str, tmp: Path) -> AsyncGenerator[httpx.AsyncClient]:
    app = create_app(db_url, Media(tmp / "media", UI), schema=schema, webauthn=fake_webauthn(UI))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=UI, headers={"Origin": UI}
        ) as c:
            yield c


async def login(
    pool: AsyncConnectionPool, http: httpx.AsyncClient, user: User, next: str | None = None,
    cid: bytes | None = None,
) -> httpx.Response:
    """Saves a credential for the user and signs in with it; `next` as sign-in pages send it."""
    cid = cid or user.id.bytes
    async with pool.connection() as conn:
        await save_credential(conn, user.id, NewCredential(cid, b"key", 0))
    begin = (await http.post("/passkey/login/begin")).json()
    return await http.post(
        "/passkey/login/finish",
        json={
            "token": begin["token"],
            "credential": credential(begin["options"], cid),
            "next": next,
        },
    )


def running(page: str) -> list[tuple[str, str, str]]:
    """Home's IOs in progress as (link, name, status): "" for the link where it can't be
    opened."""
    table = page.split('<section class="running"')[1] if '<section class="running"' in page else ""
    return re.findall(
        r'<tr>.*?(?:<a class="name" href="([^"]*)">|<span class="name">)(.*?)</'
        r'.*?<td data-label="Status">(.*?)<',
        table.split("</section>")[0],
        re.S,
    )


def side_on(page: str) -> str:
    """The side the switch shows as the one you are on (its label, in the page's language)."""
    m = re.search(r'<span class="on" aria-current="true">(.*?)</span>', page)
    return m.group(1).split("<")[0].strip() if m else ""


def rows(page: str) -> list[tuple[str, str, str]]:
    """Home's rows as (link, label, count); a row without a link has "" for its link."""
    return re.findall(
        r'<li>(?:<a href="([^"]*)">|<span>)(.*?)</(?:a|span)>'
        r'.*?<span class="num total">(.*?)</span></li>',
        page,
        re.S,
    )


async def advertiser_admin(pool: AsyncConnectionPool, *, approve: bool = True) -> User:
    async with pool.connection() as conn:
        u = await accounts.sign_up(
            conn, email="taro@example.com", display_name="Taro", org_name="Demo Foods",
            side="advertiser",
        )  # fmt: skip
        if approve:
            m = await accounts.membership(conn, u.id)
            assert m
            op = await accounts.make_operator(conn, "op@example.com")
            await accounts.approve_org(conn, m[0].id, by=op)
    return u


async def test_login_sets_a_session_cookie_and_home_shows_the_org(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        r = await login(pool, http, u)
        assert (r.status_code, r.json()) == (200, {"redirect": "/"})
        cookie = r.headers["set-cookie"].lower()
        assert cookie.startswith(f"{COOKIE}=")
        assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
        assert "path=/" in cookie
        home = await http.get("/")
    assert home.status_code == 200
    assert "Demo Foods" in home.text


async def test_login_refuses_a_pending_org(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool, approve=False)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await login(pool, http, u)
    assert (r.status_code, r.json()) == (
        403,
        {"error": "Your organisation is waiting for approval."},
    )
    assert "set-cookie" not in r.headers


async def test_login_refuses_an_unknown_passkey(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        begin = (await http.post("/passkey/login/begin")).json()
        r = await http.post(
            "/passkey/login/finish",
            json={"token": begin["token"], "credential": credential(begin["options"], b"nope")},
        )
    assert (r.status_code, r.json()) == (401, {"error": "That passkey is not recognized."})


NOT_VERIFIED = (
    "Your passkey didn't check it's you (PIN, fingerprint or face). Use one that does.",
    "パスキーで本人確認（PIN・指紋・顔）ができませんでした。本人確認できるパスキーを使ってください。",
)


async def test_sign_in_without_user_verification_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    user = await advertiser_admin(pool)
    async with pool.connection() as conn:
        await save_credential(conn, user.id, NewCredential(b"key-no-pin", b"key", 0))
    async with ui(db_url, schema, tmp_path) as http:
        for lang, message in zip(("en", "ja"), NOT_VERIFIED, strict=True):
            http.headers["Accept-Language"] = lang
            begin = (await http.post("/passkey/login/begin")).json()
            assert begin["options"]["userVerification"] == "required"
            r = await http.post(
                "/passkey/login/finish",
                json={
                    "token": begin["token"],
                    "credential": credential(begin["options"], b"key-no-pin", uv=False),
                },
            )
            assert (r.status_code, r.json()) == (400, {"error": message})
            assert "set-cookie" not in r.headers
    async with pool.connection() as conn:
        assert await (await conn.execute("select count(*) from sessions")).fetchone() == (0,)


async def test_registration_without_user_verification_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        for lang, message in zip(("en", "ja"), NOT_VERIFIED, strict=True):
            http.headers["Accept-Language"] = lang
            begin = (await http.post("/passkey/register/begin", json=SIGNUP)).json()
            selection = begin["options"]["authenticatorSelection"]
            assert selection["userVerification"] == "required"
            r = await http.post(
                "/passkey/register/finish",
                json={
                    "token": begin["token"],
                    "credential": credential(begin["options"], b"hana", uv=False),
                },
            )
            assert (r.status_code, r.json()) == (400, {"error": message})
            assert "set-cookie" not in r.headers
    async with pool.connection() as conn:
        assert await (await conn.execute("select count(*) from credentials")).fetchone() == (0,)
        assert await accounts.get_user_by_email(conn, SIGNUP["email"]) is None


async def test_home_without_a_session_goes_to_login(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        r = await http.get("/")
    assert (r.status_code, r.headers["location"]) == (303, "/login")


async def test_the_operators_home_is_today(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Approvals under Needs you, days to check under Money; empty queues are left out."""
    await advertiser_admin(pool, approve=False)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        assert (await login(pool, http, op)).status_code == 200
        r = await http.get("/")
        ja = (await http.get("/", headers={"Accept-Language": "ja"})).text
    assert r.status_code == 200
    page = html.unescape(r.text)
    # staff hold the house's sides too: the switch, and the side in the title and by the heading
    assert "<title>Overview · Operator · Promoreel</title>" in page
    assert '<span class="quiet">Operator</span>' in page and 'class="sides' in page
    assert re.search(r"<h1>[A-Z][a-z]{2} \d{1,2}/\d{1,2} <span", page)  # the heading is the day
    assert '<a href="/" aria-current="page"><span>Overview</span></a>' in page
    assert rows(page) == [("/op/orgs", "Organisations waiting for approval", "1")]
    assert '<h2 id="needs">Needs you</h2>' in page
    assert '<h2 id="money">' not in page  # no day to check: the section isn't drawn
    assert "Nothing needs you today." not in page
    assert "承認待ちの組織" in ja and "なし" not in ja
    assert "<title>ホーム · 運営者 · Promoreel</title>" in ja


async def test_japanese_by_accept_language_and_cookie(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "ja"
        r = await http.get("/login")
        assert "<h1>サインイン</h1>" in r.text and '<html lang="ja">' in r.text
        phone = await http.get("/signup", headers={"User-Agent": "iPhone Mobile/15E148"})
        assert "スマートフォンには対応していません。パソコンかタブレットでお使いください。" in phone.text
        r = await http.get("/lang/en")
        assert (r.status_code, r.headers["location"]) == (303, "/")
        assert "lang=en" in r.headers["set-cookie"]
        r = await http.get("/login?sent=1")
        assert "<h1>Sign in</h1>" in r.text
        assert "once the operator approves your organisation" in r.text
        assert (await http.get("/lang/fr")).status_code == 404
        r = await http.get("/lang/ja?next=/login")  # back to the page it was asked from
        assert r.headers["location"] == "/login"
        for bad in ("//evil.example", "/\\evil.example", "/\tx", "https://evil.example"):
            assert (await http.get("/lang/ja", params={"next": bad})).headers["location"] == "/"


async def test_logout_ends_the_session(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        token = (await login(pool, http, u)).cookies[COOKIE]
        r = await http.post("/logout")
        assert (r.status_code, r.headers["location"]) == (303, "/login")
        assert (await http.get("/")).headers["location"] == "/login"
        http.cookies.set(COOKIE, token)  # the old cookie, kept: the session is gone
        assert (await http.get("/")).headers["location"] == "/login"


async def test_post_from_another_origin_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        r = await http.post("/logout", headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        del http.headers["Origin"]
        assert (await http.post("/logout")).status_code == 403
        assert (await http.post("/passkey/login/begin")).status_code == 403
        assert (await http.get("/")).status_code == 200


async def test_a_full_ceremonies_is_503(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(addresses, "MAX_PER_ADDRESS", 0)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await http.post("/passkey/login/begin")
    assert (r.status_code, r.json()) == (
        503,
        {"error": "Too many sign-ins in progress. Try again in a few minutes."},
    )


async def register(
    http: httpx.AsyncClient, body: dict[str, str], cid: bytes = b"new-passkey"
) -> httpx.Response:
    begin = (await http.post("/passkey/register/begin", json=body)).json()
    return await http.post(
        "/passkey/register/finish",
        json={"token": begin["token"], "credential": credential(begin["options"], cid)},
    )


SIGNUP = {
    "purpose": "signup", "email": "new@example.com", "display_name": "Hana",
    "org_name": "Demo Foods", "side": "advertiser",
}  # fmt: skip
GENERIC = {"error": "Something went wrong. Please try again."}


async def test_sign_up_then_wait_for_approval(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        assert (await http.get("/signup")).status_code == 200
        r = await register(http, SIGNUP, b"hana")
        assert (r.status_code, r.json()) == (200, {"redirect": "/login?sent=1"})
        assert "set-cookie" not in r.headers
        async with pool.connection() as conn:
            u = await accounts.get_user_by_email(conn, "new@example.com")
            assert u
            m = await accounts.membership(conn, u.id)
            assert m
            assert (m[0].name, m[0].side, m[0].status) == ("Demo Foods", "advertiser", "pending")
        begin = (await http.post("/passkey/login/begin")).json()
        r = await http.post(
            "/passkey/login/finish",
            json={"token": begin["token"], "credential": credential(begin["options"], b"hana")},
        )
    assert r.status_code == 403
    assert "waiting for approval" in r.json()["error"]


async def test_a_replayed_finish_makes_one_account(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        begin = (await http.post("/passkey/register/begin", json=SIGNUP)).json()
        done = {"token": begin["token"], "credential": credential(begin["options"], b"hana")}
        assert (await http.post("/passkey/register/finish", json=done)).status_code == 200
        again = await http.post("/passkey/register/finish", json=done)
    assert (again.status_code, again.json()) == (400, GENERIC)
    async with pool.connection() as conn:
        assert len(await accounts.list_orgs(conn)) == 1


async def test_sign_up_with_an_email_in_use(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Refused at begin, before a passkey is made; and at finish, should the email be taken
    in between."""
    await advertiser_admin(pool)
    in_use = {"error": "That email already has an account."}
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await http.post(
            "/passkey/register/begin", json={**SIGNUP, "email": " TARO@example.com"}
        )
        assert (r.status_code, r.json()) == (400, in_use)
        begin = (await http.post("/passkey/register/begin", json=SIGNUP)).json()
        async with pool.connection() as conn:
            await accounts.sign_up(
                conn, email=SIGNUP["email"], display_name="X", org_name="X", side="advertiser"
            )
        r = await http.post(
            "/passkey/register/finish",
            json={"token": begin["token"], "credential": credential(begin["options"], b"x")},
        )
    assert (r.status_code, r.json()) == (400, in_use)
    async with pool.connection() as conn:
        n = await (await conn.execute("select count(*) from credentials")).fetchone()
    assert n == (0,)  # the refused account saved no passkey


async def test_join_begin_refuses_a_used_link_and_an_email_in_use(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, u.id)
        assert m
        invite = await accounts.create_invite(conn, m[0].id, by=u)
    join = {"purpose": "join", "token": invite, "email": "h@example.com", "display_name": "H"}
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await http.post("/passkey/register/begin", json={**join, "email": u.email})
        assert (r.status_code, r.json()) == (400, {"error": "That email already has an account."})
        async with pool.connection() as conn:
            await accounts.accept_invite(conn, invite, email="b@example.com", display_name="B")
        r = await http.post("/passkey/register/begin", json=join)
    assert (r.status_code, r.json()) == (400, {"error": "This link is invalid or has expired."})


async def test_sign_up_checks_fields(db_url: str, schema: str, tmp_path: Path) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await http.post("/passkey/register/begin", json={**SIGNUP, "side": "agency"})
        assert (r.status_code, r.json()) == (400, {"error": "Fill in every required field."})
        r = await http.post("/passkey/register/begin", json={**SIGNUP, "org_name": "x" * 201})
        assert (r.status_code, r.json()) == (400, {"error": "One of the fields is too long."})
        r = await http.post("/passkey/register/finish", json={"token": "nope", "credential": {}})
        assert (r.status_code, r.json()) == (400, GENERIC)
        r = await http.post(
            "/passkey/register/begin", json=SIGNUP, headers={"Origin": "https://evil.test"}
        )
        assert r.status_code == 403


async def test_a_passkey_link_signs_the_operator_in(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        link = await accounts.create_passkey_link(conn, op.id)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        assert (await http.get(f"/link/{link}")).status_code == 200
        r = await register(http, {"purpose": "link", "token": link})
        assert (r.status_code, r.json()) == (200, {"redirect": "/passkey/added"})
        assert r.headers["set-cookie"].startswith(f"{COOKIE}=")
        gone = await http.get(f"/link/{link}")
    assert gone.status_code == 404
    assert "invalid or has expired" in gone.text


async def test_a_signup_whose_passkey_is_taken_makes_nothing(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with pool.connection() as conn:
        await save_credential(conn, u.id, NewCredential(b"taken", b"key", 0))
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await register(http, SIGNUP, b"taken")
    assert (r.status_code, r.json()) == (400, GENERIC)
    async with pool.connection() as conn:
        assert await accounts.get_user_by_email(conn, SIGNUP["email"]) is None
        assert {o.name for o in await accounts.list_orgs(conn)} == {"Demo Foods"}


async def test_a_join_whose_passkey_is_taken_leaves_the_invite_usable(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with pool.connection() as conn:
        await save_credential(conn, u.id, NewCredential(b"taken", b"key", 0))
        m = await accounts.membership(conn, u.id)
        assert m
        invite = await accounts.create_invite(conn, m[0].id, by=u)
    join = {"purpose": "join", "token": invite, "email": "h@example.com", "display_name": "H"}
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await register(http, join, b"taken")
    assert (r.status_code, r.json()) == (400, GENERIC)
    async with pool.connection() as conn:
        assert await accounts.get_user_by_email(conn, "h@example.com") is None
        assert await accounts.invite_org(conn, invite) is not None


async def test_a_foreign_origin_is_told_where_to_open_the_site(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers.update({"Accept-Language": "en", "Origin": "http://promoreel.test"})
        r = await http.post("/passkey/login/begin")
        assert (r.status_code, r.json()) == (
            403,
            {"error": f"Open this site at {UI} and try again."},
        )
        r = await http.post("/logout")
    assert r.status_code == 403
    assert f"Open this site at {UI} and try again." in r.text


async def test_staff_work_as_the_house_on_its_advertiser_and_owner_sides(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Staff switch between the operator side and the house organisation's two; the house
    isn't one of the market's organisations on 組織一覧."""
    b = await advertiser_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    await set_up(pool, op)  # the house, past its setup wizard
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, op)
        page = (await http.get("/op/orgs")).text
        assert 'class="sides' in page and accounts.HOUSE_NAME not in page.split("<main")[1]
        # the operator is named beside Promoreel; the switch holds only the house's two sides
        switch = page.split('class="sides"')[1].split("</div>")[0]
        assert 'class="role">運営者<' in page and "運営者" not in switch
        assert 'value="advertiser"' in switch and 'value="owner"' in switch
        for path in ("/ads", "/book", "/ios", "/slots", "/wallet", "/ios?side=advertiser"):
            assert (await http.get(path)).status_code == 200, path
        assert (await http.post("/account/side", data={"side": "advertiser"})).status_code == 303
        # testing as the house: its two sides on the switch, the operator in the account menu
        page = (await http.get("/")).text
        switch = page.split('class="sides"')[1].split("</div>")[0]
        assert 'value="operator"' not in switch and 'value="owner"' in switch
        assert 'name="side" value="operator"><button class="link">' in page
    async with ui(db_url, schema, tmp_path) as other:
        await login(pool, other, b)
        assert 'class="sides' not in (await other.get("/")).text  # one side: no switch
        assert (await other.get("/slots")).status_code == 403  # a side it doesn't hold
        assert (await other.get("/op/orgs")).status_code == 403


async def test_an_old_side_in_a_link_opens_the_saved_side(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """?side=retailer and ?side=brand are no sides any more: the page opens on the saved side."""
    await advertiser_admin(pool)
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        hand = await house_hand(pool)
        await set_up(pool, hand)
        await login(pool, http, hand)
        await http.post("/account/side", data={"side": "owner"})
        for old in ("retailer", "brand"):  # the sides before 0049
            r = await http.get(f"/?side={old}")
            assert r.status_code == 200 and side_on(r.text) in ("Owner", "オーナー")


async def test_a_page_of_another_held_side_opens_as_that_side(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """A tab left on one side keeps working after another tab switched: the page opens as
    its own side for that request, and the side the switch saved stays saved."""
    await advertiser_admin(pool)
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        hand = await house_hand(pool)
        await set_up(pool, hand)
        await login(pool, http, hand)
        await http.post("/account/side", data={"side": "advertiser"})
        page = (await http.get("/slots")).text  # an owner page, from an advertiser tab
        assert side_on(page) in ("Owner", "オーナー")  # the side you are on is filled
        assert 'name="side" value="advertiser"' in page  # the switch: pressing Advertiser saves it
        assert '<span class="quiet">' in (await http.get("/")).text  # more sides: whose day
        assert "lang/ja?next=/slots%3Fside%3Downer" in page
        assert 'href="/org/members?side=owner"' in page  # the menu keeps the side
        assert 'href="/payable"' in page and 'href="/wallet"' not in page
        assert (await http.post("/slots", data={"name": "X"})).status_code != 403
        page = (await http.get("/ios")).text
        assert side_on(page) in ("Advertiser", "広告主")
        assert 'name="side" value="owner"' in page and "def" not in side_on(page)
        home = (await http.get("/")).text  # still the side the switch saved
        assert side_on(home) in ("Advertiser", "広告主") and 'href="/wallet"' in home
        assert 'href="/?side=advertiser' not in home
        # the switch saves the side and opens its 今日
        made = await http.post("/account/side", data={"side": "owner"})
        assert made.headers["location"] == "/"
        assert side_on((await http.get("/")).text) in ("Owner", "オーナー")
        assert (await http.get("/?side=nobody")).status_code == 200  # not held: the saved side
        nope = await http.get("/nope")  # a wrong address: a page, under the header
        assert nope.status_code == 404 and 'class="sides' in nope.text
        assert "ホームへ戻る" in nope.text or "Back to Overview" in nope.text
        assert (await http.get("/api/nope")).json() == {"detail": "Not Found"}  # the API: JSON


async def _sent(m, send: bool = True):  # noqa: ANN001, ANN202
    """A line of 3 days from MON on Mart's page slot; sent at AT unless `send` is false."""
    from promoreel import ios  # noqa: PLC0415
    from test_ios import AT, MON  # noqa: PLC0415

    async def go(conn):  # noqa: ANN001, ANN202
        line = await ios.add_line(
            conn, m.advertiser.id, m.slot.id, m.version, "day", MON, 3, None, False, at=AT
        )
        if send:
            await ios.send(
                conn, m.advertiser.id, line.io_id, "W", "", "", {"price": "¥1"}, at=AT, stripe=PAY
            )
        return line.io_id

    return go


async def test_the_owners_home(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list
) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    from promoreel import earnings, ios  # noqa: PLC0415
    from promoreel.money import amount as yen  # noqa: PLC0415
    from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]  # noqa: PLC0415
    from test_ios import AT, market  # noqa: PLC0415
    from test_org_routes import member  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        io = await (await _sent(m))(conn)
    admin = await _user(pool, "r@example.com")
    await login(pool, ui_at, admin)
    page = html.unescape((await ui_at.get("/")).text)
    assert rows(page) == [
        (f"/inbox/{io}", "Needs your answer", "1 IO"),
    ]
    assert "Expires <span" in page  # the soonest deadline
    assert running(page) == [(f"/inbox/{io}", "Untitled", "Waiting for your answer")]
    today = '<p class="figure today zero"><span>Earned today</span><b>¥0</b>'
    assert today in page  # nothing airs today
    lead = '<p class="figure zero"><span>Still to come</span><b>¥0</b>'
    assert lead in page  # it sells: its money leads
    assert "Getting started" not in page  # it sells already
    as_admin = dict(ui_at.cookies)
    ui_at.cookies.clear()
    await login(pool, ui_at, await member(pool, admin))
    page = html.unescape((await ui_at.get("/")).text)
    assert rows(page) == [("", "Needs your answer", "1 IO")]  # a member can't open the inbox
    assert running(page) == [("", "Untitled", "Waiting for your answer")]  # nor the deal
    async with pool.connection() as conn:
        await ios.accept(conn, m.owner.id, io, {"price": "¥1"}, at=AT, stripe=PAY)
        money = await earnings.stages(conn, m.owner.id)
        cur = await conn.execute("select amount, fee from io_days where day = '2026-12-07'")
        amount, fee = await cur.fetchone() or (0, 0)
    clock[0] = datetime(2026, 12, 7, 3, tzinfo=UTC)  # MON, noon in Tokyo: on air
    page = html.unescape((await ui_at.get("/")).text)
    assert running(page) == [("", "Untitled", "On air")] and rows(page) == []
    # what today's airing brings it, after the fee
    assert f'<p class="figure today"><span>Earned today</span><b>{yen(amount - fee)}</b>' in page
    assert f"Total {yen(amount)} − fee {yen(fee)}" in page
    assert "Nothing needs you today." in page and '<h2 id="needs">' not in page
    assert f'<dt>Still to air</dt><dd class="nowrap">{yen(money.upcoming)}</dd>' in page
    assert '<div class="zero"><dt>Being checked</dt><dd class="nowrap">¥0</dd>' in page  # recedes
    assert '<a href="/payable">' in page
    assert '<section class="part now"' not in page  # nothing needs it: no section
    ui_at.cookies.clear()
    ui_at.cookies.update(as_admin)
    page = html.unescape((await ui_at.get("/")).text)
    assert running(page) == [(f"/inbox/{io}", "Untitled", "On air")]  # the admin: that deal
    clock[0] = datetime(2026, 12, 10, 3, tzinfo=UTC)  # after its 3 days: still to settle
    page = html.unescape((await ui_at.get("/")).text)
    assert running(page) == [(f"/inbox/{io}", "Untitled", "Settling")]
    assert '<p class="figure today zero"><span>Earned today</span><b>¥0</b>' in page


async def test_the_advertisers_home(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient, clock: list
) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    from promoreel import ios  # noqa: PLC0415
    from promoreel.money import amount as yen  # noqa: PLC0415
    from test_io_routes import _user  # pyright: ignore[reportPrivateUsage]  # noqa: PLC0415
    from test_ios import AT, market  # noqa: PLC0415

    m = await market(pool)
    async with pool.connection() as conn:
        declined = await (await _sent(m))(conn)
        await ios.decline(conn, m.owner.id, declined, "No room", at=AT, stripe=PAY)
        sent = await (await _sent(m))(conn)
        draft = await (await _sent(m, send=False))(conn)
    await login(pool, ui_at, await _user(pool, "b@example.com"))
    page = html.unescape((await ui_at.get("/")).text)
    assert rows(page) == [  # each about one IO: the row opens it
        (f"/ios/{draft}", "Unsent drafts", "1 IO"),
        (f"/ios/{declined}", "Declined or expired in the last 7 days", "1 IO"),
    ]
    # the IOs table: the one still going, with its status; not the declined one nor the draft
    assert running(page) == [(f"/ios/{sent}", "W", "Waiting for an answer")]
    held = f'<p class="figure"><span>Held for IOs</span><b>{yen(3000)}</b>'  # the sent IO's
    assert held in page and "Available" not in page  # the lead figure; no wallet balance
    assert 'class="notice advisory"' not in page  # a card on file: nothing to warn of
    assert '<dt>Refund due</dt><dd class="nowrap">¥' in page
    assert '<section class="part now" aria-labelledby="needs">' in page  # its own work stands out
    assert '<a href="/wallet">Wallet</a>' in page and "Make a creative" not in page
    count = '<span class="n" aria-hidden="true">2</span><span class="sr">2 need you</span>'
    assert "<span>IOs</span>" + count in page
    async with pool.connection() as conn:
        await conn.execute("delete from advertiser_cards")
    page = html.unescape((await ui_at.get("/")).text)  # no card: said first, with where to add one
    assert '<p class="notice advisory" data-lead="Note:">Add a card on Wallet first.' in page
    assert page.index("notice advisory") < page.index('id="money"')
    clock[0] = datetime(2026, 12, 9, 3, tzinfo=UTC)  # 8 days on: the decline is old news
    assert (f"/ios/{declined}", "Declined or expired in the last 7 days", "1 IO") not in rows(
        html.unescape((await ui_at.get("/")).text)
    )


async def test_first_steps_on_an_empty_home(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_slot_routes import owner_admin  # noqa: PLC0415

    b = await advertiser_admin(pool)
    async with pool.connection() as conn:
        await conn.execute("update users set display_name = '' where id = %s", (b.id,))
    r = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, b)
        page = html.unescape((await http.get("/")).text)
        assert rows(page) == [] and "Getting started" in page
        steps = [">Find a slot and book it<", ">Make a creative<", ">Send the IO to the owner<"]
        assert sorted(steps, key=page.index) == steps  # the place first, then what to put there
        assert "<li>Send the IO to the owner</li>" in page and "Done" not in page
        assert "Nothing needs you today." not in page  # the steps say what's next
        # no Stripe on this Promoreel: Wallet can't add a card, so nothing asks for one
        assert "notice advisory" not in page and "Available" not in page
        order = [page.index(x) for x in ('id="money"', "Getting started")]
        assert order == sorted(order)
        assert "Add a card" not in (await http.get("/book")).text
        http.cookies.clear()
        await login(pool, http, r)
        r = await http.get("/")  # an owner's first steps are the wizard's
    assert r.status_code == 303 and r.headers["location"] == "/start"


async def _slot_of(
    pool: AsyncConnectionPool, user: User, status: str = "pending", placement: str = "screen"
) -> str:
    from promoreel.slots import create_slot  # noqa: PLC0415

    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement=placement)  # type: ignore[arg-type]
        org = (await accounts.membership(conn, user.id))[0].id  # type: ignore[index]
        await conn.execute(
            "update slots set status = %s, org_id = %s where id = %s", (status, org, slot.id)
        )
        return str(slot.id)


async def test_home_and_slots_open_the_wizard_until_done(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from helpers import paired  # noqa: PLC0415
    from test_org_routes import member  # noqa: PLC0415
    from test_slot_routes import owner_admin  # noqa: PLC0415

    from promoreel.screens import remove  # noqa: PLC0415

    admin = await owner_admin(pool)
    hanako = await member(pool, admin)
    slot = await _slot_of(pool, admin, "active")
    for user in (hanako, admin):
        ui_at.cookies.clear()
        await login(pool, ui_at, user)
        for path in ("/", "/slots", "/slots?find=AB12"):
            r = await ui_at.get(path)
            assert r.status_code == 303 and r.headers["location"] == "/start", (user.email, path)
        r = await ui_at.get("/slots", headers={"HX-Request": "true"})  # a poll reloads
        assert r.headers.get("hx-refresh") == "true"
        assert (await ui_at.get(f"/slots/{slot}")).status_code == 200  # slot pages stay open
    async with pool.connection() as conn:
        screen, _ = await paired(conn, UUID(slot))
    r = await ui_at.get("/")
    assert r.status_code == 200
    assert "Getting started" not in html.unescape(r.text) and 'class="figure today' in r.text
    r = await ui_at.get("/slots")
    assert r.status_code == 200 and 'action="/slots"' in r.text  # the new-slot form
    async with pool.connection() as conn:  # the only screen removed: back to the wizard
        assert await remove(conn, UUID(slot), screen.id)
    r = await ui_at.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/start"
    assert (await ui_at.get("/slots")).status_code == 303


async def test_a_web_slot_is_setup_done(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    from test_slot_routes import owner_admin  # noqa: PLC0415

    admin = await owner_admin(pool)
    await login(pool, ui_at, admin)
    await _slot_of(pool, admin, "pending", "page")
    assert (await ui_at.get("/")).status_code == 200
    assert (await ui_at.get("/slots")).status_code == 200


async def test_help_explains_the_side_you_are_on_in_your_language(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """ヘルプ shows the side you are on; its contents open its sections, and both languages
    carry the same sections."""
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    hand = await house_hand(pool)
    seen: dict[tuple[str, str], list[str]] = {}
    async with ui(db_url, schema, tmp_path) as http:
        for who, sides in ((op, ("operator",)), (hand, ("owner", "advertiser"))):
            await login(pool, http, who)
            for side in sides:
                if who is hand:
                    await http.post("/account/side", data={"side": side})
                for lang in ("ja", "en"):
                    page = (await http.get("/help", headers={"Accept-Language": lang})).text
                    contents = re.findall(r'<li><a href="#([a-z]+)">', page)
                    assert contents and contents == re.findall(r'<section id="([a-z]+)">', page)
                    seen[side, lang] = contents
                assert '<a href="/help" aria-current="page"><span>' in page
    for side in ("operator", "owner", "advertiser"):
        assert seen[side, "ja"] == seen[side, "en"], side
    assert seen["owner", "en"] != seen["advertiser", "en"] != seen["operator", "en"]


async def test_a_page_you_cant_open_says_why_and_what_opens_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    b = await advertiser_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, b)
        page = (await http.get("/slots")).text
        assert "This page is for the Owner side, which your organisation doesn" in page
        assert '<a href="/org/members#side-request">Ask to add the Owner side</a>' in page
        assert '<a href="/">Back to Overview</a>' in page
        assert 'id="side-request"' in (await http.get("/org/members")).text
        page = (await http.get("/op/orgs")).text
        assert "This page is for the operator&#39;s staff." in page
        assert "side-request" not in page


async def test_help_opens_at_the_page_and_closes_back_to_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """ヘルプ opens in place of the page you are on, at its chapter; 閉じる goes back."""
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
    hand = await house_hand(pool)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, hand)
        page = (await http.get("/payable?side=owner&page=1")).text
        href = "/help?side=owner&amp;back=%2Fpayable%3Fside%3Downer#earnings"  # no page=1
        assert f'<a href="{href}">' in page
        helped = (await http.get("/help?side=owner&back=/payable?page=1")).text
        assert '<section id="earnings">' in helped  # the owner's help
        assert "「広告掲載申込」で" in helped
        assert '<a class="button plain" href="/payable?page=1">' in helped
        assert 'href="/help#' not in helped  # on ヘルプ, its link is itself
        far = (await http.get("/help?back=//elsewhere.example")).text
        assert '<a class="button plain" href="/">' in far  # never off the site
        assert 'class="button plain"' not in (await http.get("/help")).text  # nothing to close to
        advertiser = (await http.get("/wallet?side=advertiser")).text
        assert "back=%2Fwallet%3Fside%3Dadvertiser#wallet" in advertiser


async def test_staff_view_an_organisation_read_only_and_every_view_is_kept(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """閲覧: staff see an organisation's pages as its admin does; nothing sent is done."""
    b = await advertiser_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, b.id)
        assert m
        org = m[0]
        op = await accounts.make_operator(conn, "op@example.com")
        ad = await ads.create_ad(conn, org.id)
        before = await conn.execute("select count(*) from invites")
        invites = (await before.fetchone() or (0,))[0]
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, op)
        orgs = (await http.get("/op/orgs")).text
        assert f'action="/op/orgs/{org.id}/view"' in orgs
        row = orgs[orgs.index('<td data-label="Organisation name">Demo Foods') :]
        shown = re.sub("<[^>]+>", "", row[: row.index("</tr>")])  # 利用状況, as read
        assert "Members 1 · IOs sent 0Not used yet" in shown
        assert (await http.post(f"/op/orgs/{uuid4()}/view")).status_code == 404
        r = await http.post(f"/op/orgs/{org.id}/view")
        assert (r.status_code, r.headers["location"]) == (303, "/")
        home = (await http.get("/")).text
        assert "You are viewing Demo Foods as its admin sees it." in home
        # signing out here would sign out the staff member, not the organisation looked at
        assert 'action="/logout"' not in home
        assert 'href="/help' not in home  # the organisation's help, not staff's
        assert 'action="/view/end"' in home
        assert (await http.get("/wallet")).status_code == 200  # the advertiser's own pages
        # which ads there are, not how one is made: no way into the editor
        listed = (await http.get("/ads?side=advertiser")).text
        assert "Untitled" in listed and "/design/" not in listed
        editor = await http.get(f"/design/{ad.id}")
        assert editor.status_code == 403
        assert "The editor isn&#39;t shown while viewing." in editor.text
        refused = await http.post("/org/invites", data={"role": "member"})
        assert refused.status_code == 403
        assert "You are only viewing Demo Foods: nothing can be changed." in refused.text
        assert "End it to work as the operator" in (await http.get("/op/orgs")).text
        r = await http.post("/view/end")
        assert (r.status_code, r.headers["location"]) == (303, "/op/orgs")
        page = (await http.get("/op/orgs")).text
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from invites")
        assert (await cur.fetchone() or (0,))[0] == invites  # the refused invite made nothing
    assert "Viewing only" not in page
    views = page[page.index("Views of organisations (1)") :]
    assert "op@example.com" in views and "Demo Foods" in views and "Still viewing" not in views


async def test_a_begin_with_no_client_address_does_not_500(
    db_url: str, schema: str, tmp_path: Path
) -> None:
    app = create_app(
        db_url, Media(tmp_path / "media", UI), schema=schema, webauthn=fake_webauthn(UI)
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        transport.client = None  # type: ignore[assignment]
        async with httpx.AsyncClient(
            transport=transport, base_url=UI, headers={"Origin": UI}
        ) as http:
            assert (await http.post("/passkey/login/begin")).status_code == 200


async def test_a_rejected_org_signs_in_to_apply_again(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool, approve=False)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, taro.id)
        assert m
        op = await accounts.make_operator(conn, "op@example.com")
        await accounts.reject_org(conn, m[0].id, by=op, reason="Name unclear")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        assert (await login(pool, http, taro)).status_code == 200
        r = await http.get("/")
        assert (r.status_code, r.headers["location"]) == (303, "/apply")
        r = await http.get("/slots")
        assert (r.status_code, r.headers["location"]) == (303, "/apply")
        page = html.unescape((await http.get("/apply")).text)
        assert "Your organisation was not approved." in page and "Name unclear" in page
        assert 'name="org_name" value="Demo Foods"' in page
        r = await http.post("/apply", data={"org_name": " Better Foods "})
        assert (r.status_code, r.headers["location"]) == (303, "/login?sent=1")
        async with pool.connection() as conn:
            m = await accounts.membership(conn, taro.id)
            assert m and (m[0].status, m[0].name, m[0].reject_reason) == (
                "pending", "Better Foods", ""
            )
        r = await http.get("/")
        assert (r.status_code, r.headers["location"]) == (303, "/login")  # waiting, as at sign-up


async def test_a_rejected_member_sees_the_reason_and_no_form(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    taro = await advertiser_admin(pool, approve=False)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, taro.id)
        assert m
        op = await accounts.make_operator(conn, "op@example.com")
        await accounts.reject_org(conn, m[0].id, by=op, reason="Name unclear")
        await conn.execute("update org_members set role = 'member'")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, taro)
        page = html.unescape((await http.get("/apply")).text)
        assert "Name unclear" in page and 'name="org_name"' not in page
        assert (await http.post("/apply", data={"org_name": "X"})).status_code == 403


async def test_only_the_owner_side_opens_the_wizard(
    pool: AsyncConnectionPool, ui_at: httpx.AsyncClient
) -> None:
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
    await login(pool, ui_at, await house_hand(pool))  # both sides, nothing set up
    assert (await ui_at.get("/?side=advertiser")).status_code == 200
    r = await ui_at.get("/?side=owner")
    assert r.status_code == 303 and r.headers["location"] == "/start"


async def test_a_phone_finishes_a_passkey_link(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await advertiser_admin(pool)
    async with pool.connection() as conn:
        link = await accounts.create_passkey_link(conn, u.id)
        await save_credential(conn, u.id, NewCredential(b"older", b"key", 0))  # its device unknown
    async with ui(db_url, schema, tmp_path) as http, ui(db_url, schema, tmp_path) as other:
        http.headers["Accept-Language"] = "en"
        http.headers["User-Agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148"
        assert '<body class="phone">' in (await http.get(f"/link/{link}")).text
        r = await register(http, {"purpose": "link", "token": link})
        assert r.json() == {"redirect": "/passkey/added"}
        added = await http.get("/passkey/added")
        mac = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1.15"}
        listed = (await http.get("/account/passkeys", headers=mac)).text
        assert ">iPhone<" in listed and ">—<" in listed  # the phone's; the first one's unknown
        assert added.status_code == 200 and '<body class="phone">' in added.text
        assert "This device now has a passkey." in added.text and 'href="/"' in added.text
        again = await http.get(f"/link/{link}")  # one use: said, on a phone too
        assert again.status_code == 404 and '<body class="phone">' in again.text
        r = await other.get("/passkey/added")  # not signed in: to sign-in
        assert r.status_code == 303 and r.headers["location"].startswith("/login")


async def test_the_passkey_link_shows_as_a_qr(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, await advertiser_admin(pool))
        assert "data-qr" not in (await http.get("/account/passkeys")).text
        page = (await http.post("/account/passkeys/link")).text
        link = re.search(r'<input readonly size="60" value="([^"]+)"', page)
        assert link and f'data-qr="{link[1]}"' in page  # the very link, as a QR
        assert '<script type="module" src="/static/design/qr.js"></script>' in page
        assert "Scan with your phone, or open this link on the other device:" in page


async def test_sign_up_says_a_phone_can_keep_the_passkey(
    db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "ja"
        assert "スマートフォンに保存" in (await http.get("/signup")).text
