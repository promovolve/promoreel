import json
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, boards
from promoreel.accounts import Org, User
from promoreel.playlist import add, own_now
from test_account_routes import login, ui
from test_playlist import _org, _slot  # pyright: ignore[reportPrivateUsage]
from test_slot_routes import owner_admin


async def _board(
    conn: AsyncConnection, org: Org, text: str, defaults: dict[str, str] | None = None,
    name: str = "Board",
) -> UUID:  # fmt: skip
    """An ad whose current version has one text layer `text` and AdParameters `vars` defaults."""
    cur = await conn.execute(
        "insert into ads (org_id, name, created_at, updated_at) values (%s, %s, now(), now())"
        " returning id",
        (org.id, name),
    )
    row = await cur.fetchone()
    assert row
    ad: UUID = row[0]
    await _version(conn, ad, text, defaults)
    return ad


async def _version(
    conn: AsyncConnection, ad: UUID, text: str, defaults: dict[str, str] | None = None
) -> None:
    """A new current version of the board."""
    creative = {"duration": 10, "layers": [{"id": "t", "content": {"kind": "text", "text": text}}]}
    params = json.dumps({"vars": defaults}) if defaults is not None else "{}"
    cur = await conn.execute("select count(*) from ad_versions where ad_id = %s", (ad,))
    n = (await cur.fetchone() or [0])[0]
    sha = f"{ad.hex}{n:032x}"
    await conn.execute(
        "insert into creatives (sha256, video_url, click_through, ad_parameters, creative)"
        " values (%s, '/media/assets/v.mp4', null, %s, %s::jsonb)",
        (sha, params, json.dumps(creative)),
    )
    cur = await conn.execute(
        "insert into ad_versions (ad_id, creative) values (%s, %s) returning id", (ad, sha)
    )
    version = (await cur.fetchone() or [None])[0]
    await conn.execute("update ads set current_version = %s where id = %s", (version, ad))


def _vars(shown: list[dict[str, Any]]) -> dict[str, str]:
    return json.loads(shown[0]["adParameters"])["vars"]


