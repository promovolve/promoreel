from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts
from promoreel.accounts import Org
import asyncio
import json
from pathlib import Path

import pytest

from promoreel import assets
from promoreel.ads import create_ad, freeze, org_ad, org_ads, save_project
from promoreel.creatives import IngestError
from promoreel.media import Media
from exports import creative
from test_assets import FILES, sha
from uuid import UUID, uuid4


async def _org(pool: AsyncConnectionPool, email: str) -> Org:
    async with pool.connection() as conn:
        u = await accounts.sign_up(
            conn, email=email, display_name="B", org_name=f"Foods {email}", side="advertiser"
        )
        m = await accounts.membership(conn, u.id)
        assert m
        return m[0]


async def test_create_and_save(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        ad = await create_ad(conn, org.id)
        assert (ad.name, ad.project) == ("Untitled", "")
        assert await save_project(conn, org.id, ad.id, "Spring", "{}")
        got = await org_ad(conn, org.id, ad.id)
        assert got and (got.name, got.project) == ("Spring", "{}")
        assert got.updated_at > ad.updated_at
        assert await save_project(conn, org.id, ad.id, "  ", "{}")
        got = await org_ad(conn, org.id, ad.id)
        assert got and got.name == "Spring"  # an empty name keeps the one it had


async def test_another_orgs_ad_is_invisible(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        ad = await create_ad(conn, a.id)
        assert await org_ad(conn, b.id, ad.id) is None
        assert not await save_project(conn, b.id, ad.id, "Hijack", "x")
        assert not await save_project(conn, a.id, uuid4(), "n", "x")
        same = await org_ad(conn, a.id, ad.id)
        assert same and (same.name, same.project) == ("Untitled", "")
        assert await org_ads(conn, b.id) == []


async def test_org_ads_lists_versions(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        first, second = await create_ad(conn, org.id), await create_ad(conn, org.id)
        for sha in ("a" * 64, "b" * 64):
            await conn.execute(
                "insert into creatives (sha256, video_url, click_through, ad_parameters, creative)"
                " values (%s, 'https://v/x.mp4', null, '{}', '{}')",
                (sha,),
            )
        for sha in ("a" * 64, "b" * 64):
            await conn.execute(
                "insert into ad_versions (ad_id, creative, created_at)"
                " values (%s, %s, clock_timestamp())",
                (first.id, sha),
            )
        await save_project(conn, org.id, second.id, "Newer", "{}")
        listed = await org_ads(conn, org.id)
    assert [a.id for a, _ in listed] == [second.id, first.id]
    assert listed[0][1] == []
    assert [v.creative for v in listed[1][1]] == ["b" * 64, "a" * 64]


async def test_org_ads_names_a_versions_video(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    path = f"/media/assets/{'a' * 64}.mp4"
    async with pool.connection() as conn:
        ad = await create_ad(conn, org.id)
        await conn.execute("insert into assets (sha256, ext) values (%s, 'mp4')", ("a" * 64,))
        await conn.execute(
            "insert into library (org_id, sha256, ext, kind, name, width, height, duration, size)"
            " values (%s, %s, 'mp4', 'video', 'Spring', 1, 1, 1, 1)",
            (org.id, "a" * 64),
        )
        await conn.execute(
            "insert into creatives (sha256, video_url, click_through, ad_parameters, creative)"
            " values (%s, %s, null, '{}', '{}')",
            ("b" * 64, path),
        )
        await conn.execute(
            "insert into ad_versions (ad_id, creative) values (%s, %s)",
            (ad.id, "b" * 64),
        )
        [(_, [v])] = await org_ads(conn, org.id)
    assert v.video_name == "Spring"


OFL = "Copyright 2020 The Brand Authors. Licensed under the SIL Open Font License, Version 1.1."
MP4 = b"\0\0\x18ftypisom" + bytes(100)


async def _font_ad(pool: AsyncConnectionPool, media: Media):  # noqa: ANN202
    org = await _org(pool, "a@example.com")
    ttf = FILES["ttf"]
    ad_json = json.dumps(
        {
            "video": f"{media.base_url}/media/assets/{sha(MP4)}.mp4",
            "creative": creative(fonts=[{"family": "Brand", "src": "assets/f.ttf"}], layers=[]),
            "adParameters": "{}",
        }
    )
    async with pool.connection() as conn:
        await assets.register(conn, sha(MP4), "mp4")
        await assets.register(conn, sha(ttf), "ttf")
        ad = await create_ad(conn, org.id)
    return org, ad, ad_json, {"assets/f.ttf": sha(ttf)}


async def test_freeze_hosts_each_fonts_licence(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    media = Media(tmp_path, "http://promoreel.test")
    org, ad, ad_json, files = await _font_ad(pool, media)
    async with pool.connection() as conn:
        assert await freeze(conn, media, org.id, ad.id, ad_json, files, {"assets/f.ttf": OFL})
    font = files["assets/f.ttf"]
    assert (media.root / "assets" / f"{font}.ttf.OFL.txt").read_text() == OFL


@pytest.mark.parametrize("text", [None, "", "Just a font.", "SIL Open Font License" + "x" * 65536])
async def test_freeze_refuses_a_font_without_its_licence(
    pool: AsyncConnectionPool, tmp_path: Path, text: str | None
) -> None:
    media = Media(tmp_path, "http://promoreel.test")
    org, ad, ad_json, files = await _font_ad(pool, media)
    licences = {} if text is None else {"assets/f.ttf": text}
    async with pool.connection() as conn:
        with pytest.raises(IngestError, match="licence is missing"):
            await freeze(conn, media, org.id, ad.id, ad_json, files, licences)
    assert not list(media.root.glob("assets/*.OFL.txt"))


async def test_freeze_sets_current_version_and_notifies(
    pool: AsyncConnectionPool, db_url: str, tmp_path: Path
) -> None:
    from promoreel.push import CHANNEL
    from promoreel.playlist import add
    from promoreel.slots import create_slot

    media = Media(tmp_path, "http://promoreel.test")
    org, ad, ad_json_a, files = await _font_ad(pool, media)
    ad_json_b = json.dumps({**json.loads(ad_json_a), "adParameters": '{"b": 1}'})
    async with pool.connection() as conn:
        s = await create_slot(conn, "Door")
        await conn.execute("update slots set org_id = %s where id = %s", (org.id, s.id))
        a = await freeze(conn, media, org.id, ad.id, ad_json_a, files, {"assets/f.ttf": OFL})
        assert a
        await add(conn, org.id, s.id, ad.id)
    async with await AsyncConnection.connect(db_url, autocommit=True) as lc:
        await lc.execute(f"listen {CHANNEL}")
        async with pool.connection() as conn:
            b = await freeze(conn, media, org.id, ad.id, ad_json_b, files, {"assets/f.ttf": OFL})
            assert b and b[0].id != a[0].id
            assert (await _current(conn, ad.id)) == b[0].id
            again = await freeze(
                conn, media, org.id, ad.id, ad_json_a, files, {"assets/f.ttf": OFL}
            )
            assert again and again[0].id == a[0].id and not again[1]
            assert (await _current(conn, ad.id)) == a[0].id
        assert (await asyncio.wait_for(anext(lc.notifies()), 2)).payload == str(s.id)


async def _current(conn: AsyncConnection, ad_id: UUID) -> UUID:
    cur = await conn.execute("select current_version from ads where id = %s", (ad_id,))
    row = await cur.fetchone()
    assert row
    return row[0]
