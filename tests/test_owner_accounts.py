"""An owner sets up its own Stripe account on Stripe's onboarding (a stub here)."""

import httpx
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts
from fake_stripe import FakeStripe
from helpers import set_up
from test_account_routes import login
from test_ios import _org  # pyright: ignore[reportPrivateUsage]
from test_org_routes import member
from test_payments import ui  # noqa: F401  # pyright: ignore[reportUnusedImport]


async def _owner(pool: AsyncConnectionPool, http: httpx.AsyncClient) -> accounts.User:
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
        await _org(conn, "r@example.com", "Mart", "owner", op)
        admin = await accounts.get_user_by_email(conn, "r@example.com")
    assert admin
    await login(pool, http, admin)
    return admin


async def test_an_admin_sets_up_stripe_and_returns_ready(
    pool: AsyncConnectionPool,
    ui: httpx.AsyncClient,
    fake: FakeStripe,  # noqa: F811
) -> None:
    await set_up(pool, await _owner(pool, ui))
    assert "Stripe: set it up to be paid" in (await ui.get("/payable")).text
    assert "Set up Stripe to sell" in (await ui.get("/")).text
    r = await ui.post("/payable/stripe")
    assert r.status_code == 303 and r.headers["location"].startswith(
        "https://connect.stripe.test/acct_"
    )
    create = dict(fake.calls)["v2.accounts.create"]
    assert create["identity"] == {"country": "jp"} and create["display_name"] == "Mart"
    assert create["idempotency_key"].startswith("promoreel-account-")
    made = [n for n in fake.names() if n.startswith(("v2.", "accounts.update"))]
    assert made == ["v2.accounts.create", "accounts.update", "v2.account_links.create"]
    update = dict(fake.calls)["accounts.update"]  # before the link: fixed once it exists
    assert update["settings"] == {"payouts": {"schedule": {"interval": "manual"}}}
    assert update["idempotency_key"] == create["idempotency_key"] + "-manual"
    assert "Continue on Stripe" in (await ui.get("/payable")).text
    fake.ready = True
    r = await ui.get("/payable/stripe")
    assert r.status_code == 303 and r.headers["location"] == "/payable"
    page = (await ui.get("/payable")).text
    assert "Stripe: ready" in page and 'href="https://dashboard.stripe.com/"' in page
    assert "Set up Stripe to sell" not in (await ui.get("/")).text


async def test_set_up_twice_makes_one_account(
    pool: AsyncConnectionPool,
    ui: httpx.AsyncClient,
    fake: FakeStripe,  # noqa: F811
) -> None:
    await _owner(pool, ui)
    a = await ui.post("/payable/stripe")
    b = await ui.post("/payable/stripe")
    assert a.headers["location"] == b.headers["location"]
    assert fake.names().count("v2.accounts.create") == 1
    assert fake.names().count("accounts.update") == 1


async def test_members_and_other_sites_cannot_start_it(
    pool: AsyncConnectionPool,
    ui: httpx.AsyncClient,
    fake: FakeStripe,  # noqa: F811
) -> None:
    admin = await _owner(pool, ui)
    r = await ui.post("/payable/stripe", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    await login(pool, ui, await member(pool, admin))
    assert (await ui.post("/payable/stripe")).status_code == 403
    assert (await ui.get("/payable/stripe")).status_code == 403
    assert fake.calls == []
