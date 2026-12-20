import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, networks
from promoreel.accounts import User
from promoreel.app import create_app
from promoreel.media import Media
from promoreel.networks import NetworkError, normal_ip, parse_network
from promoreel.screens import (
    OfflinePeriod,
    Refused,
    Screen,
    authenticate,
    record_offline,
)
from promoreel.slots import create_slot
from fake_webauthn import fake_webauthn
from helpers import paired, paired_over_http, serve
from test_account_routes import UI, advertiser_admin, login
from test_screen_routes import next_event
from test_slot_routes import make_slot, owner_admin

REFUSED_IP = "198.51.100.7"
NOW = datetime(2026, 11, 24, 3, tzinfo=UTC)


async def _user(conn: AsyncConnection, email: str = "n@example.com") -> User:
    return await accounts.sign_up(
        conn, email=email, display_name="Hana", org_name="Mart", side="owner"
    )


async def _screen(conn: AsyncConnection) -> tuple[Screen, str]:
    slot = await create_slot(conn, "Checkout", placement="screen")
    return await paired(conn, slot.id, "Till 1")


async def _seen(conn: AsyncConnection, screen: Screen) -> tuple[object, object]:
    cur = await conn.execute(
        "select last_seen, host(last_ip) from screens where id = %s", (screen.id,)
    )
    row = await cur.fetchone()
    assert row
    return row[0], row[1]


def test_normal_ip_and_parse_network() -> None:
    assert normal_ip("::ffff:203.0.113.9") == "203.0.113.9"
    assert normal_ip("2001:db8::1") == "2001:db8::1"
    with pytest.raises(ValueError):
        normal_ip("testclient")
    assert parse_network(" 203.0.113.24 ") == "203.0.113.24/32"
    assert parse_network("203.0.113.0/24") == "203.0.113.0/24"
    assert parse_network("２０３.０.１１３.５/24") == "203.0.113.0/24"  # typed full-width
    assert parse_network("2001:db8::/32") == "2001:db8::/32"
    assert parse_network("::ffff:203.0.113.0/120") == "203.0.113.0/24"
    for junk in ("", "shop wifi", "203.0.113.0/33", "300.1.1.1", "fe80::1%eth0"):
        with pytest.raises(NetworkError):
            parse_network(junk)


