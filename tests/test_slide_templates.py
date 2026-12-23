"""An organisation's own slide show templates: kept, listed, deleted, and the pictures they use."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel import assets, slide_templates
from test_account_routes import UI, login, ui
from test_ad_routes import advertiser, on_disk, put, uploaded
from test_assets import PNG, sha

URL = "/api/slide-templates"


def show(text: str = "") -> str:
    return json.dumps({"slides": {"items": []}, "text": text})


async def test_an_organisation_keeps_its_own_templates(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        first = await http.post(URL, json={"name": " 昼 ", "project": show("1")})
        assert first.status_code == 201
        assert first.json() == {"id": first.json()["id"], "name": "昼", "project": show("1")}
        second = (await http.post(URL, json={"name": "昼", "project": show("2")})).json()
        assert (await http.get(URL)).json() == {"items": [second, first.json()]}  # newest first
        assert (await http.delete(f"{URL}/{second['id']}")).status_code == 204
        assert (await http.get(URL)).json() == {"items": [first.json()]}
        assert (await http.delete(f"{URL}/{second['id']}")).status_code == 404


async def test_another_organisation_neither_sees_nor_deletes_them(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, _ = await advertiser(pool, "a@example.com")
    b, _ = await advertiser(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, a)
        mine = (await http.post(URL, json={"name": "昼", "project": show()})).json()
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, b)
        assert (await http.get(URL)).json() == {"items": []}
        assert (await http.delete(f"{URL}/{mine['id']}")).status_code == 404
    async with pool.connection() as conn:
        cur = await conn.execute("select id::text from slide_templates")
        assert await cur.fetchall() == [(mine["id"],)]


async def test_what_is_refused(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        assert (await http.post(URL, json={"name": "n", "project": show()})).status_code == 401
        assert (await http.get(URL)).status_code == 401
        await login(pool, http, u)
        name = "Give the template a name (100 characters at most)."
        unread = "The template could not be saved."
        for body, error in (
            ({"name": " ", "project": show()}, name),
            ({"name": "n" * 101, "project": show()}, name),
            ({"name": "a\0", "project": show()}, unread),
            ({"name": 1, "project": show()}, unread),
            ({"name": "n"}, unread),
            ({"name": "n", "project": "[]"}, unread),
            ({"name": "n", "project": "{"}, unread),
            (["n"], unread),
        ):
            r = await http.post(URL, json=body)
            assert (r.status_code, r.json()) == (400, {"error": error}), body
        half = b'{"name": "\\ud83d", "project": "{}"}'  # half a surrogate pair
        r = await http.post(URL, content=half)
        assert (r.status_code, r.json()) == (400, {"error": unread})
        big = {"name": "n", "project": show("x" * slide_templates.MAX_TEMPLATE)}
        r = await http.post(URL, json=big)
        assert r.status_code == 413 and "256 KB" in r.json()["error"]
        deep = '{"a":' + "[" * 100_000 + "]" * 100_000 + "}"
        r = await http.post(URL, json={"name": "n", "project": deep})
        assert (r.status_code, r.json()) == (400, {"error": unread})
        evil = {"Origin": "https://evil.example"}
        r = await http.post(URL, json={"name": "n", "project": show()}, headers=evil)
        assert r.status_code == 403
        assert (await http.get(URL)).json() == {"items": []}  # nothing was stored
        monkeypatch.setattr(slide_templates, "MAX_TEMPLATES", 1)
        assert (await http.post(URL, json={"name": "n", "project": show()})).status_code == 201
        r = await http.post(URL, json={"name": "n", "project": show()})
        assert r.status_code == 409 and "Delete one first" in r.json()["error"]
        assert len((await http.get(URL)).json()["items"]) == 1


async def test_its_pictures_and_fonts_are_the_librarys(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Every colleague's browser fetches them as the picker opens: none from anywhere else."""
    u, _ = await advertiser(pool, "a@example.com")

    def using(where: str, src: object) -> dict[str, str]:
        slide, image, font = (
            {"src": src} if where == k else {} for k in ("slide", "image", "font")
        )
        creative = {"layers": [{"content": {"kind": "image", **image}}], "fonts": [font]}
        project = {"slides": {"items": [slide]}, "creative": creative}
        return {"name": "n", "project": json.dumps(project)}

    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ours = f"{UI}/media/assets/{sha(PNG)}.png"
        for where in ("slide", "image", "font"):
            for src in ("https://evil.example/a.png", "//evil.example/a.png", "data:,x", 1):
                r = await http.post(URL, json=using(where, src))
                assert r.status_code == 400, (where, src)
                assert "from your library" in r.json()["error"]
            for src in (ours, "assets/a.png"):  # the library's, or inside the project
                assert (await http.post(URL, json=using(where, src))).status_code == 201, src
        named = json.dumps({"variables": {"src": "昼"}})  # a word of the text's, not a file
        assert (await http.post(URL, json={"name": "n", "project": named})).status_code == 201


async def test_a_template_keeps_its_picture(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    name = f"{sha(PNG)}.png"
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        item = await put(http, PNG, "png")
        body = {"name": "昼", "project": show(f"https://x.example/media/assets/{name}")}
        kept = (await http.post(URL, json=body)).json()
        twin = (await http.post(URL, json=body)).json()
        assert (await http.delete(f"/api/library/{item}")).status_code == 204
        assert on_disk(tmp_path) == {name}
        async with pool.connection() as conn:
            assert await assets.release_settled(conn, datetime.now(UTC)) == []
        assert (await http.delete(f"{URL}/{kept['id']}")).status_code == 204
        assert await uploaded(pool, org) == {name: len(PNG)}  # the other still uses it
        assert on_disk(tmp_path) == {name}
        assert (await http.delete(f"{URL}/{twin['id']}")).status_code == 204
        assert await uploaded(pool, org) == {} and on_disk(tmp_path) == set()


async def test_deleting_a_template_never_frees_another_organisations_file(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, org = await advertiser(pool, "a@example.com")
    b, _ = await advertiser(pool, "b@example.com")
    name = f"{sha(PNG)}.png"
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, a)
        await put(http, PNG, "png")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, b)
        kept = (await http.post(URL, json={"name": "n", "project": show(name)})).json()
        assert (await http.delete(f"{URL}/{kept['id']}")).status_code == 204
    assert await uploaded(pool, org) == {name: len(PNG)} and on_disk(tmp_path) == {name}
