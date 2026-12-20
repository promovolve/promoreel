"""An advertiser saves its card on Stripe's page (a stub here: no test calls Stripe)."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, payments
from promoreel.app import create_app
from promoreel.media import Media
from promoreel.payments import Stripe, stripe_from_env
from fake_stripe import FakeStripe
from fake_webauthn import fake_webauthn
from test_account_routes import login
from test_ios import _org  # pyright: ignore[reportPrivateUsage]
from test_org_routes import member
from conftest import UI


@pytest.fixture
async def ui(
    db_url: str, schema: str, tmp_path: Path, fake: FakeStripe
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        db_url, Media(tmp_path / "media", UI), schema=schema, webauthn=fake_webauthn(UI),
        stripe=Stripe(fake, UI),
    )  # fmt: skip
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=UI,
            headers={"Origin": UI, "Accept-Language": "en"},
        ) as c:
            yield c


async def _advertiser(pool: AsyncConnectionPool, http: httpx.AsyncClient) -> accounts.User:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        await _org(conn, "b@example.com", "Foods", "advertiser", op)
        admin = await accounts.get_user_by_email(conn, "b@example.com")
    assert admin
    await login(pool, http, admin)
    return admin


async def _start(http: httpx.AsyncClient) -> str:
    r = await http.post("/wallet/card")
    assert r.status_code == 303 and r.headers["location"].startswith(
        "https://checkout.stripe.test/"
    )
    return r.headers["location"].rsplit("/", 1)[1]


async def test_an_admin_saves_a_card_and_the_return_works_once(
    pool: AsyncConnectionPool, ui: httpx.AsyncClient, fake: FakeStripe
) -> None:
    await _advertiser(pool, ui)
    page = (await ui.get("/wallet")).text
    assert "Card: none yet" in page and "Add a card" in page
    pid = await _start(ui)
    fake.finish(pid)
    r = await ui.get(f"/wallet/card?session={pid}")
    assert r.status_code == 303 and r.headers["location"] == "/wallet"
    page = (await ui.get("/wallet")).text
    assert "Card: VISA ••••4242" in page and "Change card" in page
    # a replayed return saves nothing; changing the card reuses the customer
    assert (await ui.get(f"/wallet/card?session={pid}")).status_code == 400
    pid2 = await _start(ui)
    assert fake.names().count("customers.create") == 1
    fake.finish(pid2, "1881")
    assert (await ui.get(f"/wallet/card?session={pid2}")).status_code == 303
    assert "VISA ••••1881" in (await ui.get("/wallet")).text


async def test_only_the_last_page_finished_by_this_advertiser_saves(
    pool: AsyncConnectionPool, ui: httpx.AsyncClient, fake: FakeStripe
) -> None:
    await _advertiser(pool, ui)
    old, new = await _start(ui), await _start(ui)
    fake.finish(old)
    assert (await ui.get(f"/wallet/card?session={old}")).status_code == 400  # superseded
    r = await ui.get(f"/wallet/card?session={new}")  # not finished on Stripe
    assert r.status_code == 400 and "Stripe didn&#39;t save a card." in r.text
    fake.finish(new)
    fake.pages[new].client_reference_id = "another org"
    assert (await ui.get(f"/wallet/card?session={new}")).status_code == 400
    for junk in ("", "cs_test_9", "x" * 500):
        assert (await ui.get("/wallet/card", params={"session": junk})).status_code == 400
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select count(*) from advertiser_cards where payment_method is not null"
        )
        assert (await cur.fetchone()) == (0,)


async def test_members_see_the_card_admins_change_it_and_other_sites_cannot(
    pool: AsyncConnectionPool, ui: httpx.AsyncClient, fake: FakeStripe
) -> None:
    admin = await _advertiser(pool, ui)
    r = await ui.post("/wallet/card", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and fake.pages == {}
    await login(pool, ui, await member(pool, admin))
    page = (await ui.get("/wallet")).text
    assert "Card: none yet" in page and "Add a card" not in page
    assert (await ui.post("/wallet/card")).status_code == 403 and fake.pages == {}


async def test_stripe_down_shows_a_page_and_saves_nothing(
    pool: AsyncConnectionPool, ui: httpx.AsyncClient, fake: FakeStripe
) -> None:
    await _advertiser(pool, ui)
    fake.down = True
    r = await ui.post("/wallet/card")
    assert r.status_code == 502 and "Couldn&#39;t reach Stripe. Try again." in r.text


async def test_no_key_no_cards(pool: AsyncConnectionPool, ui_bare: httpx.AsyncClient) -> None:
    await _advertiser(pool, ui_bare)
    assert "Card:" not in (await ui_bare.get("/wallet")).text
    assert (await ui_bare.post("/wallet/card")).status_code == 404


def test_the_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(payments.KEY_VAR, raising=False)
    assert stripe_from_env("http://localhost:8140") is None
    monkeypatch.setenv(payments.KEY_VAR, "pk_test_x")  # a publishable key is not a secret key
    with pytest.raises(ValueError, match="not a Stripe secret"):
        stripe_from_env("http://localhost:8140")
    monkeypatch.setenv(payments.KEY_VAR, "rk_live_x")
    with pytest.raises(ValueError, match="needs an https"):
        stripe_from_env("http://localhost:8140")
    assert stripe_from_env("https://promoreel.example") is not None


async def test_a_card_page_finished_after_suspension_saves_nothing(
    pool: AsyncConnectionPool, ui: httpx.AsyncClient, fake: FakeStripe
) -> None:
    await _advertiser(pool, ui)
    pid = await _start(ui)
    fake.finish(pid)
    async with pool.connection() as conn:
        await conn.execute("update orgs set status = 'suspended', reject_reason = 'x'")
    r = await ui.get(f"/wallet/card?session={pid}")
    assert r.status_code == 403
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select count(*) from advertiser_cards where card_brand is not null"
        )
        assert (await cur.fetchone()) == (0,)


async def test_an_admin_removes_the_card_unless_something_is_held(
    pool: AsyncConnectionPool, ui: httpx.AsyncClient, fake: FakeStripe
) -> None:
    admin = await _advertiser(pool, ui)
    pid = await _start(ui)
    fake.finish(pid)
    assert (await ui.get(f"/wallet/card?session={pid}")).status_code == 303
    async with pool.connection() as conn:
        m = await accounts.membership(conn, admin.id)
        assert m
        pm = await payments.card_for(conn, m[0].id)
        assert pm
        await conn.execute(  # an IO waiting for an answer holds money on the card
            "insert into ios (advertiser_id, owner_org_id, status) values (%s, %s, 'pending')",
            (m[0].id, m[0].id),
        )
    r = await ui.post("/wallet/card/remove")
    assert r.status_code == 409 and "Something is held on this card" in r.text
    assert pm[1] not in fake.detached
    async with pool.connection() as conn:
        await conn.execute("update ios set status = 'withdrawn'")
    r = await ui.post("/wallet/card/remove")
    assert (r.status_code, r.headers["location"]) == (303, "/wallet")
    assert "Card: none yet" in (await ui.get("/wallet")).text and pm[1] in fake.detached