async def test_no_list_accepts_any_address_and_records_it(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        screen, token = await _screen(conn)
        assert await authenticate(conn, token, "203.0.113.5") == screen
        assert (await _seen(conn, screen))[1] == "203.0.113.5"
        assert await authenticate(conn, token, "2001:db8::7") == screen
        assert (await _seen(conn, screen))[1] == "2001:db8::7"
        assert await authenticate(conn, token, None) == screen  # no address: allowed, kept
        assert (await _seen(conn, screen))[1] == "2001:db8::7"
        shown = (await networks.of_slot(conn, screen.slot_id))[screen.id]
        assert (shown.last_ip, shown.networks, shown.refused) == ("2001:db8::7", [], [])


async def test_a_listed_range_allows_and_others_are_refused(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        screen, token = await _screen(conn)
        by = await _user(conn)
        await networks.add(conn, screen.slot_id, screen.id, "203.0.113.0/24", by, NOW)
        await networks.add(conn, screen.slot_id, screen.id, "2001:db8::1", by, NOW)
        assert await authenticate(conn, token, "203.0.113.77") == screen
        assert await authenticate(conn, token, "2001:db8::1") == screen
        assert isinstance(await authenticate(conn, token, REFUSED_IP), Refused)
        assert isinstance(await authenticate(conn, token, "2001:db8::2"), Refused)
        assert isinstance(await authenticate(conn, token, None), Refused)  # no address
        shown = (await networks.of_slot(conn, screen.slot_id))[screen.id]
        assert shown.networks == ["203.0.113.0/24", "2001:db8::1"]  # IPv4 first


async def test_a_refused_attempt_is_recorded_and_does_not_mark_the_screen_seen(
    pool: AsyncConnectionPool,
) -> None:
    async with pool.connection() as conn:
        screen, token = await _screen(conn)
        by = await _user(conn)
        assert await authenticate(conn, token, "203.0.113.5") == screen
        before = await _seen(conn, screen)
        await networks.add(conn, screen.slot_id, screen.id, "203.0.113.5", by, NOW)
        for _ in range(2):
            assert isinstance(await authenticate(conn, token, REFUSED_IP), Refused)
        assert await _seen(conn, screen) == before
        shown = (await networks.of_slot(conn, screen.slot_id))[screen.id]
        assert [(ip, tries) for ip, _, tries in shown.refused] == [(REFUSED_IP, 2)]
        await networks.add(conn, screen.slot_id, screen.id, REFUSED_IP, by, NOW)
        shown = (await networks.of_slot(conn, screen.slot_id))[screen.id]
        assert shown.refused == []  # allowed now: no longer shown as refused


async def test_ipv4_mapped_ipv6_matches_its_ipv4_range(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        screen, token = await _screen(conn)
        await networks.add(
            conn, screen.slot_id, screen.id, "203.0.113.0/24", await _user(conn), NOW
        )
        assert await authenticate(conn, token, "::ffff:203.0.113.9") == screen
        assert (await _seen(conn, screen))[1] == "203.0.113.9"
        assert isinstance(await authenticate(conn, token, "::ffff:198.51.100.7"), Refused)
        cur = await conn.execute("select host(ip) from screen_refused")
        assert await cur.fetchall() == [(REFUSED_IP,)]


async def test_a_bad_token_records_no_refusal(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        screen, token = await _screen(conn)
        await networks.add(conn, screen.slot_id, screen.id, "203.0.113.5", await _user(conn), NOW)
        assert await authenticate(conn, token + "x", REFUSED_IP) is None
        assert await authenticate(conn, "", REFUSED_IP) is None
        assert await (await conn.execute("select * from screen_refused")).fetchall() == []


async def test_every_change_is_logged_for_the_operator(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        screen, _ = await _screen(conn)
        other, _ = await _screen(conn)
        by = await _user(conn)
        await networks.add(conn, screen.slot_id, screen.id, "203.0.113.0/24", by, NOW)
        await networks.add(conn, screen.slot_id, screen.id, "203.0.113.0/24", by, NOW)  # no-op
        await networks.remove(conn, screen.slot_id, screen.id, "203.0.113.0/24", by, NOW)
        await networks.remove(conn, screen.slot_id, screen.id, "203.0.113.0/24", by, NOW)
        with pytest.raises(NetworkError):  # a screen of another slot
            await networks.add(conn, screen.slot_id, other.id, "203.0.113.5", by, NOW)
        got = await networks.changes(conn)
    assert [(c.action, c.network, c.slot, c.screen, c.by) for c in got] == [
        ("remove", "203.0.113.0/24", "Checkout", "Till 1", "Hana"),
        ("add", "203.0.113.0/24", "Checkout", "Till 1", "Hana"),
    ]
    assert got[0].at >= got[1].at


# --- routes ---


@asynccontextmanager
async def from_ip(
    db_url: str, schema: str, tmp: Path, ip: str = REFUSED_IP
) -> AsyncGenerator[httpx.AsyncClient]:
    """The UI as `ui` gives it, the requests coming from `ip`."""
    app = create_app(db_url, Media(tmp / "media", UI), schema=schema, webauthn=fake_webauthn(UI))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=(ip, 1))
        async with httpx.AsyncClient(
            transport=transport, base_url=UI, headers={"Origin": UI, "Accept-Language": "en"}
        ) as c:
            yield c


async def _paired(
    pool: AsyncConnectionPool, http: httpx.AsyncClient, app: FastAPI | None = None
) -> tuple[Screen, dict[str, str]]:
    async with pool.connection() as conn:
        slot = await create_slot(conn, "Checkout", placement="screen")
    sid, auth = await paired_over_http(http, slot.id, "Till 1", app)  # pairing is not restricted
    return Screen(sid, slot.id, "Till 1"), auth


async def _allow(pool: AsyncConnectionPool, screen: Screen, network: str) -> None:
    async with pool.connection() as conn:
        by = await _user(conn, f"{uuid4()}@example.com")
        await networks.add(conn, screen.slot_id, screen.id, network, by, NOW)


async def _refusals(pool: AsyncConnectionPool) -> list[tuple[str, int]]:
    async with pool.connection() as conn:
        cur = await conn.execute("select host(ip), tries from screen_refused")
        return await cur.fetchall()


async def test_refused_screen_gets_403_on_state_events_and_plays(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with from_ip(db_url, schema, tmp_path) as http:
        screen, auth = await _paired(pool, http)
        await _allow(pool, screen, "203.0.113.0/24")
        r = await http.get("/screen/state", headers=auth)
        assert (r.status_code, r.json()) == (403, {"error": "address not allowed"})
        assert (await http.get("/screen/events", headers=auth)).status_code == 403
        r = await http.post("/screen/plays", headers=auth, json={"events": []})
        assert r.status_code == 403
        bad = {"Authorization": "Bearer nope"}
        assert (await http.get("/screen/state", headers=bad)).status_code == 401
    assert await _refusals(pool) == [(REFUSED_IP, 3)]


async def test_a_refused_screen_recovers_once_allowed(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with from_ip(db_url, schema, tmp_path) as http:
        screen, auth = await _paired(pool, http)
        await _allow(pool, screen, "203.0.113.0/24")
        assert (await http.get("/screen/state", headers=auth)).status_code == 403
        await _allow(pool, screen, REFUSED_IP)
        assert (await http.get("/screen/state", headers=auth)).status_code == 200
        r = await http.post("/screen/plays", headers=auth, json={"events": []})
        assert r.status_code == 200


async def test_only_an_owner_admin_changes_the_list(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await owner_admin(pool)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, admin.id)
        assert m
        invite = await accounts.create_invite(conn, m[0].id, by=admin)
        member = await accounts.accept_invite(
            conn, invite, email="m@example.com", display_name="M"
        )
    stranger = await owner_admin(pool, "s@example.com")
    advertiser = await advertiser_admin(pool)
    async with (
        from_ip(db_url, schema, tmp_path) as a,
        from_ip(db_url, schema, tmp_path) as b,
        from_ip(db_url, schema, tmp_path) as c,
        from_ip(db_url, schema, tmp_path) as d,
    ):
        for http, who in ((a, admin), (b, member), (c, stranger), (d, advertiser)):
            await login(pool, http, who)
        where = await make_slot(a)
        sid, _ = await paired_over_http(a, UUID(where.rsplit("/", 1)[1]), "Till 1")
        add, drop = f"{where}/screens/{sid}/networks", f"{where}/screens/{sid}/networks/remove"
        net = {"network": "203.0.113.0/24"}
        for http in (b, d):
            assert (await http.post(add, data=net)).status_code == 403
            assert (await http.post(drop, data=net)).status_code == 403
        assert (await c.post(add, data=net)).status_code == 404
        r = await a.post(add, data={"network": "not an address"})
        assert r.status_code == 400 and "Enter an address or a range" in r.text
        r = await a.post(f"{where}/screens/{uuid4()}/networks", data=net)
        assert r.status_code == 404
        r = await a.post(add, data=net)
        assert (r.status_code, r.headers["location"]) == (303, f"{where}/settings")
        page = (await a.get(f"{where}/settings")).text
        assert "203.0.113.0/24" in page and f'action="{drop}"' in page
        member_page = (await b.get(f"{where}/settings")).text
        assert f'action="{add}"' not in member_page  # a member sees no forms
        r = await a.post(drop, data={"network": "203.0.113.0/24"})
        assert r.status_code == 303
    async with pool.connection() as conn:
        got = await networks.changes(conn)
    assert [(c.action, c.by) for c in got] == [("remove", "R"), ("add", "R")]


async def test_the_slot_page_shows_addresses_and_the_operator_sees_changes(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await owner_admin(pool)
    async with pool.connection() as conn:
        op = await accounts.make_operator(conn, "op@example.com")
    async with from_ip(db_url, schema, tmp_path) as a, from_ip(db_url, schema, tmp_path) as o:
        await login(pool, a, admin)
        await login(pool, o, op)
        where = await make_slot(a)
        sid, auth = await paired_over_http(a, UUID(where.rsplit("/", 1)[1]), "Till 1")
        assert (await a.get("/screen/state", headers=auth)).status_code == 200
        page = (await a.get(f"{where}/settings")).text
        assert REFUSED_IP in page  # its last address
        add = f"{where}/screens/{sid}/networks"
        assert "Allow current address" in page
        assert "Any address may connect." in page
        await a.post(add, data={"network": "203.0.113.0/24"})
        assert (await a.get("/screen/state", headers=auth)).status_code == 403
        page = (await a.get(f"{where}/settings")).text
        assert "Refused" in page and f'value="{REFUSED_IP}"' in page  # with an Allow button
        assert "Other addresses get no updates" in page
        ops = (await o.get("/op/slots")).text
        assert (
            ">203.0.113.0/24</td>" in ops and ">Till 1</td>" in ops and ">R</td>" in ops
        )


async def test_an_open_event_stream_ends_when_its_address_is_refused(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("promoreel.routes_screen.HEARTBEAT_S", 0.1)
    app = create_app(db_url, Media(tmp_path / "media", UI), schema=schema)
    async with serve(app) as url:
        async with httpx.AsyncClient(base_url=url) as http:
            screen, auth = await _paired(pool, http, app)
            async with http.stream("GET", "/screen/events", headers=auth) as s:
                assert s.status_code == 200
                lines = s.aiter_lines()
                assert await asyncio.wait_for(next_event(lines), 2) == "changed"
                await _allow(pool, screen, "203.0.113.0/24")  # not 127.0.0.1

                async def drain() -> None:
                    async for _ in lines:
                        pass

                await asyncio.wait_for(drain(), 2)  # the stream ends, not pings forever
            r = await http.get("/screen/state", headers=auth)
            assert r.status_code == 403  # still paired: refused, not 401
    async with pool.connection() as conn:
        cur = await conn.execute("select removed_at from screens where id = %s", (screen.id,))
        assert await cur.fetchall() == [(None,)]
    assert [ip for ip, _ in await _refusals(pool)] == ["127.0.0.1"]


async def test_the_screens_tab_says_which_screens_are_online_and_when_each_was_offline(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    admin = await owner_admin(pool)
    async with from_ip(db_url, schema, tmp_path) as a:
        await login(pool, a, admin)
        where = await make_slot(a)
        sids: list[UUID] = []
        for name in ("Till 1", "Till 2"):
            sids.append((await paired_over_http(a, UUID(where.rsplit("/", 1)[1]), name))[0])
        async with pool.connection() as conn:
            for sid, ago in zip(sids, ("30 seconds", "2 minutes"), strict=True):
                await conn.execute(
                    "update screens set last_seen = now() - %s::interval where id = %s",
                    (ago, sid),
                )
            period = OfflinePeriod(uuid4(), "own", 600, 120)
            await record_offline(conn, sids[1], datetime.now(UTC), [period])
        page = (await a.get(f"{where}/screens", headers={"Accept-Language": "ja"})).text
    assert page.count("オンライン") == 1
    assert page.count("接続なし（") == 2  # Till 2's state, and its period
    assert "自分の広告のみ" in page
