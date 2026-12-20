import json
from pathlib import Path

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import assets, library
from promoreel.accounts import Org
from test_account_routes import UI, login, ui
from test_ad_routes import advertiser, r2_ui
from test_assets import PNG, Stub, sha

NOT_READ = "The file's size or length couldn't be read."


def body(data: bytes = PNG, ext: str = "png", **kw: object) -> dict[str, object]:
    return {
        "sha256": sha(data),
        "ext": ext,
        "name": "Logo",
        "width": 10,
        "height": 5,
        "size": len(data),
        **kw,
    }


async def put(http: httpx.AsyncClient, data: bytes = PNG, ext: str = "png") -> None:
    r = await http.post(f"/api/assets/{sha(data)}.{ext}", content=data)
    assert r.status_code == 204


async def signed_in(pool: AsyncConnectionPool, http: httpx.AsyncClient, email: str) -> Org:
    u, org = await advertiser(pool, email)
    http.headers["Accept-Language"] = "en"
    await login(pool, http, u)
    return org


async def test_add_lists_and_dedupes(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        await signed_in(pool, http, "a@example.com")
        await put(http)
        a = await http.post("/api/library", json=body())
        b = await http.post("/api/library", json=body())
        assert a.status_code == 200 and a.json() == b.json()
        h = sha(PNG)
        got = (await http.get("/api/library?kind=image")).json()
        assert got["next"] is None and [i["id"] for i in got["items"]] == [a.json()["id"]]
        item = got["items"][0]
        assert item["url"] == f"{UI}/media/assets/{h}.png"
        assert (item["name"], item["kind"], item["duration"]) == ("Logo", "image", None)
        assert (await http.get("/api/library?kind=video")).json() == {"items": [], "next": None}


async def test_two_advertisers_one_file(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        await signed_in(pool, ha, "a@example.com")
        await signed_in(pool, hb, "b@example.com")
        await put(ha)
        await put(hb)
        ia = (await ha.post("/api/library", json=body())).json()
        ib = (await hb.post("/api/library", json=body())).json()
        assert ia["id"] != ib["id"]
        for h, i in ((ha, ia), (hb, ib)):
            assert [x["id"] for x in (await h.get("/api/library?kind=image")).json()["items"]] == [
                i["id"]
            ]
    async with pool.connection() as conn:
        cur = await conn.execute("select count(*) from assets")
        row = await cur.fetchone()
    assert row and row[0] == 1


async def test_refuses(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        await signed_in(pool, http, "a@example.com")
        r = await http.post("/api/library", json=body())  # never uploaded
        assert (r.status_code, r.json()) == (400, {"error": assets.NOT_ARRIVED})
        await put(http)
        r = await http.post("/api/library", json=body(ext="ttf"))
        assert (r.status_code, r.json()) == (
            400,
            {"error": "Only videos and images go in the library."},
        )
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 20
        await put(http, mp4, "mp4")
        v = body(mp4, "mp4", duration=1.5)
        assert (await http.post("/api/library", json=v)).status_code == 200
        for bad in ("NaN", "0", "", "null"):
            raw = '{"sha256": "%s", "ext": "mp4", "width": 10, "height": 5, "size": %d%s}' % (
                sha(mp4),
                len(mp4),
                f', "duration": {bad}' if bad else "",
            )
            r = await http.post("/api/library", content=raw)
            assert (r.status_code, r.json()) == (400, {"error": NOT_READ}), bad
        kws: list[dict[str, object]] = [
            {"width": True},
            {"height": -1},
            {"size": 0},
            {"duration": 2},
            {"width": 1.5},
        ]
        for kw in kws:
            r = await http.post("/api/library", json={**body(), **kw})
            assert (r.status_code, r.json()) == (400, {"error": NOT_READ}), kw
        r = await http.post("/api/library", json=body(mp4, "mp4", duration=1, width=0))
        assert r.status_code == 400
        r = await http.post("/api/library", json=body(name="a\u0000" + "x" * 300))
        assert r.status_code == 200 and r.json()["name"] == "a" + "x" * 199
        r = await http.post("/api/library", json=body(name="  "))
        assert r.json()["name"] == "a" + "x" * 199  # the same file: the existing row stays
    async with pool.connection() as conn:
        await conn.execute("delete from library")


async def test_pages_of_60(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        await signed_in(pool, ha, "a@example.com")
        await signed_in(pool, hb, "b@example.com")
        ids: list[str] = []
        for n in range(61):
            data = PNG + bytes([n])
            async with pool.connection() as conn:
                await assets.register(conn, sha(data), "png")
            ids.append((await ha.post("/api/library", json=body(data))).json()["id"])
        first = (await ha.get("/api/library?kind=image")).json()
        assert [i["id"] for i in first["items"]] == ids[:0:-1] and first["next"] == ids[1]
        second = (await ha.get(f"/api/library?kind=image&after={first['next']}")).json()
        assert [i["id"] for i in second["items"]] == [ids[0]] and second["next"] is None
        r = await hb.get(f"/api/library?kind=image&after={ids[0]}")
        assert (r.status_code, r.json()) == (400, {"error": "The request could not be read."})
        for q in ("kind=font", "", "kind=image&after=nope"):
            r = await ha.get(f"/api/library?{q}")
            assert (r.status_code, r.json()) == (400, {"error": "The request could not be read."})


async def test_remove(pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path) -> None:
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        await signed_in(pool, ha, "a@example.com")
        await signed_in(pool, hb, "b@example.com")
        await put(ha)
        i = (await ha.post("/api/library", json=body())).json()["id"]
        assert (await hb.delete(f"/api/library/{i}")).status_code == 404
        assert (await ha.delete(f"/api/library/{i}")).status_code == 204
        assert (await ha.get("/api/library?kind=image")).json()["items"] == []
        # nothing else used the file: it went with the item, and goes up again like a new one
        async with pool.connection() as conn:
            assert not await assets.registered(conn, sha(PNG), "png")
        r = await ha.post("/api/library", json=body())
        assert (r.status_code, r.json()) == (400, {"error": assets.NOT_ARRIVED})
        await put(ha)
        assert (await ha.post("/api/library", json=body())).status_code == 200
        assert len((await ha.get("/api/library?kind=image")).json()["items"]) == 1


async def test_signed_out_is_401(db_url: str, schema: str, tmp_path: Path) -> None:
    """Every signed-in account holds a side that makes ads (the operator through the house)."""
    zero_item = "/api/library/00000000-0000-0000-0000-000000000000"
    async with ui(db_url, schema, tmp_path) as anon:
        rs = [
            await anon.post("/api/library", json=body()),
            await anon.get("/api/library?kind=image"),
            await anon.delete(zero_item),
        ]
        for r in rs:
            assert r.status_code == 401 and "error" in r.json()


async def test_r2_urls(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with r2_ui(db_url, schema, tmp_path, Stub()) as http:
        await signed_in(pool, http, "a@example.com")
        async with pool.connection() as conn:
            await assets.register(conn, sha(PNG), "png")
        r = await http.post("/api/library", json=body())
        assert r.json()["url"] == f"https://cdn.example/assets/{sha(PNG)}.png"


def test_kinds() -> None:
    assert library.KIND["mp4"] == "video" and library.PAGE == 60


async def test_numbers_are_bounded(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        await signed_in(pool, http, "a@example.com")
        await put(http)
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 20
        await put(http, mp4, "mp4")
        huge = 10**400
        for data, ext, kw in [
            (PNG, "png", {"width": huge}),
            (PNG, "png", {"height": 2**31}),
            (PNG, "png", {"width": 100001}),
            (PNG, "png", {"size": 2**63}),
            (PNG, "png", {"size": assets.MAX_ASSET + 1}),
            (mp4, "mp4", {"duration": huge}),
            (mp4, "mp4", {"duration": 86401}),
        ]:
            raw = json.dumps(
                {**body(data, ext, duration=1), **kw} if ext == "mp4" else {**body(), **kw}
            )
            r = await http.post("/api/library", content=raw)
            assert (r.status_code, r.json()) == (400, {"error": NOT_READ}), kw
        assert (await http.get("/api/library?kind=image")).json()["items"] == []
        assert (await http.get("/api/library?kind=video")).json()["items"] == []


async def test_paging_on_equal_times(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(library, "PAGE", 1)
    async with ui(db_url, schema, tmp_path) as http:
        org = await signed_in(pool, http, "a@example.com")
        async with pool.connection() as conn:
            for n in range(3):
                data = PNG + bytes([n])
                await assets.register(conn, sha(data), "png")
                await library.add(conn, org.id, sha(data), "png", "x", 1, 1, None, 1)
            await conn.execute("update library set created_at = now()")
        seen: list[str] = []
        after = ""
        while True:
            got = (await http.get(f"/api/library?kind=image{after}")).json()
            seen += [i["id"] for i in got["items"]]
            if not got["next"]:
                break
            after = f"&after={got['next']}"
        assert len(seen) == 3 and len(set(seen)) == 3
