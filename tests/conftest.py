import asyncio
import os
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from promoreel import install
from promoreel.app import create_app
from promoreel.db import migrate, open_pool
from promoreel.media import Media
from promoreel.payments import Stripe
from fake_stripe import FakeStripe
from fake_webauthn import fake_webauthn

UI = "https://promoreel.test"
SETUP = "setup-code"  # the fixtures' PROMOREEL_SETUP_TOKEN


@pytest.fixture(autouse=True)
async def no_leaked_tasks():
    """Every test must leave nothing running."""
    yield
    await asyncio.sleep(0)
    leaked = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert not leaked, f"leaked tasks: {leaked}"


@pytest.fixture
def db_url() -> str:
    url = os.environ.get("PROMOREEL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("PROMOREEL_TEST_DATABASE_URL is not set: see README, Development")
    return url


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test runs in a JPY, Tokyo installation unless it says otherwise."""
    monkeypatch.setattr(install, "CURRENCY", "JPY")
    monkeypatch.setattr(install, "TIMEZONE", "Asia/Tokyo")
    monkeypatch.setattr(install, "NAME", "Promoreel")
    monkeypatch.setattr(install, "LOGO", "")
    monkeypatch.setattr(install, "LOADED", time.monotonic())  # read just now: no page reloads it


@asynccontextmanager
async def _schema(db_url: str, row: tuple[str, str] | None) -> AsyncIterator[str]:
    name = f"t_{uuid.uuid4().hex}"
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
        if row:  # set up, as the first-run page would have
            p = await open_pool(db_url, schema=name)
            try:
                await migrate(p)
                async with p.connection() as c:
                    await c.execute(
                        "insert into install (currency, timezone, name) "
                        "values (%s, %s, 'Promoreel')",
                        row,
                    )
            finally:
                await p.close()
        yield name
        await conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(name)))


@pytest.fixture
async def schema(db_url: str) -> AsyncIterator[str]:
    async with _schema(db_url, ("JPY", "Asia/Tokyo")) as name:
        yield name


@pytest.fixture
async def bare_schema(db_url: str) -> AsyncIterator[str]:
    """A fresh installation: not set up."""
    async with _schema(db_url, None) as name:
        yield name


@pytest.fixture
async def pool(db_url: str, schema: str) -> AsyncIterator[AsyncConnectionPool]:
    p = await open_pool(db_url, schema=schema)
    try:
        await migrate(p)
        yield p
    finally:
        await p.close()


FIXED = datetime(2026, 12, 1, 3, tzinfo=UTC)  # Tue 1 Dec 2026, 12:00 in Tokyo


@pytest.fixture
def clock() -> list[datetime]:
    """`ui_at`'s clock: FIXED unless a test moves it (`clock[0] = …`)."""
    return [FIXED]


@pytest.fixture
def fake() -> FakeStripe:
    return FakeStripe()


@asynccontextmanager
async def _client(
    db_url: str, schema: str, tmp_path: Path, clock: list[datetime], stripe: Stripe | None
) -> AsyncGenerator[httpx.AsyncClient]:
    app = create_app(
        db_url, Media(tmp_path / "media", UI), schema=schema, now=lambda: clock[0],
        webauthn=fake_webauthn(UI), stripe=stripe, setup_token=SETUP,
    )  # fmt: skip
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=UI,
            headers={"Origin": UI, "Accept-Language": "en"},
        ) as c:
            yield c


@pytest.fixture
async def ui_at(
    db_url: str, schema: str, tmp_path: Path, clock: list[datetime], fake: FakeStripe
) -> AsyncIterator[httpx.AsyncClient]:
    """Like `ui` in test_account_routes, but the app's clock is FIXED, pages are English and
    Stripe is `fake`."""
    async with _client(db_url, schema, tmp_path, clock, Stripe(fake, UI)) as c:
        yield c


@pytest.fixture
async def ui_fresh(
    db_url: str, bare_schema: str, tmp_path: Path, clock: list[datetime]
) -> AsyncIterator[httpx.AsyncClient]:
    """`ui_at` on an installation not set up yet."""
    async with _client(db_url, bare_schema, tmp_path, clock, None) as c:
        yield c


@pytest.fixture
async def ui_bare(
    db_url: str, schema: str, tmp_path: Path, clock: list[datetime]
) -> AsyncIterator[httpx.AsyncClient]:
    """`ui_at` with no Stripe key."""
    async with _client(db_url, schema, tmp_path, clock, None) as c:
        yield c
