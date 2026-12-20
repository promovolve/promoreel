import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, library, routes_ads
from promoreel.accounts import Org, User
from promoreel.ads import MAX_PROJECT, org_ad
from test_account_routes import UI, login, ui
from helpers import house_hand
from test_slot_routes import owner_admin


async def advertiser(pool: AsyncConnectionPool, email: str) -> tuple[User, Org]:
    async with pool.connection() as conn:
        u = await accounts.sign_up(
            conn, email=email, display_name="B", org_name=f"Foods {email}", side="advertiser"
        )
        m = await accounts.membership(conn, u.id)
        assert m
        op = await accounts.make_operator(conn, f"op-{email}")
        await accounts.approve_org(conn, m[0].id, by=op)
    return u, m[0]


async def new_ad(http: httpx.AsyncClient) -> str:
    r = await http.post("/ads")
    assert r.status_code == 303
    assert re.fullmatch(r"/design/[\w-]+", r.headers["location"])
    return r.headers["location"].rsplit("/", 1)[1]


async def test_an_advertiser_makes_an_ad(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        await new_ad(http)
        page = await http.get("/ads")
    assert page.status_code == 200 and "Untitled" in page.text and "Not saved yet" in page.text


async def test_save_project(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        r = await http.put(f"/api/ads/{ad}/project", json={"name": "Spring", "project": "{}"})
        assert r.status_code == 204
        page = await http.get("/ads")
        for bad in ("nope", '{"name": 1, "project": "x"}', '{"name": "n"}', "[]"):
            r = await http.put(f"/api/ads/{ad}/project", content=bad)
            assert (r.status_code, r.json()) == (400, {"error": "The project could not be saved."})
    assert "Spring" in page.text and "Not saved yet" not in page.text
    async with pool.connection() as conn:
        got = await org_ad(conn, org.id, UUID(ad))
    assert got and (got.name, got.project) == ("Spring", "{}")


async def test_too_large(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        r = await http.put(f"/api/ads/{ad}/project", content=b"x" * (MAX_PROJECT + 1))
        assert r.status_code == 413
        assert r.json() == {"error": "The project is too large to save (20 MB at most)."}

        # no Content-Length: a streamed body is cut off as well
        async def body() -> AsyncIterator[bytes]:
            yield b"x" * MAX_PROJECT
            yield b"x"

        r = await http.put(f"/api/ads/{ad}/project", content=body())
        assert r.status_code == 413


async def test_another_orgs_ad(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, org_a = await advertiser(pool, "a@example.com")
    b, _ = await advertiser(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        hb.headers["Accept-Language"] = "en"
        await login(pool, ha, a)
        await login(pool, hb, b)
        ad = await new_ad(ha)
        r = await hb.put(f"/api/ads/{ad}/project", json={"name": "X", "project": "x"})
        assert (r.status_code, r.json()) == (404, {"error": "Not found."})
    async with pool.connection() as conn:
        got = await org_ad(conn, org_a.id, UUID(ad))
    # ha is Japanese: a new ad is named in its language
    assert got and (got.name, got.project) == ("無題の広告", "")


async def test_an_owner_makes_an_ad_and_saves_it(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u = await owner_admin(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        assert (await http.get("/ads")).status_code == 200
        ad = await new_ad(http)
        assert (await http.get(f"/design/{ad}")).status_code == 200
        r = await http.put(f"/api/ads/{ad}/project", json={"name": "Own", "project": "x"})
        assert r.status_code == 204
        r = await http.get("/api/library?kind=video")
        assert r.status_code == 200
        # an owner's new video is named as one, in its own language
        http.headers["Accept-Language"] = "ja"
        assert (await http.post("/ads")).status_code == 303
        assert "無題の広告" in (await http.get("/ads")).text
        http.headers["Accept-Language"] = "en"
        home = (await http.get("/ads")).text
        assert 'href="/ads?side=owner"' in home and "Own" in home
        # booking stays with advertisers
        assert (await http.get("/book")).status_code == 403
        assert (await http.get("/ios")).status_code == 403


async def test_ads_keep_the_side_their_link_names(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """An account holding both sides: /ads opens as the saved side, ?side= as the other."""
    async with pool.connection() as conn:
        await accounts.make_operator(conn, "op@example.com")
    u = await house_hand(pool)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        page = await http.get("/ads")
        assert page.status_code == 200
        on = r'<span class="on" aria-current="true">{}[ <]'.format
        assert re.search(on("Advertiser"), page.text)
        # the owner header's クリエイティブ keeps the owner side, and so do the editor and its way
        # back
        page = await http.get("/ads?side=owner")
        assert re.search(on("Owner"), page.text)
        assert 'action="/ads?side=owner"' in page.text
        assert '<a href="/ads?side=owner" aria-current="page"><span>Videos</span></a>' in page.text
        made = await http.post("/ads?side=owner")
        assert made.headers["location"].endswith("?side=owner")
        editor = (await http.get(made.headers["location"])).text
        assert '"side": "owner"' in editor and '<a href="/ads?side=owner">← Videos</a>' in editor
        home = (await http.get("/")).text
        assert re.search(on("Advertiser"), home)  # the saved side is untouched


async def test_signed_out_api_is_401_json(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        r = await http.put(
            "/api/ads/00000000-0000-0000-0000-000000000000/project",
            json={"name": "n", "project": "p"},
        )
        assert (r.status_code, r.json()) == (401, {"error": "Sign in again."})
        assert (await http.get("/ads")).status_code == 303


async def test_api_refuses_another_origin_with_json(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        r = await http.put(
            f"/api/ads/{ad}/project",
            json={"name": "n", "project": "p"},
            headers={"Origin": "https://evil.example"},
        )
    assert r.status_code == 403 and r.json() == {"error": f"Open this site at {UI} and try again."}


# --- assets ---

from contextlib import asynccontextmanager  # noqa: E402
from collections.abc import AsyncGenerator  # noqa: E402

from promoreel.app import create_app  # noqa: E402
from promoreel.assets import registered  # noqa: E402
from promoreel.media import Media  # noqa: E402
from promoreel.r2 import R2  # noqa: E402
from fake_webauthn import fake_webauthn  # noqa: E402
from promoreel import assets  # noqa: E402
from promoreel.app import MEDIA_HEADERS  # noqa: E402
from test_assets import FILES, PNG, Stub, sha  # noqa: E402


@asynccontextmanager
async def r2_ui(
    db_url: str, schema: str, tmp: Path, stub: Stub
) -> AsyncGenerator[httpx.AsyncClient]:
    media = Media(tmp / "media", UI, r2=R2(stub, "bkt", "https://cdn.example"))
    app = create_app(db_url, media, schema=schema, webauthn=fake_webauthn(UI))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=UI, headers={"Origin": UI}
        ) as c:
            yield c


async def test_disk_upload_registers(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        h = sha(PNG)
        body = {"sha256": h, "ext": "png", "size": len(PNG)}
        r = await http.post("/api/assets/presign", json=body)
        assert (r.status_code, r.json()) == (200, {"upload": f"/api/assets/{h}.png"})
        r = await http.post(f"/api/assets/{h}.png", content=PNG)
        assert r.status_code == 204
        assert (tmp_path / "media" / "assets" / f"{h}.png").read_bytes() == PNG
        r = await http.post("/api/assets/presign", json=body)
        assert r.json() == {"registered": True}
        # disk is off for R2 only: register is not a disk route
        r = await http.post(
            "/api/assets/register", json={"sha256": h, "ext": "png", "upload": "3" * 32}
        )
        assert (r.status_code, r.json()) == (404, {"error": "Not found."})
    async with pool.connection() as conn:
        assert await registered(conn, h, "png")


async def test_disk_upload_refuses_lies(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        h = sha(PNG)
        r = await http.post(f"/api/assets/{h}.png", content=PNG + b"x")
        assert (r.status_code, r.json()) == (400, {"error": "The file doesn't match its name."})
        junk = b"<html>"
        r = await http.post(f"/api/assets/{sha(junk)}.png", content=junk)
        assert r.status_code == 400
        r = await http.post(f"/api/assets/{h}.gif", content=PNG)
        assert (r.status_code, r.json()) == (
            400,
            {"error": "Only PNG, JPEG, WebP, SVG, WOFF2, TTF and MP4 files can be used."},
        )
        for name in ("../x.png", "ABC.png", f"{h.upper()}.png", "x"):
            r = await http.post(f"/api/assets/{name}", content=PNG)
            assert r.status_code in (400, 404), name
        bad = svg_script()
        r = await http.post(f"/api/assets/{sha(bad)}.svg", content=bad)
        assert r.status_code == 400 and "scripts or links" in r.json()["error"]
        r = await http.post(
            f"/api/assets/{h}.png", content=b"x", headers={"Content-Length": "abc"}
        )
        assert r.status_code == 400
        big = b"x" * (10 * 1024 * 1024 + 1)
        r = await http.post(f"/api/assets/{h}.png", content=big)
        assert (r.status_code, r.json()) == (400, {"error": "A file is larger than 10 MB."})
        for body in (
            {"sha256": "A" * 64, "ext": "png", "size": 1},
            {"sha256": "a" * 63, "ext": "png", "size": 1},
            {"sha256": h, "ext": "exe", "size": 1},
            {"sha256": h, "ext": "png", "size": 10 * 1024 * 1024 + 1},
            {"sha256": h, "ext": "png", "size": "1"},
            {"sha256": h, "ext": "png"},
        ):
            r = await http.post("/api/assets/presign", json=body)
            assert r.status_code == 400, body
    assert not (tmp_path / "media" / "assets").exists() or not list(
        (tmp_path / "media" / "assets").iterdir()
    )


def svg_script() -> bytes:
    return b'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'


async def test_r2_presign_and_register(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    data = FILES["svg"]
    h = sha(data)
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        body = {"sha256": h, "ext": "svg", "size": len(data)}
        r = await http.post("/api/assets/presign", json=body)
        assert r.status_code == 200
        up = r.json()["upload"]
        assert re.fullmatch(r"[0-9a-f]{32}", up)
        assert r.json() == {
            "put": f"https://r2.example/uploads/{up}?signed",
            "content_type": "application/octet-stream",
            "upload": up,
        }
        assert stub.calls[0][1]["Params"] == {
            "Bucket": "bkt",
            "Key": f"uploads/{up}",
            "ContentType": "application/octet-stream",
            "ContentLength": len(data),
        }
        # the disk route is off
        r = await http.post(f"/api/assets/{h}.svg", content=data)
        assert (r.status_code, r.json()) == (404, {"error": "Not found."})
        stub.objects[f"uploads/{up}"] = (data, "application/octet-stream")  # the browser's PUT
        r = await http.post("/api/assets/register", json={**body, "upload": up})
        assert r.status_code == 204
        assert stub.objects == {f"assets/{h}.svg": (data, "image/svg+xml")}  # staging is gone
        r = await http.post("/api/assets/presign", json=body)
        assert r.json() == {"registered": True}
        # a second upload of the same file: staging is just deleted, assets/ untouched
        stub.calls.clear()
        stub.objects[f"uploads/{up}"] = (data, "application/octet-stream")
        r = await http.post("/api/assets/register", json={**body, "upload": up})
        assert r.status_code == 204
        assert [c[0] for c in stub.calls] == ["delete_object"]
        assert list(stub.objects) == [f"assets/{h}.svg"]
        # not a staging name
        for bad in ("x", "../assets/" + h, "A" * 32, None):
            r = await http.post("/api/assets/register", json={**body, "upload": bad})
            assert r.status_code == 400
    async with pool.connection() as conn:
        assert await registered(conn, h, "svg")


async def test_r2_register_deletes_a_bad_object(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    h = sha(PNG)
    up, up2 = "1" * 32, "2" * 32
    real = b"\x89PNG\r\n\x1a\nreal"
    stub.objects[f"assets/{sha(real)}.png"] = (real, "image/png")  # someone else's, live
    stub.objects[f"uploads/{up}"] = (b"other", "image/png")
    bad = svg_script()
    stub.objects[f"uploads/{up2}"] = (bad, "application/octet-stream")
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post("/api/assets/register", json={"sha256": h, "ext": "png", "upload": up})
        assert (r.status_code, r.json()) == (400, {"error": "The file doesn't match its name."})
        assert f"uploads/{up}" not in stub.objects
        assert ("delete_object", {"Key": f"uploads/{up}"}) in stub.calls
        # a failed check for a live asset's name deletes only the staging object
        r = await http.post(
            "/api/assets/register", json={"sha256": sha(real), "ext": "png", "upload": up}
        )
        assert r.status_code == 400
        assert f"assets/{sha(real)}.png" in stub.objects
        r = await http.post(
            "/api/assets/register", json={"sha256": sha(bad), "ext": "svg", "upload": up2}
        )
        assert r.status_code == 400 and "scripts or links" in r.json()["error"]
        assert f"uploads/{up2}" not in stub.objects
        r = await http.post("/api/assets/register", json={"sha256": h, "ext": "exe", "upload": up})
        assert r.status_code == 400
        r = await http.post("/api/assets/register", content=b"nope")
        assert r.status_code == 400
    assert not any(k.startswith("assets/") and sha(real) not in k for k in stub.objects)
    async with pool.connection() as conn:
        assert not await registered(conn, h, "png")


async def test_r2_register_missing_object(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    async with r2_ui(db_url, schema, tmp_path, Stub()) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post(
            "/api/assets/register", json={"sha256": sha(PNG), "ext": "png", "upload": "3" * 32}
        )
    assert (r.status_code, r.json()) == (400, {"error": "The upload didn't arrive. Try again."})


MP4 = b"\0\0\0\x18ftypisom" + bytes(100)


async def test_presign_caps_by_kind(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        h = sha(MP4)

        async def presign(ext: str, size: int) -> httpx.Response:
            return await http.post(
                "/api/assets/presign", json={"sha256": h, "ext": ext, "size": size}
            )

        r = await presign("mp4", assets.MAX_VIDEO + 1)
        assert (r.status_code, r.json()) == (400, {"error": assets.VIDEO_TOO_BIG})
        r = await presign("mp4", assets.MAX_VIDEO)
        assert r.status_code == 200 and "put" in r.json()
        assert r.json()["content_type"] == "video/mp4"
        assert stub.calls[-1][1]["Params"]["ContentType"] == "video/mp4"
        r = await presign("png", assets.MAX_ASSET + 1)
        assert (r.status_code, r.json()) == (400, {"error": assets.TOO_BIG})


async def stage(stub: Stub, data: bytes) -> str:
    up = "4" * 32
    stub.objects[f"uploads/{up}"] = (data, "video/mp4")
    return up


async def test_r2_video_register_streams_and_copies(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    up = await stage(stub, MP4)
    h = sha(MP4)
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        await login(pool, http, u)
        r = await http.post("/api/assets/register", json={"sha256": h, "ext": "mp4", "upload": up})
        assert r.status_code == 204
    names = [c[0] for c in stub.calls]
    assert "head_object" in names and "iter_chunks" in names and "put_object" not in names
    assert "read_unlimited" not in names
    assert (
        "copy_object",
        {
            "Key": f"assets/{h}.mp4",
            "ContentType": "video/mp4",
            "ContentDisposition": "attachment",
            "MetadataDirective": "REPLACE",
            "Source": f"uploads/{up}",
        },
    ) in stub.calls
    assert list(stub.objects) == [f"assets/{h}.mp4"]
    async with pool.connection() as conn:
        assert await registered(conn, h, "mp4")


async def test_r2_video_register_refuses_a_lie(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    lie = b"<html>" + bytes(100)
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        for data, h in ((lie, sha(lie)), (MP4, "a" * 64)):
            up = await stage(stub, data)
            r = await http.post(
                "/api/assets/register", json={"sha256": h, "ext": "mp4", "upload": up}
            )
            assert (r.status_code, r.json()) == (400, {"error": assets.MISMATCH})
            assert stub.objects == {}
            async with pool.connection() as conn:
                assert not await registered(conn, h, "mp4")


async def test_r2_video_register_over_cap(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    up = await stage(stub, MP4)
    stub.sizes[f"uploads/{up}"] = assets.MAX_VIDEO + 1
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post(
            "/api/assets/register", json={"sha256": sha(MP4), "ext": "mp4", "upload": up}
        )
    assert (r.status_code, r.json()) == (400, {"error": assets.VIDEO_TOO_BIG})
    assert stub.objects == {}
    assert "iter_chunks" not in [c[0] for c in stub.calls]


@pytest.mark.parametrize("when", ["get_object", "iter_end"])
async def test_r2_video_register_pins_the_staged_bytes(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path, when: str
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    up = await stage(stub, MP4)
    h = sha(MP4)
    evil = b"\0\0\0\x18ftypisom" + b"\1" * 100  # same length, other bytes
    # a re-PUT through the still-valid presigned URL, before the read or between hash and copy
    stub.hooks[when] = lambda: stub.objects.__setitem__(f"uploads/{up}", (evil, "video/mp4"))
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post("/api/assets/register", json={"sha256": h, "ext": "mp4", "upload": up})
    assert (r.status_code, r.json()) == (400, {"error": assets.MISMATCH})
    assert stub.objects == {}  # staged deleted, nothing under assets/
    async with pool.connection() as conn:
        assert not await registered(conn, h, "mp4")


async def test_disk_video_upload_stores(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    h = sha(MP4)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        r = await http.post(f"/api/assets/{h}.mp4", content=MP4)
        assert r.status_code == 204
        assert (tmp_path / "media" / "assets" / f"{h}.mp4").read_bytes() == MP4
        r = await http.get(f"/media/assets/{h}.mp4", headers={"Range": "bytes=0-3"})
        assert (r.status_code, r.content) == (206, MP4[:4])
        assert r.headers["cache-control"] == MEDIA_HEADERS["Cache-Control"]
        assert r.headers["content-security-policy"] == MEDIA_HEADERS["Content-Security-Policy"]
    async with pool.connection() as conn:
        assert await registered(conn, h, "mp4")


async def test_disk_video_upload_over_cap_leaves_nothing(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(assets, "MAX_VIDEO", 64)
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)

        async def body() -> AsyncIterator[bytes]:  # no Content-Length: the running cap refuses
            for i in range(0, len(MP4), 10):
                yield MP4[i : i + 10]

        r = await http.post(f"/api/assets/{sha(MP4)}.mp4", content=body())
        assert (r.status_code, r.json()) == (400, {"error": assets.VIDEO_TOO_BIG})
        monkeypatch.undo()
        r = await http.post(f"/api/assets/{'b' * 64}.mp4", content=MP4)
        assert (r.status_code, r.json()) == (400, {"error": assets.MISMATCH})
    assert list((tmp_path / "media" / "assets").glob("*")) in ([],)
    async with pool.connection() as conn:
        assert not await registered(conn, sha(MP4), "mp4")


async def test_signed_out_uploads_are_401(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Every signed-in account holds a side that makes ads (the operator through the house)."""
    h = sha(PNG)
    async with ui(db_url, schema, tmp_path) as anon:
        r = await anon.post(f"/api/assets/{h}.png", content=PNG)
        assert r.status_code == 401
    assert not (tmp_path / "media" / "assets").exists()


# --- freezing a version ---

import json as _json  # noqa: E402

from exports import creative as _creative  # noqa: E402


def ad_json(
    video: str,
    src: str = "assets/logo.png",
    click: str | None = "https://advertiser.example/",
    **over: object,
) -> str:
    c = _creative(
        fonts=[{"family": "Brand", "src": "assets/f.ttf"}],
        layers=[{"id": "logo", "content": {"kind": "image", "src": src, "fit": "contain"}}],
    )
    d: dict[str, object] = {
        "video": video,
        "creative": c,
        "adParameters": '{"vars":{"price":"\u00a5198"}}',
    }
    if click is not None:
        d["clickThrough"] = click
    d.update(over)
    return _json.dumps(d)


OFL = "Copyright 2020 The Brand Authors. Licensed under the SIL Open Font License, Version 1.1."


def freeze_body(ad_json_: str, **over: object) -> dict[str, object]:
    b: dict[str, object] = {
        "ad_json": ad_json_,
        "assets": {"assets/f.ttf": sha(FILES["ttf"])},
        "licences": {"assets/f.ttf": OFL},
    }
    b.update(over)
    return b


async def register_files(pool: AsyncConnectionPool, *files: tuple[bytes, str]) -> None:
    async with pool.connection() as conn:
        for data, ext in files:
            await assets.register(conn, sha(data), ext)


async def rows(pool: AsyncConnectionPool, table: str) -> int:
    async with pool.connection() as conn:
        q = (
            "select count(*) from ad_versions"
            if table == "ad_versions"
            else "select count(*) from creatives"
        )
        cur = await conn.execute(q)
        row = await cur.fetchone()
        assert row
        return int(row[0])


FILES_USED = ((MP4, "mp4"), (PNG, "png"), (FILES["ttf"], "ttf"))


async def test_freeze_from_ad_json(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    v, p = sha(MP4), sha(PNG)
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        body = freeze_body(ad_json(f"{UI}/media/assets/{v}.mp4", f"{UI}/media/assets/{p}.png"))
        r = await http.post(f"/api/ads/{ad}/versions", json=body)
        assert r.status_code == 201, r.text
        got = r.json()
        assert set(got) == {"id", "creative", "created_at"}
        async with pool.connection() as conn:
            cur = await conn.execute(
                "select video_url, click_through, ad_parameters, creative from creatives"
                " where sha256 = %s",
                (got["creative"],),
            )
            row = await cur.fetchone()
        assert row
        assert row[0] == f"/media/assets/{v}.mp4" and row[1] == "https://advertiser.example/"
        assert row[2] == '{"vars":{"price":"\u00a5198"}}'
        assert row[3]["layers"][0]["content"]["src"] == f"/media/assets/{p}.png"
        assert row[3]["fonts"][0]["src"] == f"/media/assets/{sha(FILES['ttf'])}.ttf"
        again = await http.post(f"/api/ads/{ad}/versions", json=body)
        assert (again.status_code, again.json()) == (200, got)
    assert await rows(pool, "ad_versions") == 1


async def test_a_fonts_licence_is_served(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        ad = await new_ad(http)
        text = ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", f"{UI}/media/assets/{sha(PNG)}.png")
        r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(text))
        assert r.status_code == 201, r.text
        got = await http.get(f"/media/assets/{sha(FILES['ttf'])}.ttf.OFL.txt")
        assert got.status_code == 200 and got.text == OFL
        assert got.headers["content-type"].startswith("text/plain")


async def test_freeze_r2_addresses(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    v, p = sha(MP4), sha(PNG)
    await register_files(pool, *FILES_USED)
    async with r2_ui(db_url, schema, tmp_path, Stub()) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        cdn = "https://cdn.example/assets"
        r = await http.post(
            f"/api/ads/{ad}/versions",
            json=freeze_body(ad_json(f"{cdn}/{v}.mp4", f"{cdn}/{p}.png")),
        )
        assert r.status_code == 201, r.text
        async with pool.connection() as conn:
            cur = await conn.execute("select video_url from creatives")
            assert await cur.fetchall() == [(f"/media/assets/{v}.mp4",)]
        # with R2 on, the app's own address (a disk-era project's) is still the advertiser's file
        r = await http.post(
            f"/api/ads/{ad}/versions",
            json=freeze_body(ad_json(f"{UI}/media/assets/{v}.mp4", f"{UI}/media/assets/{p}.png")),
        )
        # 200: same bytes as the R2-address freeze above, so the same stored creative is reused
        assert r.status_code == 200, r.text
        async with pool.connection() as conn:
            cur = await conn.execute("select video_url from creatives")
            assert await cur.fetchall() == [(f"/media/assets/{v}.mp4",)]


VIDEO_MSG = "Pick a video from your library first."
UNREG = "c" * 64
OUTSIDE = "Only files from your library can be used, not "
_P = f"{UI}/media/assets/{sha(PNG)}.png"


def _lasting(seconds: object) -> str:
    d = _json.loads(ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", _P))
    d["creative"]["duration"] = seconds
    return _json.dumps(d)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"video": "https://evil.example/a.mp4"}, VIDEO_MSG),
        ({"video": _P}, VIDEO_MSG),
        ({"video": f"{UI}/media/assets/{UNREG}.mp4"}, VIDEO_MSG),
        ({"src": "https://evil.example/x.png"}, OUTSIDE + "'https://evil.example/x.png'"),
        (
            {"src": f"{UI}/media/assets/../{sha(PNG)}.png"},
            OUTSIDE + f"{UI}/media/assets/../{sha(PNG)}.png!r:.80",
        ),
        ({"src": _P + "?x=1"}, OUTSIDE + f"{_P}?x=1!r:.80"),
        ({"click": "javascript:alert(1)"}, "The click-through is not an http(s) URL."),
        ({"raw": "[]"}, "It couldn't be read."),
        ({"raw": _lasting(30.5)}, "An ad is at most 30 seconds."),  # shows as 31 s
        ({"raw": _lasting("10")}, "An ad is at most 30 seconds."),
    ],
)
async def test_freeze_refuses_outside_files(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    kw: dict[str, str],
    message: str,
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        video = kw.get("video", f"{UI}/media/assets/{sha(MP4)}.mp4")
        text = kw.get("raw") or ad_json(
            video, kw.get("src", _P), kw.get("click", "https://b.example/")
        )
        r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(text))
        if message.endswith("!r:.80"):  # the message quotes the first 80 characters
            src = message[len(OUTSIDE) : -len("!r:.80")]
            message = OUTSIDE + f"{src!r:.80}"
        if message.startswith(OUTSIDE):
            message += "."
        assert (r.status_code, r.json()) == (400, {"error": message}), r.text
    assert await rows(pool, "ad_versions") == 0 and await rows(pool, "creatives") == 0


async def test_freeze_refuses_an_unuploaded_asset(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    await register_files(pool, (MP4, "mp4"), (PNG, "png"))  # the font is not registered
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        text = ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", _P)
        for assets_map in ({}, {"assets/f.ttf": sha(FILES["ttf"])}, {"assets/f.ttf": "XYZ"}):
            r = await http.post(
                f"/api/ads/{ad}/versions", json=freeze_body(text, assets=assets_map)
            )
            want = "assets/f.ttf wasn't uploaded. Try again."
            assert (r.status_code, r.json()) == (400, {"error": want}), r.text
        http.headers["Accept-Language"] = "ja"  # the advertiser reads it in its own language
        r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(text, assets={}))
        want = "assets/f.ttf がアップロードされていません。もう一度お試しください。"
        assert r.json() == {"error": want}
    assert await rows(pool, "ad_versions") == 0 and await rows(pool, "creatives") == 0


async def test_freeze_another_orgs_ad(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, _ = await advertiser(pool, "a@example.com")
    b, _ = await advertiser(pool, "b@example.com")
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        hb.headers["Accept-Language"] = "en"
        await login(pool, ha, a)
        await login(pool, hb, b)
        ad = await new_ad(ha)
        text = ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", _P)
        r = await hb.post(f"/api/ads/{ad}/versions", json=freeze_body(text))
        assert (r.status_code, r.json()) == (404, {"error": "Not found."})
    assert await rows(pool, "ad_versions") == 0 and await rows(pool, "creatives") == 0


async def test_ads_page_lists_by_video_name(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        async with pool.connection() as conn:
            await library.add(
                conn, org.id, sha(MP4), "mp4", "Spring clip", 640, 360, 5.0, len(MP4)
            )
            await conn.execute(
                "insert into creatives (sha256, video_url, click_through, ad_parameters, creative)"
                " values (%s, 'https://v.example/x.mp4', null, '{}', '{}')",
                ("d" * 64,),
            )
            await conn.execute(
                "insert into ad_versions (ad_id, creative) values (%s, %s)",
                (UUID(ad), "d" * 64),
            )
        text = ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", _P)
        r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(text))
        assert r.status_code == 201, r.text
        page = (await http.get("/ads")).text
        assert "· Spring clip" in page  # the newest version; earlier ones are not listed
        design = (await http.get(f"/design/{ad}")).text
        assert '<span class="design-state" data-state></span>' in design
        assert '<p class="phone">Phones are not supported.' in design  # the editor's own page says it too
        # its help opens in a new tab with no 閉じる: going "back" there would open a second
        # editor on this draft, and the two would overwrite each other's saves
        assert '<a href="/help?side=advertiser#ads" target="_blank" rel="noopener">' in design
        data = json.loads(design.split('type="application/json">')[1].split("</script>")[0])
        assert data["version"]  # the newest version's time, for the bar
        # booking starts from 配信面を探す, the ad chosen in the 申込書: no booking from here
        assert "/book" not in page and "Earlier versions" not in page and 'Bookable</span>' in page
        assert f'src="{UI}/media/assets/{sha(MP4)}.mp4#t=0.5"' in page  # its poster
        assert "Not saved yet" not in page
        # saved after its newest version: the edit leads, and booking names the older version
        body = {"name": "Spring", "project": "{}"}
        assert (await http.put(f"/api/ads/{ad}/project", json=body)).is_success
        page = (await http.get("/ads")).text
        assert 'class="tag changed">' in page and "Changed since this version<" in page
        # the name and its frame open the editor; there is no separate Edit
        assert f'<a class="name" href="/design/{ad}">Spring</a>' in page
        assert f'<a href="/design/{ad}" tabindex="-1" aria-hidden="true"><video class="poster"' in page
        assert ">Edit<" not in page
        assert "Bookings play the " in page and "Make a new version" in page  # what to do next
        # a save that changes nothing doesn't count as an edit
        async with pool.connection() as conn:
            stamp = "select updated_at from ads where id = %s"
            before = (await (await conn.execute(stamp, (UUID(ad),))).fetchone())[0]
            body = {"name": "Spring 2", "project": "{}"}  # the name only
            assert (await http.put(f"/api/ads/{ad}/project", json=body)).is_success
            assert (await (await conn.execute(stamp, (UUID(ad),))).fetchone())[0] == before
        # any creative can be deleted: one with a version that never ran goes outright
        draft = await new_ad(http)
        page = (await http.get("/ads")).text
        assert f'action="/ads/{draft}/delete"' in page and f'action="/ads/{ad}/delete"' in page
        for x in (draft, ad):
            gone = await http.post(f"/ads/{x}/delete")
            assert (gone.status_code, gone.headers["location"]) == (303, "/ads")
            assert f"/design/{x}" not in (await http.get("/ads")).text


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The plugin's build, as far as the route can tell."""
    js = tmp_path / "design.js"
    js.write_text("")
    monkeypatch.setattr(routes_ads, "DESIGN_JS", js)


async def test_design_page_embeds_the_project_safely(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path, built: None
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    evil = '{"name": "</script><script>alert(1)</script>"}'
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        r = await http.put(f"/api/ads/{ad}/project", json={"name": "Spring", "project": evil})
        assert r.status_code == 204
        page = await http.get(f"/design/{ad}")
    assert page.status_code == 200
    assert "</script><script>alert" not in page.text
    assert '<script type="module" src="/static/design/design.js">' in page.text
    assert 'href="/static/design/design.css"' in page.text and 'href="/ads"' in page.text
    m = re.search(r'<script id="design-data" type="application/json">(.*?)</script>', page.text)
    assert m
    data = json.loads(m[1])
    assert (data["adId"], data["name"], data["project"], data["origin"]) == (
        ad,
        "Spring",
        evil,
        UI,
    )
    assert data["mediaBase"] == f"{UI}/media/"
    assert data["strings"]["ready"] == "Make it bookable"
    assert data["strings"]["next"] == "Book this version"
    assert data["side"] == "advertiser"
    assert data["saved"] and data["version"] is None  # saved, never made bookable


async def test_design_page_other_org_404(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path, built: None
) -> None:
    a, _ = await advertiser(pool, "a@example.com")
    b, _ = await advertiser(pool, "b@example.com")
    async with ui(db_url, schema, tmp_path) as ha, ui(db_url, schema, tmp_path) as hb:
        await login(pool, ha, a)
        await login(pool, hb, b)
        ad = await new_ad(ha)
        assert (await hb.get(f"/design/{ad}")).status_code == 404
        r = await hb.get("/design/00000000-0000-0000-0000-000000000000")
        assert r.status_code == 404


async def test_design_page_says_how_to_build(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes_ads, "DESIGN_JS", tmp_path / "missing.js")
    u, _ = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        page = await http.get(f"/design/{ad}")
    assert page.status_code == 500
    assert "The design editor isn&#39;t built." in page.text
    assert "npm --prefix design ci &amp;&amp; npm --prefix design run build" in page.text


async def test_design_page_media_base_on_r2_freezes(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path, built: None
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    v, p = sha(MP4), sha(PNG)
    await register_files(pool, *FILES_USED)
    async with r2_ui(db_url, schema, tmp_path, Stub()) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        page = (await http.get(f"/design/{ad}")).text
        m = re.search(r'<script id="design-data" type="application/json">(.*?)</script>', page)
        assert m
        base = json.loads(m[1])["mediaBase"]
        assert base == "https://cdn.example/"
        r = await http.post(
            f"/api/ads/{ad}/versions",
            json=freeze_body(ad_json(f"{base}assets/{v}.mp4", f"{base}assets/{p}.png")),
        )
        assert r.status_code == 201, r.text


async def test_an_owner_puts_an_ad_on_screens(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path, built: None
) -> None:
    from promoreel.playlist import addable

    u = await owner_admin(pool)
    v, p = sha(MP4), sha(PNG)
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        page = await http.get(f"/design/{ad}")
        m = re.search(
            r'<script id="design-data" type="application/json">(.*?)</script>', page.text
        )
        assert m
        strings = json.loads(m[1])["strings"]
        assert json.loads(m[1])["side"] == "owner"  # its Save also puts the ad on screens
        assert strings["ready"] == "Put on screens" and strings["untitled"] == "Untitled video"
        assert strings["already"].startswith("This is already on your screens")
        assert strings["done"].startswith("Saved. Add it to a slot's playlist")
        body = freeze_body(ad_json(f"{UI}/media/assets/{v}.mp4", f"{UI}/media/assets/{p}.png"))
        r = await http.post(f"/api/ads/{ad}/versions", json=body)
        assert r.status_code == 201, r.text
        # an owner's videos: named so, next to its slots, and no version talk
        page = (await http.get("/ads")).text
        assert "<h1>Videos</h1>" in page and ">New video</button>" in page
        assert page.index(">Slots<") < page.index(">Videos<") < page.index(">Earnings<")
        assert "Ready for screens</span>" in page and "Version " not in page
        r = await http.put(f"/api/ads/{ad}/project", json={"name": "Spring", "project": "{}"})
        assert r.is_success
        page = (await http.get("/ads")).text
        # saved, not on screens: the owner's own words, no advertiser hint or booking
        assert "Changed, not on screens yet</span>" in page
        assert 'class="hint"' not in page and 'class="act"' not in page
        editor = (await http.get(f"/design/{ad}")).text
        assert '"behind": true' in editor and '<body class="autosaved">' in editor
        # put on screens again, the video the same: no new version, and no longer behind
        r = await http.post(f"/api/ads/{ad}/versions", json=body)
        assert r.is_success and "Ready for screens</span>" in (await http.get("/ads")).text
        # a changed video: a second version, yet no earlier ones listed, as screens play the newest
        url = f"{UI}/media/assets/{v}.mp4"
        two = freeze_body(ad_json(url, f"{UI}/media/assets/{p}.png", "https://other.example/"))
        assert (await http.post(f"/api/ads/{ad}/versions", json=two)).status_code == 201
        assert "Earlier versions" not in (await http.get("/ads")).text
    async with pool.connection() as conn:
        m2 = await accounts.membership(conn, u.id)
        assert m2
        assert [str(x.id) for x in await addable(conn, m2[0].id)] == [ad]


@pytest.mark.parametrize(
    ("layer", "click", "message"),
    [
        (
            {"id": "qr1", "name": "Scan me", "content": {"kind": "qr"}},
            None,
            "The QR code Scan me leads nowhere: give it a link.",
        ),
        (
            {"id": "q1", "content": {"kind": "card", "question": "Tasty?", "choices": []}},
            "https://b.example/",
            "The question q1 has no choices to answer with.",
        ),
        (
            {"id": "t1", "content": {"kind": "marquee", "text": "今日は{天気}"}},
            None,
            "{天気} can't be used: add weather and news as widgets in a playlist.",
        ),
    ],
)
async def test_freeze_refuses_what_would_fail_on_a_screen(
    pool: AsyncConnectionPool,
    db_url: str,
    schema: str,
    tmp_path: Path,
    layer: dict[str, object],
    click: str | None,
    message: str,
) -> None:
    """予約できる状態にする refuses a QR code with nowhere to go and a question with no choices."""
    u, _ = await advertiser(pool, "a@example.com")
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)
        d = _json.loads(ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", _P, click))
        d["creative"]["layers"].append(layer)
        r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(_json.dumps(d)))
        assert (r.status_code, r.json()) == (400, {"error": message})
        # with a link of its own, the QR code goes
        if layer["id"] == "qr1":
            layer["click"] = {"url": "https://b.example/qr"}
            r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(_json.dumps(d)))
            assert r.status_code == 201, r.text


async def test_a_version_refuses_a_click_url_that_isnt_http(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, _ = await advertiser(pool, "a@example.com")
    await register_files(pool, *FILES_USED)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad = await new_ad(http)

        async def freeze(url: object) -> httpx.Response:
            d = _json.loads(ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", _P))
            d["creative"]["layers"][0]["click"] = {"url": url}
            return await http.post(f"/api/ads/{ad}/versions", json=freeze_body(_json.dumps(d)))

        for bad in ("javascript:alert(1)", "data:text/html,x", "//evil.example", 7):
            r = await freeze(bad)
            assert (r.status_code, r.json()) == (
                400,
                {"error": "The click-through is not an http(s) URL."},
            ), bad
        assert await rows(pool, "ad_versions") == 0 and await rows(pool, "creatives") == 0
        r = await freeze("https://example.com/x")
        assert r.status_code == 201, r.text


TTF10, TTF11 = b"\x00\x01\x00\x00" + bytes(6), b"\x00\x01\x00\x00" + bytes(7)


async def fill(pool: AsyncConnectionPool, org: Org, size: int) -> None:
    """The org's uploads so far take `size` bytes more."""
    async with pool.connection() as conn:
        await assets.count(conn, org.id, "filler", size)


async def uploaded(pool: AsyncConnectionPool, org: Org) -> dict[str, int]:
    async with pool.connection() as conn:
        cur = await conn.execute("select name, size from org_files where org_id = %s", (org.id,))
        return {r[0]: r[1] for r in await cur.fetchall()}


async def test_uploads_stop_at_the_org_quota(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    other, _ = await advertiser(pool, "b@example.com")
    full = (400, {"error": assets.QUOTA_FULL})
    h, h10, h11 = sha(PNG), sha(TTF10), sha(TTF11)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        # an upload counts as it arrives, by its real size, in the library or not
        r = await http.post(f"/api/assets/{h}.png", content=PNG)
        assert r.status_code == 204
        assert await uploaded(pool, org) == {f"{h}.png": len(PNG)}
        item = {"sha256": h, "ext": "png", "name": "n", "width": 1, "height": 1, "size": 1}
        r = await http.post("/api/library", json=item)
        assert r.status_code == 200
        await fill(pool, org, assets.ORG_QUOTA - 10 - len(PNG))
        r = await http.post("/api/assets/presign", json={"sha256": h11, "ext": "ttf", "size": 11})
        assert (r.status_code, r.json()) == full
        r = await http.post(f"/api/assets/{h11}.ttf", content=TTF11)
        assert (r.status_code, r.json()) == full
        big = MP4 + b"x"  # a video, through the streamed route
        r = await http.post(f"/api/assets/{sha(big)}.mp4", content=big)
        assert (r.status_code, r.json()) == full
        assert [p.name for p in (tmp_path / "media" / "assets").iterdir()] == [f"{h}.png"]
        async with pool.connection() as conn:
            assert not await registered(conn, h11, "ttf")
            assert not await registered(conn, sha(big), "mp4")
        r = await http.post("/api/assets/presign", json={"sha256": h10, "ext": "ttf", "size": 10})
        assert (r.status_code, r.json()) == (200, {"upload": f"/api/assets/{h10}.ttf"})
        r = await http.post(f"/api/assets/{h10}.ttf", content=TTF10)  # a font counts too
        assert r.status_code == 204
        assert sum((await uploaded(pool, org)).values()) == assets.ORG_QUOTA
        one = {"sha256": "a" * 64, "ext": "png", "size": 1}
        r = await http.post("/api/assets/presign", json=one)
        assert (r.status_code, r.json()) == full
        assert full[1]["error"] == "Uploads are full (5 GB). Delete files you no longer use."
        ja = await http.post("/api/assets/presign", json=one, headers={"Accept-Language": "ja"})
        assert ja.json() == {
            "error": "アップロードの上限（5 GB）に達しました。使っていないファイルを削除してください。"  # noqa: E501
        }
        await http.post("/logout")
        await login(pool, http, other)  # another organisation is unaffected
        r = await http.post(f"/api/assets/{h11}.ttf", content=TTF11)
        assert r.status_code == 204


async def test_r2_uploads_stop_at_the_org_quota(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    await fill(pool, org, assets.ORG_QUOTA - 10)
    full = (400, {"error": assets.QUOTA_FULL})
    stub = Stub()
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        body = {"sha256": sha(TTF11), "ext": "ttf", "size": 11}
        r = await http.post("/api/assets/presign", json=body)
        assert (r.status_code, r.json()) == full
        assert stub.calls == []  # no URL was issued
        r = await http.post("/api/assets/presign", json={**body, "size": 10})
        assert r.status_code == 200  # a lie about the size: presigned for 10...
        up = r.json()["upload"]
        # the presign reserves its size: a second one that would overshoot is refused
        assert (await uploaded(pool, org))[f"staged:uploads/{up}"] == 10
        one = {"sha256": "a" * 64, "ext": "png", "size": 1}
        r = await http.post("/api/assets/presign", json=one)
        assert (r.status_code, r.json()) == full
        # registering before anything arrived keeps the reservation
        r = await http.post("/api/assets/register", json={**body, "upload": up})
        assert r.json() == {"error": assets.NOT_ARRIVED}
        assert f"staged:uploads/{up}" in await uploaded(pool, org)
        stub.objects[f"uploads/{up}"] = (TTF11, "font/ttf")  # ...but 11 arrived
        r = await http.post("/api/assets/register", json={**body, "upload": up})
        assert (r.status_code, r.json()) == full
        assert stub.objects == {}
        # refused, but the URL still works for 10 minutes: the room stays reserved
        assert await uploaded(pool, org) == {
            "filler": assets.ORG_QUOTA - 10,
            f"staged:uploads/{up}": 10,
        }
        staged = await stage(stub, MP4)  # a video, which register copies instead of reading
        r = await http.post(
            "/api/assets/register", json={"sha256": sha(MP4), "ext": "mp4", "upload": staged}
        )
        assert (r.status_code, r.json()) == full
        assert stub.objects == {}
        body = {"sha256": sha(TTF10), "ext": "ttf", "size": 10}
        stub.objects[f"uploads/{up}"] = (TTF10, "font/ttf")  # what was reserved, this time
        r = await http.post("/api/assets/register", json={**body, "upload": up})
        assert r.status_code == 204
        assert list(stub.objects) == [f"assets/{sha(TTF10)}.ttf"]
    # counted without ever being added to the library; the reservation became the file
    assert await uploaded(pool, org) == {
        "filler": assets.ORG_QUOTA - 10,
        f"{sha(TTF10)}.ttf": 10,
    }


async def test_a_file_already_in_the_library_is_not_counted_again(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    h = sha(PNG)
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        body = {"sha256": h, "ext": "png", "size": len(PNG)}
        item = {**body, "name": "Logo", "width": 1, "height": 1}
        assert (await http.post(f"/api/assets/{h}.png", content=PNG)).status_code == 204
        assert (await http.post("/api/library", json=item)).status_code == 200
        await fill(pool, org, assets.ORG_QUOTA - len(PNG))  # at the quota
        r = await http.post("/api/assets/presign", json=body)
        assert (r.status_code, r.json()) == (200, {"registered": True})
        r = await http.post(f"/api/assets/{h}.png", content=PNG)
        assert r.status_code == 204
        r = await http.post("/api/library", json={**item, "name": "Again"})
        assert r.status_code == 200 and r.json()["name"] == "Logo"
        # anything else is refused
        r = await http.post("/api/assets/presign", json={**body, "sha256": "a" * 64})
        assert (r.status_code, r.json()) == (400, {"error": assets.QUOTA_FULL})
    assert sum((await uploaded(pool, org)).values()) == assets.ORG_QUOTA


# --- deleting frees space (the file is released once nothing uses it) ---

from datetime import timedelta  # noqa: E402

from promoreel import sweep  # noqa: E402
from promoreel.ios import accept  # noqa: E402
from fake_stripe import PAY  # noqa: E402
from test_ios import AT, MON, Market, _sent, market  # noqa: E402  # pyright: ignore

TTF = FILES["ttf"]
DAY = timedelta(days=1)
PAID = AT.replace(hour=18, minute=5)  # in the sweep's daily window for files, 90 days on too
SETTLE = "update io_days set status = 'paid', decided_at = %s"


def on_disk(tmp: Path) -> set[str]:
    return {p.name for p in (tmp / "media" / "assets").iterdir()}


async def put(http: httpx.AsyncClient, data: bytes, ext: str) -> str:
    """Uploads the file and, a video or an image, adds it to the library: the item's id."""
    h = sha(data)
    assert (await http.post(f"/api/assets/{h}.{ext}", content=data)).status_code == 204
    if ext == "ttf":
        return ""
    item = {"sha256": h, "ext": ext, "name": "n", "width": 1, "height": 1, "size": len(data)}
    r = await http.post("/api/library", json={**item, "duration": 5} if ext == "mp4" else item)
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def frozen(http: httpx.AsyncClient, png: bytes = PNG) -> tuple[str, str, str, str]:
    """An ad with a version of MP4, `png` and the font, all uploaded: (ad, version, the video's
    library item, the image's)."""
    video, image = await put(http, MP4, "mp4"), await put(http, png, "png")
    await put(http, TTF, "ttf")
    ad = await new_ad(http)
    body = ad_json(f"{UI}/media/assets/{sha(MP4)}.mp4", f"{UI}/media/assets/{sha(png)}.png")
    r = await http.post(f"/api/ads/{ad}/versions", json=freeze_body(body))
    assert r.status_code == 201, r.text
    return ad, r.json()["id"], video, image


ALL = {f"{sha(MP4)}.mp4": len(MP4), f"{sha(PNG)}.png": len(PNG), f"{sha(TTF)}.ttf": len(TTF)}
ALL_ON_DISK = {*ALL, f"{sha(TTF)}.ttf.OFL.txt"}


async def booked(
    pool: AsyncConnectionPool, http: httpx.AsyncClient
) -> tuple[Market, str, str, str]:
    """The market's advertiser, signed in, with an accepted IO of one day for a version of MP4,
    PNG and the font: (market, ad, the video's library item, the image's)."""
    m = await market(pool)
    async with pool.connection() as conn:
        u = await accounts.get_user_by_email(conn, "b@example.com")
    assert u
    http.headers["Accept-Language"] = "en"
    await login(pool, http, u)
    ad, version, video, image = await frozen(http)
    async with pool.connection() as conn:
        io = await _sent(conn, m, [("day", MON, 1)], version=UUID(version), values={})
        await accept(conn, m.owner.id, io.id, {}, AT, stripe=PAY)
    return m, ad, video, image


async def test_deleting_an_unused_file_frees_its_space(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    other = b"\x00\x01\x00\x00" + bytes(len(PNG) - 4)  # a font as large as PNG
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        item = await put(http, PNG, "png")
        await fill(pool, org, assets.ORG_QUOTA - len(PNG))
        r = await http.post(f"/api/assets/{sha(other)}.ttf", content=other)
        assert (r.status_code, r.json()) == (400, {"error": assets.QUOTA_FULL})
        assert (await http.delete(f"/api/library/{item}")).status_code == 204
        assert await uploaded(pool, org) == {"filler": assets.ORG_QUOTA - len(PNG)}
        assert on_disk(tmp_path) == set()
        async with pool.connection() as conn:
            assert not await registered(conn, sha(PNG), "png")
        r = await http.post(f"/api/assets/{sha(other)}.ttf", content=other)
        assert r.status_code == 204
        # deleted, it goes up again like a new file
        body = {"sha256": sha(PNG), "ext": "png", "size": len(PNG)}
        r = await http.post("/api/assets/presign", json=body)
        assert (r.status_code, r.json()) == (400, {"error": assets.QUOTA_FULL})


async def test_a_file_an_io_uses_keeps_counting(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", UI)
    async with ui(db_url, schema, tmp_path) as http:
        m, ad, video, image = await booked(pool, http)
        for item in (video, image):
            assert (await http.delete(f"/api/library/{item}")).status_code == 204
        assert (await http.post(f"/ads/{ad}/delete")).status_code == 303
        async with pool.connection() as conn:
            assert await org_ad(conn, m.advertiser.id, UUID(ad)) is None  # hidden
        assert await uploaded(pool, m.advertiser) == ALL  # a day is waiting
        async with pool.connection() as conn:  # however long the day waits (a review)
            assert await assets.release_settled(conn, AT + 400 * DAY) == []
        assert await uploaded(pool, m.advertiser) == ALL
        async with pool.connection() as conn:
            await conn.execute(SETTLE, (PAID,))
        await sweep.steps(pool, PAY, lambda: PAID + 90 * DAY - timedelta(seconds=1), media)
        assert await uploaded(pool, m.advertiser) == ALL
        assert on_disk(tmp_path) == ALL_ON_DISK


async def test_a_settled_ios_files_go_90_days_after(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    media = Media(tmp_path / "media", UI)
    async with ui(db_url, schema, tmp_path) as http:
        m, ad, video, _image = await booked(pool, http)
        assert (await http.delete(f"/api/library/{video}")).status_code == 204
        assert (await http.post(f"/ads/{ad}/delete")).status_code == 303
        draft = await new_ad(http)  # a design still open names the font
        project = json.dumps({"name": "n", "project": f"/media/assets/{sha(TTF)}.ttf"})
        assert (await http.put(f"/api/ads/{draft}/project", content=project)).status_code == 204
        async with pool.connection() as conn:
            await conn.execute(SETTLE, (PAID,))
        records = "select (select count(*) from bookings), (select count(*) from ios),"
        records += " (select count(*) from io_days), (select count(*) from creatives)"
        async with pool.connection() as conn:
            before = await (await conn.execute(records)).fetchone()
        # files are released once a day: not on the sweeps at other times
        await sweep.steps(pool, PAY, lambda: PAID + 90 * DAY + timedelta(hours=1), media)
        assert await uploaded(pool, m.advertiser) == ALL
        await sweep.steps(pool, PAY, lambda: PAID + 90 * DAY, media)
        # the image is still in the library, the font in a design: only the video went
        kept = {k: v for k, v in ALL.items() if not k.endswith(".mp4")}
        assert await uploaded(pool, m.advertiser) == kept
        assert on_disk(tmp_path) == ALL_ON_DISK - {f"{sha(MP4)}.mp4"}
        async with pool.connection() as conn:
            assert await (await conn.execute(records)).fetchone() == before
            assert not await registered(conn, sha(MP4), "mp4")


async def test_a_file_in_a_draft_project_keeps_counting(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        item = await put(http, PNG, "png")
        ad = await new_ad(http)
        project = json.dumps(
            {"name": "n", "project": f'{{"src":"{UI}/media/assets/{sha(PNG)}.png"}}'}
        )
        assert (await http.put(f"/api/ads/{ad}/project", content=project)).status_code == 204
        assert (await http.delete(f"/api/library/{item}")).status_code == 204
        assert await uploaded(pool, org) == {f"{sha(PNG)}.png": len(PNG)}
        assert on_disk(tmp_path) == {f"{sha(PNG)}.png"}


async def test_deleting_an_ad_no_io_used_frees_its_files(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        ad, _version, video, _image = await frozen(http)
        assert (await http.delete(f"/api/library/{video}")).status_code == 204
        assert await uploaded(pool, org) == ALL  # the ad's version still names it
        assert (await http.post(f"/ads/{ad}/delete")).status_code == 303
        # the image stays in the library; the video, the font and its licence went
        assert await uploaded(pool, org) == {f"{sha(PNG)}.png": len(PNG)}
        assert on_disk(tmp_path) == {f"{sha(PNG)}.png"}


async def test_a_file_another_org_uses_keeps_its_bytes(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    a, org_a = await advertiser(pool, "a@example.com")
    b, org_b = await advertiser(pool, "b@example.com")
    name = f"{sha(PNG)}.png"
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, b)
        item_b = await put(http, PNG, "png")
        await http.post("/logout")
        await login(pool, http, a, cid=b"again1")
        item_a = await put(http, PNG, "png")
        assert (await http.delete(f"/api/library/{item_a}")).status_code == 204
        assert await uploaded(pool, org_a) == {}
        assert await uploaded(pool, org_b) == {name: len(PNG)}
        assert on_disk(tmp_path) == {name}
        await http.post("/logout")
        await login(pool, http, b, cid=b"again2")
        assert (await http.delete(f"/api/library/{item_b}")).status_code == 204
        assert await uploaded(pool, org_b) == {}
        assert on_disk(tmp_path) == set()


async def test_a_file_used_without_being_counted_keeps_its_bytes(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    """Another org that has the file in its library without having uploaded it (a presign answers
    "registered" for a file already stored), and the site's logo, keep the bytes."""
    a, org_a = await advertiser(pool, "a@example.com")
    b, _ = await advertiser(pool, "b@example.com")
    png, mp4 = f"{sha(PNG)}.png", f"{sha(MP4)}.mp4"
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, a)
        image, video = await put(http, PNG, "png"), await put(http, MP4, "mp4")
        await http.post("/logout")
        await login(pool, http, b, cid=b"again3")
        item = {"sha256": sha(PNG), "ext": "png", "name": "n", "width": 1, "height": 1, "size": 9}
        theirs = (await http.post("/api/library", json=item)).json()["id"]
        async with pool.connection() as conn:
            await conn.execute("update install set logo = %s", (f"/media/assets/{mp4}",))
        await http.post("/logout")
        await login(pool, http, a, cid=b"again4")
        for i in (image, video):
            assert (await http.delete(f"/api/library/{i}")).status_code == 204
        assert await uploaded(pool, org_a) == {}  # its space is freed all the same
        assert on_disk(tmp_path) == {png, mp4}
        await http.post("/logout")
        await login(pool, http, b, cid=b"again5")
        assert (await http.delete(f"/api/library/{theirs}")).status_code == 204
        assert on_disk(tmp_path) == {mp4}  # the logo stays


async def test_a_file_in_a_bookings_schedule_keeps_counting(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    extra = PNG + b"x"  # the image of a second ad, which only the booking's schedule names
    name = f"{sha(extra)}.png"
    async with ui(db_url, schema, tmp_path) as http:
        m, _ad, _video, _image = await booked(pool, http)
        ad, version, _, image = await frozen(http, extra)
        async with pool.connection() as conn:
            await conn.execute(
                "insert into booking_ads (booking_id, weekday, version_id)"
                " select id, 0, %s from bookings",
                (version,),
            )
        assert (await http.delete(f"/api/library/{image}")).status_code == 204
        assert (await http.post(f"/ads/{ad}/delete")).status_code == 303
        async with pool.connection() as conn:
            assert await org_ad(conn, m.advertiser.id, UUID(ad)) is None  # hidden
            await conn.execute(SETTLE, (PAID,))
            assert await assets.release_settled(conn, PAID + 90 * DAY - timedelta(seconds=1)) == []
        assert name in await uploaded(pool, m.advertiser) and name in on_disk(tmp_path)
        async with pool.connection() as conn:
            assert await assets.release_settled(conn, PAID + 90 * DAY) == [name]


async def test_a_venues_photo_keeps_counting(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await advertiser(pool, "a@example.com")
    name = f"{sha(PNG)}.png"
    async with ui(db_url, schema, tmp_path) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        item = await put(http, PNG, "png")
        async with pool.connection() as conn:
            await conn.execute(
                "insert into venues (org_id, name, photo) values (%s, 'V', %s)",
                (org.id, f"/media/assets/{name}"),
            )
        assert (await http.delete(f"/api/library/{item}")).status_code == 204
        assert await uploaded(pool, org) == {name: len(PNG)}
        assert on_disk(tmp_path) == {name}
        async with pool.connection() as conn:
            await conn.execute("update venues set photo = null")
            assert await assets.release(conn, org.id, [name]) == [name]


async def test_an_unfinished_uploads_room_is_given_back_after_a_day(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    _, org = await advertiser(pool, "a@example.com")
    async with pool.connection() as conn:
        await assets.count(conn, org.id, "staged:uploads/old", 400)
        await assets.count(conn, org.id, "staged:uploads/new", 400)
        await assets.count(conn, org.id, "filler", 1)  # a file: it stays, however old
        await conn.execute(
            "update org_files set at = %s where name <> 'staged:uploads/new'", (PAID - 2 * DAY,)
        )
        await conn.execute(
            "update org_files set at = %s where name = 'staged:uploads/new'",
            (PAID - DAY + timedelta(seconds=1),),
        )
    await sweep.steps(pool, PAY, lambda: PAID, Media(tmp_path / "media", UI))
    assert await uploaded(pool, org) == {"staged:uploads/new": 400, "filler": 1}
