from datetime import UTC, datetime
from typing import Any, LiteralString

import httpx
import pytest
import psycopg
from psycopg import sql

from promoreel import install
from conftest import SETUP

FORM = {
    "code": SETUP,
    "name": "渋谷スクリーンズ",
    "email": "op@example.com",
    "currency": "USD",
    "timezone": "America/New_York",
}


async def _rows(db_url: str, schema: str, query: LiteralString) -> list[tuple[Any, ...]]:
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        await conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(schema)))
        return await (await conn.execute(query)).fetchall()


async def test_everything_goes_to_setup_first(ui_fresh: httpx.AsyncClient):
    for path in ("/", "/login", "/signup"):
        r = await ui_fresh.get(path)
        assert (r.status_code, r.headers["location"]) == (303, "/setup"), path
    assert (await ui_fresh.get("/setup")).status_code == 200
    assert (await ui_fresh.get("/static/app.css")).status_code == 200


async def test_setup_makes_the_operator_and_fixes_the_currency(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    r = await ui_fresh.post("/setup", data=FORM)
    assert r.status_code == 303 and r.headers["location"].startswith("/link/")
    assert (await ui_fresh.get(r.headers["location"])).status_code == 200
    assert await _rows(db_url, bare_schema, "select currency, timezone from install") == [
        ("USD", "America/New_York")
    ]
    assert (install.CURRENCY, install.TIMEZONE) == ("USD", "America/New_York")
    ops = await _rows(db_url, bare_schema, "select email from users where operator")
    assert ops == [("op@example.com",)]
    assert (await ui_fresh.get("/login")).status_code == 200


async def test_setup_asks_for_the_setup_code(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    """Until set up, whoever finds the site first would be its operator: the code proves they
    can read the server's log or its settings."""
    for code in ("", "wrong", SETUP + "x", f" {SETUP[:-1]}"):
        r = await ui_fresh.post("/setup", data={**FORM, "code": code})
        assert r.status_code == 403 and "That setup code isn&#39;t right." in r.text, code
        assert "op@example.com" in r.text and SETUP not in r.text  # the rest kept, not the code
    assert await _rows(db_url, bare_schema, "select 1 from install") == []
    assert await _rows(db_url, bare_schema, "select 1 from users") == []
    r = await ui_fresh.post("/setup", data={**FORM, "code": f" {SETUP} "})  # pasted with spaces
    assert r.status_code == 303 and r.headers["location"].startswith("/link/")


async def test_setup_twice_goes_to_sign_in(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    await ui_fresh.post("/setup", data=FORM)
    for r in (
        await ui_fresh.get("/setup"),
        await ui_fresh.post("/setup", data={**FORM, "email": "other@example.com"}),
    ):
        assert (r.status_code, r.headers["location"]) == (303, "/login")
    assert len(await _rows(db_url, bare_schema, "select 1 from users where operator")) == 1


async def test_setup_refuses_an_unknown_currency_or_zone(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    for bad in ({"currency": "XXX"}, {"timezone": "Mars/Base"}, {"email": "nobody"}):
        r = await ui_fresh.post("/setup", data={**FORM, **bad})
        assert r.status_code == 400, bad
        assert 'name="email"' in r.text and "op@example.com" in r.text or bad.get("email")
    assert await _rows(db_url, bare_schema, "select 1 from install") == []
    assert await _rows(db_url, bare_schema, "select 1 from users") == []


async def test_another_pod_leaves_the_gate_once_set_up(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    assert (await ui_fresh.get("/login")).status_code == 303
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(bare_schema)))
        await conn.execute(
            "insert into install (currency, timezone, name) values ('EUR', 'UTC', 'S')"
        )
    assert (await ui_fresh.get("/login")).status_code == 200
    assert install.CURRENCY == "EUR"


async def test_the_passkey_step_on_another_pod_knows_the_site_name(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    assert (await ui_fresh.get("/setup")).status_code == 200  # this pod: not set up
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(bare_schema)))
        await conn.execute(
            "insert into install (currency, timezone, name) values ('EUR', 'UTC', 'S')"
        )
    await ui_fresh.get("/link/not-a-token")  # the link from setup, served by this pod
    assert install.NAME == "S"  # a passkey's rp_name; "" fails the ceremony


async def test_setup_on_another_pod_after_it_is_done_goes_to_sign_in(
    ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str
):
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(bare_schema)))
        await conn.execute(
            "insert into install (currency, timezone, name) values ('EUR', 'UTC', 'S')"
        )
    r = await ui_fresh.get("/setup")  # this pod has not loaded the row yet
    assert (r.status_code, r.headers["location"]) == (303, "/login")


async def test_the_language_switch_works_on_setup(ui_fresh: httpx.AsyncClient):
    r = await ui_fresh.get("/lang/en?next=/setup")
    assert r.status_code == 303 and "lang=en" in r.headers["set-cookie"]


async def test_the_sweep_loads_the_installation_first(
    db_url: str, bare_schema: str, monkeypatch: pytest.MonkeyPatch
):
    from promoreel import sweep  # noqa: PLC0415
    from promoreel.db import migrate, open_pool  # noqa: PLC0415

    monkeypatch.setattr(install, "CURRENCY", "")
    p = await open_pool(db_url, schema=bare_schema)
    try:
        await migrate(p)
        async with p.connection() as conn:
            await conn.execute(
                "insert into install (currency, timezone, name) values ('USD', 'UTC', 'S')"
            )
        await sweep.steps(p, None, lambda: datetime.now(UTC))
    finally:
        await p.close()
    assert install.CURRENCY == "USD"


async def test_a_set_up_installation_never_shows_setup(ui_at: httpx.AsyncClient):
    r = await ui_at.get("/setup")
    assert (r.status_code, r.headers["location"]) == (303, "/login")


async def test_setup_names_the_site(ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str):
    r = await ui_fresh.post("/setup", data=FORM)
    page = (await ui_fresh.get(r.headers["location"])).text
    assert '">渋谷スクリーンズ</a>' in page and "· 渋谷スクリーンズ</title>" in page
    assert "Promoreel" not in page
    houses = await _rows(db_url, bare_schema, "select name from orgs where house")
    assert houses == [("渋谷スクリーンズ",)]


async def test_setup_needs_a_name(ui_fresh: httpx.AsyncClient, db_url: str, bare_schema: str):
    for name in ("  ", "x" * 61):
        r = await ui_fresh.post("/setup", data={**FORM, "name": name})
        assert r.status_code == 400 and "Enter a name." in r.text, name
    assert await _rows(db_url, bare_schema, "select 1 from install") == []


async def test_another_pod_sees_a_new_name(
    ui_at: httpx.AsyncClient, db_url: str, schema: str, monkeypatch: pytest.MonkeyPatch
):
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(schema)))
        await conn.execute("update install set name = '新しい名前'")
    assert "新しい名前" not in (await ui_at.get("/login")).text  # read under 30 s ago
    monkeypatch.setattr(install, "LOADED", install.LOADED - install.FRESH - 1)
    assert "· 新しい名前</title>" in (await ui_at.get("/login")).text