async def test_defaults_then_saved_then_empty(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        sid = await _slot(conn, org)
        ad = await _board(conn, org, "{お知らせ} {献立}", {"お知らせ": "既定"})
        await add(conn, org.id, sid, ad)
        shown, _ = await own_now(conn, sid, None)
        assert _vars(shown) == {"お知らせ": "既定", "献立": ""}
        await conn.execute(
            "insert into board_values (ad_id, name, value) values (%s, 'お知らせ', '休館')", (ad,)
        )
        shown, _ = await own_now(conn, sid, None)
        assert _vars(shown) == {"お知らせ": "休館", "献立": ""}


async def test_a_value_with_braces_stays_literal(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        sid = await _slot(conn, org)
        ad = await _board(conn, org, "{お知らせ} {献立}", {"献立": "カレー"})
        await add(conn, org.id, sid, ad)
        await conn.execute(
            "insert into board_values (ad_id, name, value) values (%s, 'お知らせ', %s)",
            (ad, "{献立}は晴れ"),
        )
        shown, _ = await own_now(conn, sid, None)
        assert _vars(shown)["お知らせ"] == "{献立}は晴れ"


async def test_an_ad_without_names_is_unchanged(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        sid = await _slot(conn, org)
        ad = await _board(conn, org, "No names here", {"x": "y"})
        await add(conn, org.id, sid, ad)
        shown, _ = await own_now(conn, sid, None)
        assert shown[0]["adParameters"] == '{"vars": {"x": "y"}}'


# The お知らせ page: any member of the owner changes a board's text.

JA = {"Accept-Language": "ja"}


async def _owner(pool: AsyncConnectionPool, email: str = "r@example.com") -> tuple[User, Org]:
    u = await owner_admin(pool, email)
    async with pool.connection() as conn:
        m = await accounts.membership(conn, u.id)
    assert m
    return u, m[0]


async def _member(pool: AsyncConnectionPool, org: Org, email: str = "staff@example.com") -> User:
    async with pool.connection() as conn:
        u = await accounts._insert_user(conn, email, "Staff")  # pyright: ignore[reportPrivateUsage]
        await conn.execute(
            "insert into org_members (org_id, user_id, role) values (%s, %s, 'member')",
            (org.id, u.id),
        )
    return u


async def _placed(pool: AsyncConnectionPool, org: Org, text: str, **kw: Any) -> tuple[UUID, UUID]:
    """A board in the org's slot's playlist: (slot, ad)."""
    async with pool.connection() as conn:
        sid = await _slot(conn, org)
        ad = await _board(conn, org, text, **kw)
        await add(conn, org.id, sid, ad)
    return sid, ad


async def test_a_member_changes_a_notice(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, org = await _owner(pool)
    sid, ad = await _placed(
        pool, org, "{お知らせ}", defaults={"お知らせ": "既定"}, name="入口"
    )
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, await _member(pool, org))
        page = await http.get("/notices", headers=JA)
        assert page.status_code == 200, page.text[-400:]
        assert "入口" in page.text and 'name="v:お知らせ"' in page.text and ">既定<" in page.text
        r = await http.post(f"/notices/{ad}", data={"v:お知らせ": "休館"})
        assert (r.status_code, r.headers["location"]) == (303, f"/notices#b-{ad}")
    async with pool.connection() as conn:
        shown, _ = await own_now(conn, sid, None)
    assert _vars(shown)["お知らせ"] == "休館"


async def test_save_notifies_the_boards_slots(pool: AsyncConnectionPool) -> None:
    u, org = await _owner(pool)
    sid, ad = await _placed(pool, org, "{お知らせ}")
    async with pool.connection() as conn:
        assert await boards.save(conn, org.id, u.id, ad, {"お知らせ": "x"}) == [sid]


async def test_removing_who_saved_a_notice_keeps_it(pool: AsyncConnectionPool) -> None:
    u, org = await _owner(pool)
    staff = await _member(pool, org)
    _, ad = await _placed(pool, org, "{お知らせ}")
    async with pool.connection() as conn:
        await boards.save(conn, org.id, staff.id, ad, {"お知らせ": "休館"})
        await accounts.remove_member(conn, org.id, staff.id, by=u)
        assert await accounts.get_user(conn, staff.id) is None
        cur = await conn.execute("select value, updated_by from board_values")
        assert await cur.fetchall() == [("休館", None)]


async def test_a_long_notice_is_refused(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await _owner(pool)
    _, ad = await _placed(pool, org, "{お知らせ}")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        r = await http.post(f"/notices/{ad}", data={"v:お知らせ": "あ" * 141}, headers=JA)
        assert r.status_code == 400 and "140文字までです。" in r.text
        assert "あ" * 141 in r.text  # what was typed stays in the field
        async with pool.connection() as conn:
            assert await boards.saved(conn, [ad]) == {}
        r = await http.post(f"/notices/{ad}", data={"v:お知らせ": "あ" * 140})
        assert r.status_code == 303


async def test_a_new_version_lists_only_its_names(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    u, org = await _owner(pool)
    sid, ad = await _placed(pool, org, "{お知らせ}")
    async with pool.connection() as conn:
        await boards.save(conn, org.id, u.id, ad, {"お知らせ": "休館"})
        await _version(conn, ad, "{告知}", {"告知": "新しい既定"})
        shown, _ = await own_now(conn, sid, None)
    assert _vars(shown) == {"告知": "新しい既定"}
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, u)
        page = (await http.get("/notices")).text
    assert 'name="v:告知"' in page and 'name="v:お知らせ"' not in page


async def test_another_orgs_board_is_404(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    _, org = await _owner(pool)
    _, ad = await _placed(pool, org, "{お知らせ}")
    other, _ = await _owner(pool, "o@example.com")
    async with ui(db_url, schema, tmp_path) as http:
        await login(pool, http, other)
        r = await http.post(f"/notices/{ad}", data={"v:お知らせ": "x"})
        assert r.status_code == 404
    async with pool.connection() as conn:
        assert await boards.saved(conn, [ad]) == {}


async def test_a_board_out_of_every_playlist_or_hidden_is_not_listed(
    pool: AsyncConnectionPool,
) -> None:
    _, org = await _owner(pool)
    _, shown_ad = await _placed(pool, org, "{お知らせ}", name="Shown")
    async with pool.connection() as conn:
        await _board(conn, org, "{お知らせ}", name="Loose")  # in no playlist
        await _board(conn, org, "Hello", name="No names")  # nothing to type
        _, hidden = await _placed(pool, org, "{お知らせ}", name="Hidden")
        await conn.execute("update ads set hidden_at = now() where id = %s", (hidden,))
        listed = await boards.listed(conn, org.id)
    assert [b.name for b in listed] == ["Shown"] and listed[0].ad_id == shown_ad
    assert listed[0].fields == [("お知らせ", "")]
