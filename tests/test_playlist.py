import asyncio
import json
import shutil
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, weather
from promoreel.accounts import Org
from promoreel.push import CHANNEL
from promoreel.media import Media
from promoreel.playlist import (
    PlaylistError,
    add,
    add_widget,
    addable,
    add_everywhere,
    create_reel,
    items,
    move,
    own_filled,
    own_now,
    parse_reel,
    parse_reel_week,
    reel_week,
    reels,
    remove,
    remove_reel,
    save_reel_week,
)
from promoreel.slots import create_slot
from promoreel.sources import Values, weather_key
from promoreel.venues import PREFECTURES


async def _org(pool: AsyncConnectionPool, email: str) -> Org:
    async with pool.connection() as conn:
        u = await accounts.sign_up(
            conn, email=email, display_name="R", org_name=f"Shop {email}", side="owner"
        )
        cur = await conn.execute("select org_id from org_members where user_id = %s", (u.id,))
        row = await cur.fetchone()
        assert row
        return Org(row[0], f"Shop {email}", "owner", "pending", "")


async def _old_org(pool: AsyncConnectionPool, email: str) -> Org:
    """An owner on a schema before 0049, written as it was: the side was 'retailer' then."""
    async with pool.connection() as conn:
        cur = await conn.execute("insert into users (email) values (%s) returning id", (email,))
        user = (await cur.fetchone() or [None])[0]
        cur = await conn.execute(
            "insert into orgs (name, side) values (%s, 'retailer') returning id",
            (f"Shop {email}",),
        )
        org = (await cur.fetchone() or [None])[0]
        await conn.execute(
            "insert into org_members (org_id, user_id, role) values (%s, %s, 'admin')", (org, user)
        )
        return Org(org, f"Shop {email}", "owner", "pending", "")


async def _slot(
    conn: AsyncConnection, org: Org, name: str = "Door", placement: str = "page"
) -> UUID:
    cur = await conn.execute(
        "select id from slots where org_id = %s and name = %s", (org.id, name)
    )
    row = await cur.fetchone()
    if row:
        return row[0]
    s = await create_slot(conn, name, placement=placement)  # type: ignore[arg-type]
    await conn.execute("update slots set org_id = %s where id = %s", (org.id, s.id))
    return s.id


async def _ad(
    conn: AsyncConnection, org: Org, seconds: float | None = 10, name: str = "Ad"
) -> UUID:
    """An ad; with `seconds`, a current version of that length. Its own insert, not create_ad:
    migration tests make ads on an older schema."""
    cur = await conn.execute(
        "insert into ads (org_id, name, created_at, updated_at) values (%s, %s, now(), now())"
        " returning id",
        (org.id, name),
    )
    row = await cur.fetchone()
    assert row
    ad = row[0]
    if seconds is not None:
        sha = f"{ad.hex}{'0' * 32}"
        await conn.execute(
            "insert into creatives (sha256, video_url, click_through, ad_parameters, creative)"
            " values (%s, '/media/assets/v.mp4', null, '{}', %s::jsonb)",
            (sha, f'{{"duration": {seconds}}}'),
        )
        cur = await conn.execute(
            "insert into ad_versions (ad_id, creative) values (%s, %s) returning id",
            (ad, sha),
        )
        row = await cur.fetchone()
        assert row
        await conn.execute("update ads set current_version = %s where id = %s", (row[0], ad))
    return ad


async def test_add_refuses_another_orgs_ad_or_slot(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        slot, theirs = await _slot(conn, a), await _ad(conn, b)
        mine = await _ad(conn, a)
        with pytest.raises(PlaylistError, match="Choose one of your videos."):
            await add(conn, a.id, slot, theirs)
        with pytest.raises(PlaylistError, match="No such slot."):
            await add(conn, b.id, slot, await _ad(conn, b))
        assert await items(conn, slot) == []
        assert (await add(conn, a.id, slot, mine)).ad_id == mine


async def test_add_refuses_an_ad_without_a_version(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        with pytest.raises(PlaylistError, match="Press Put on screens"):
            await add(conn, org.id, slot, await _ad(conn, org, None))


async def test_own_now_plays_every_item_in_order(
    pool: AsyncConnectionPool, tmp_path: object
) -> None:
    """When own content plays is the timetable's: the playlist is only what, in order."""
    org = await _org(pool, "a@example.com")
    media = Media(tmp_path, "http://promoreel.test")  # type: ignore[arg-type]
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        first, second = await _ad(conn, org, 10, "First"), await _ad(conn, org, 8, "Second")
        await add(conn, org.id, slot, first)
        await add(conn, org.id, slot, second)
        assert (await add(conn, org.id, slot, first)).position == 1  # added again: stays put

        shown, skipped = await own_now(conn, slot, media)
        assert len(shown) == 2 and skipped == []
        assert set(shown[0]) == {"item", "video", "clickThrough", "adParameters", "creative"}
        assert shown[0]["video"] == "http://promoreel.test/media/assets/v.mp4"
        assert [s["creative"]["duration"] for s in shown] == [10, 8]


async def test_own_now_skips_what_cannot_play(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        gone = await _ad(conn, org, 5, "Gone")
        await add(conn, org.id, slot, gone)
        await conn.execute("update ads set current_version = null where id = %s", (gone,))
        shown, skipped = await own_now(conn, slot, None)
        assert shown == []
        assert skipped == ["Gone: no current version"]


async def test_move_and_remove_keep_order(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        its = [await add(conn, org.id, slot, await _ad(conn, org)) for _ in range(3)]
        a, b, c = (i.id for i in its)
        await move(conn, org.id, c, -1)
        assert [i.id for i in await items(conn, slot)] == [a, c, b]
        await move(conn, org.id, a, -1)  # already first
        await move(conn, org.id, b, 1)  # already last
        assert [i.id for i in await items(conn, slot)] == [a, c, b]
        await remove(conn, org.id, a)
        assert [i.id for i in await items(conn, slot)] == [c, b]
        await move(conn, org.id, c, 1)
        assert [i.id for i in await items(conn, slot)] == [b, c]


async def test_add_everywhere_skips_slots_that_have_it(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        s1, s2 = await _slot(conn, org, "One"), await _slot(conn, org, "Two")
        ad = await _ad(conn, org)
        await add(conn, org.id, s1, ad)
        assert await add_everywhere(conn, org.id, ad) == 1
        assert await add_everywhere(conn, org.id, ad) == 0
        assert len(await items(conn, s1)) == len(await items(conn, s2)) == 1


async def test_a_full_playlist_takes_no_more(
    pool: AsyncConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("promoreel.playlist.ITEMS_MAX", 2)
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        await conn.execute("update slots set placement = 'screen' where id = %s", (slot,))
        a, b, c = await _ad(conn, org), await _ad(conn, org), await _ad(conn, org)
        await add(conn, org.id, slot, a)
        await add(conn, org.id, slot, b)
        assert (await add(conn, org.id, slot, a)).position == 1  # there already: no refusal
        with pytest.raises(PlaylistError, match="holds at most 60 items"):
            await add(conn, org.id, slot, c)
        with pytest.raises(PlaylistError, match="holds at most 60 items"):
            await add_widget(conn, org.id, slot, "weather")
        assert await add_everywhere(conn, org.id, c) == 0  # a full one is passed over
        assert [i.ad_id for i in await items(conn, slot)] == [a, b]


async def test_changes_notify(pool: AsyncConnectionPool, db_url: str) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot, ad = await _slot(conn, org), await _ad(conn, org)
    async with await AsyncConnection.connect(db_url, autocommit=True) as lc:
        await lc.execute(f"listen {CHANNEL}")
        async with pool.connection() as conn:
            await add(conn, org.id, slot, ad)
        got = await asyncio.wait_for(anext(lc.notifies()), 2)
        assert got.payload == str(slot)


async def test_addable_is_the_orgs_ads_with_a_version_by_name(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        z, m = await _ad(conn, a, name="Zed"), await _ad(conn, a, name="Mid")
        await _ad(conn, a, seconds=None, name="Draft")
        await _ad(conn, b, name="Theirs")
        got = await addable(conn, a.id)
        assert [(x.id, x.name, x.seconds) for x in got] == [(m, "Mid", 10), (z, "Zed", 10)]
        assert all(x.video and x.made for x in got)  # a poster and a date tell twins apart


async def test_add_everywhere_refuses_a_foreign_or_unsaved_ad_up_front(
    pool: AsyncConnectionPool,
) -> None:
    org, other = await _org(pool, "e@example.com"), await _org(pool, "f@example.com")
    async with pool.connection() as conn:
        theirs = await _ad(conn, other)
        draft = await _ad(conn, org, seconds=None)
        # no slots at all: nothing to add to, still refused
        with pytest.raises(PlaylistError, match="Choose one of your videos."):
            await add_everywhere(conn, org.id, theirs)
        with pytest.raises(PlaylistError, match="Press Put on screens"):
            await add_everywhere(conn, org.id, draft)


async def test_0015_gives_existing_ads_their_latest_version(
    db_url: str, bare_schema: str, tmp_path: Path
) -> None:
    from promoreel.db import migrate, open_pool

    src = Path(migrate.__code__.co_filename).parent / "migrations"
    for f in src.glob("*.sql"):
        if f.name < "0015":
            shutil.copy(f, tmp_path)
    p = await open_pool(db_url, schema=bare_schema)
    try:
        await migrate(p, tmp_path)
        org = await _old_org(p, "old@example.com")
        async with p.connection() as conn:
            ad, draft = await _ad(conn, org, None), await _ad(conn, org, None)
            versions: list[UUID] = []
            for n, at in enumerate(("2026-01-02", "2026-01-03", "2026-01-01")):
                sha = f"{n}" * 64
                await conn.execute(
                    "insert into creatives (sha256, video_url, click_through, ad_parameters,"
                    " creative) values (%s, '/v.mp4', null, '{}', '{}')",
                    (sha,),
                )
                cur = await conn.execute(
                    "insert into ad_versions (ad_id, creative, created_at)"
                    " values (%s, %s, %s) returning id",
                    (ad, sha, at),
                )
                row = await cur.fetchone()
                assert row
                versions.append(row[0])
        shutil.copy(src / "0015_own_content.sql", tmp_path)
        assert await migrate(p, tmp_path) == ["0015_own_content.sql"]
        async with p.connection() as conn:
            cur = await conn.execute(
                "select id, current_version from ads where id in (%s, %s)", (ad, draft)
            )
            got = dict(await cur.fetchall())
        assert got == {ad: versions[1], draft: None}
    finally:
        await p.close()


async def test_reels_are_named_once_per_slot(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, a)
        lunch = await create_reel(conn, a.id, slot, "ランチ", "#ff8800")
        assert await reels(conn, slot) == [lunch]
        assert (lunch.name, lunch.color) == ("ランチ", "#ff8800")
        with pytest.raises(PlaylistError, match="A reel by that name already exists."):
            await create_reel(conn, a.id, slot, "ランチ", "#000000")
        with pytest.raises(PlaylistError, match="No such slot."):
            await create_reel(conn, b.id, slot, "夕方", "#000000")
        for n in range(7):
            await create_reel(conn, a.id, slot, f"R{n}", "#000000")
        with pytest.raises(PlaylistError, match="A slot has at most 8 reels."):
            await create_reel(conn, a.id, slot, "Ninth", "#000000")
    with pytest.raises(PlaylistError, match="A reel needs a name."):
        parse_reel({"name": " ", "color": "#ff8800"})
    with pytest.raises(PlaylistError, match="Not a colour."):
        parse_reel({"name": "x", "color": "red"})
    assert parse_reel({"name": " 夕方 ", "color": "#FF8800"}) == ("夕方", "#ff8800")


async def test_remove_reel_drops_its_items_and_hours(pool: AsyncConnectionPool) -> None:
    a, b = await _org(pool, "a@example.com"), await _org(pool, "b@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, a)
        r = await create_reel(conn, a.id, slot, "ランチ", "#ff8800")
        kept = await add(conn, a.id, slot, await _ad(conn, a))
        await add(conn, a.id, slot, await _ad(conn, a), r.id)
        await save_reel_week(conn, a.id, slot, {(0, 12): r.id})
        with pytest.raises(PlaylistError, match="No such reel."):
            await remove_reel(conn, b.id, r.id)
        await remove_reel(conn, a.id, r.id)
        assert await reels(conn, slot) == []
        assert await reel_week(conn, slot) == {}
        assert [i.id for i in await items(conn, slot)] == [kept.id]


async def test_an_ad_can_be_in_two_reels_once_each(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot, other = await _slot(conn, org), await _slot(conn, org, "Aisle")
        r = await create_reel(conn, org.id, slot, "ランチ", "#ff8800")
        theirs = await create_reel(conn, org.id, other, "ランチ", "#ff8800")
        ad, only_in_reel = await _ad(conn, org), await _ad(conn, org)
        await add(conn, org.id, slot, ad)
        await add(conn, org.id, slot, ad, r.id)
        await add(conn, org.id, slot, ad, r.id)
        assert [i.ad_id for i in await items(conn, slot)] == [ad]
        assert [i.ad_id for i in await items(conn, slot, r.id)] == [ad]
        with pytest.raises(PlaylistError, match="No such reel."):
            await add(conn, org.id, slot, ad, theirs.id)
        await add(conn, org.id, slot, only_in_reel, r.id)
        assert await add_everywhere(conn, org.id, only_in_reel) == 2  # both default reels
        assert [i.ad_id for i in await items(conn, slot)] == [ad, only_in_reel]


async def test_move_takes_an_item_any_distance(pool: AsyncConnectionPool) -> None:
    """A tile dragged across the reel: out of its place, into the new one; past an end, the end."""
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        a, b, c, d = [(await add(conn, org.id, slot, await _ad(conn, org))).id for _ in range(4)]
        await move(conn, org.id, d, -3)
        assert [i.id for i in await items(conn, slot)] == [d, a, b, c]
        await move(conn, org.id, a, 2)
        assert [i.id for i in await items(conn, slot)] == [d, b, c, a]
        await move(conn, org.id, d, 10)
        assert [i.id for i in await items(conn, slot)] == [b, c, a, d]


async def test_move_stays_inside_the_reel(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        r = await create_reel(conn, org.id, slot, "ランチ", "#ff8800")
        a, b = [(await add(conn, org.id, slot, await _ad(conn, org))).id for _ in range(2)]
        c, d = [(await add(conn, org.id, slot, await _ad(conn, org), r.id)).id for _ in range(2)]
        await move(conn, org.id, c, -1)
        assert [i.id for i in await items(conn, slot, r.id)] == [c, d]
        await move(conn, org.id, d, -1)
        assert [i.id for i in await items(conn, slot, r.id)] == [d, c]
        assert [i.id for i in await items(conn, slot)] == [a, b]


async def test_a_reel_with_nothing_playable_plays_the_default(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        r = await create_reel(conn, org.id, slot, "ランチ", "#ff8800")
        await add(conn, org.id, slot, await _ad(conn, org, 10, "Def"))
        default = (await own_now(conn, slot, None))[0]
        assert len(default) == 1
        assert (await own_now(conn, slot, None, r.id))[0] == default  # empty
        gone = await _ad(conn, org, 5, "Gone")
        await add(conn, org.id, slot, gone, r.id)
        await conn.execute("update ads set current_version = null where id = %s", (gone,))
        shown, skipped = await own_now(conn, slot, None, r.id)
        assert shown == default and skipped == ["Gone: no current version"]
        await add(conn, org.id, slot, await _ad(conn, org, 7, "Lunch"), r.id)
        shown, _ = await own_now(conn, slot, None, r.id)
        assert [s["creative"]["duration"] for s in shown] == [7]


async def test_save_reel_week_refuses_another_slots_reel(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot, other = await _slot(conn, org), await _slot(conn, org, "Aisle")
        r = await create_reel(conn, org.id, slot, "ランチ", "#ff8800")
        theirs = await create_reel(conn, org.id, other, "ランチ", "#ff8800")
        with pytest.raises(PlaylistError, match="No such reel."):
            await save_reel_week(conn, org.id, slot, {(0, 12): theirs.id})
        assert await reel_week(conn, slot) == {}
        await save_reel_week(conn, org.id, slot, {(0, 12): r.id})
        assert await reel_week(conn, slot) == {(0, 12): r.id}
        await save_reel_week(conn, org.id, slot, {})
        assert await reel_week(conn, slot) == {}
    assert parse_reel_week({"c-0-12": str(r.id), "c-0-13": ""}) == {(0, 12): r.id}
    with pytest.raises(PlaylistError, match="No such reel."):
        parse_reel_week({"c-0-0": "not-a-uuid"})


async def test_add_widget_appends_once(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org, placement="screen")
        a = await add_widget(conn, org.id, slot, "weather")
        again = await add_widget(conn, org.id, slot, "weather")
        assert (a.widget, a.ad_id, a.seconds, a.video) == ("weather", None, 30.0, None)
        assert again.id == a.id
        assert [i.widget for i in await items(conn, slot)] == ["weather"]


async def test_widgets_and_an_ad_share_a_reel_and_move_like_a_video(
    pool: AsyncConnectionPool,
) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org, placement="screen")
        await add(conn, org.id, slot, await _ad(conn, org))
        w = await add_widget(conn, org.id, slot, "weather")
        await add_widget(conn, org.id, slot, "news")
        assert [i.widget for i in await items(conn, slot)] == [None, "weather", "news"]
        await move(conn, org.id, w.id, -1)
        assert [i.widget for i in await items(conn, slot)] == ["weather", None, "news"]
        await remove(conn, org.id, w.id)
        assert [i.widget for i in await items(conn, slot)] == [None, "news"]


async def test_unknown_widget_is_refused(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        with pytest.raises(PlaylistError, match="Choose a widget."):
            await add_widget(conn, org.id, slot, "clock")


async def test_a_page_slot_takes_no_widget(pool: AsyncConnectionPool) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot = await _slot(conn, org)
        with pytest.raises(PlaylistError, match="Widgets are for screens."):
            await add_widget(conn, org.id, slot, "weather")


TODAY = date(2026, 12, 17)
FORECAST = {
    "date": "2026-12-17", "lead": {"day": "today", "words": "晴れ"}, "pops": [10], "next": None,
    "week": [],
}  # fmt: skip


class _Sources:
    """Answers each key with fixed values, as the source entities would."""

    def __init__(self, values: dict[str, dict[str, str]]) -> None:
        self.values = values

    async def get(self, key: str) -> Values:
        return Values(self.values.get(key, {}), 60)


async def _widget_slot(
    conn: AsyncConnection, org: Org, prefecture: int | None, *widgets: str,
    name: str = "Door",
) -> tuple[UUID, UUID]:
    """A slot with an ad then these widgets; and a screen of it at a venue in the prefecture."""
    slot = await _slot(conn, org, name, "screen")
    await add(conn, org.id, slot, await _ad(conn, org))
    for w in widgets:
        await add_widget(conn, org.id, slot, w)
    venue = None
    if prefecture:
        cur = await conn.execute(
            "insert into venues (org_id, name, prefecture) values (%s, 'V', %s) returning id",
            (org.id, prefecture),
        )
        venue = (await cur.fetchone() or [None])[0]
    cur = await conn.execute(
        "insert into screens (slot_id, name, token_hash, venue_id)"
        " values (%s, 'T', gen_random_uuid()::text, %s) returning id",
        (slot, venue),
    )
    return slot, (await cur.fetchone() or [None])[0]


FEED = {
    "source": "NHK",
    "items": [{"title": "見出し1", "at": "2026-12-17T03:00:00+00:00"}],
}


def _tokyo(news: bool = False) -> _Sources:
    v = {weather_key(13): {weather.FORECAST: json.dumps(FORECAST)}}
    if news:
        v["rss:https://93.184.216.34/feed"] = {"ニュース": json.dumps(FEED)}
    return _Sources(v)


async def test_widget_entry_in_place(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot, screen = await _widget_slot(conn, org, 13, "weather", "news")
        await conn.execute(
            "update slots set news_url = 'https://93.184.216.34/feed' where id = %s", (slot,)
        )
        own, _, _ = await own_filled(
            conn, _tokyo(news=True), slot, Media(tmp_path, "http://x"), None, screen, TODAY  # type: ignore[arg-type]
        )
    assert "video" in own[0]
    assert own[1] == {
        "widget": "weather", "seconds": 30, "place": PREFECTURES[12], "forecast": FORECAST,
    }  # fmt: skip
    assert own[2] == {"widget": "news", "seconds": 30, "zone": "Asia/Tokyo", **FEED}


async def test_news_needs_a_feed_not_a_prefecture(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    org = await _org(pool, "a@example.com")
    media = Media(tmp_path, "http://x")
    async with pool.connection() as conn:
        slot, screen = await _widget_slot(conn, org, None, "news")
        own, skipped, _ = await own_filled(
            conn, _tokyo(news=True), slot, media, None, screen, TODAY  # type: ignore[arg-type]
        )
        assert [("widget" in e) for e in own] == [False] and skipped == ["news: nothing to show"]
        await conn.execute(
            "update slots set news_url = 'https://93.184.216.34/feed' where id = %s", (slot,)
        )
        own, skipped, _ = await own_filled(
            conn, _tokyo(news=True), slot, media, None, screen, TODAY  # type: ignore[arg-type]
        )
    assert own[-1]["widget"] == "news" and not skipped


async def test_widget_skipped_without_prefecture_or_forecast(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    org = await _org(pool, "a@example.com")
    media = Media(tmp_path, "http://x")
    async with pool.connection() as conn:
        slot, screen = await _widget_slot(conn, org, None, "weather")
        own, skipped, _ = await own_filled(conn, _tokyo(), slot, media, None, screen, TODAY)  # type: ignore[arg-type]
        assert [("widget" in e) for e in own] == [False] and skipped
        slot, screen = await _widget_slot(conn, org, 13, "weather", name="Two")  # no forecast yet
        own, skipped, _ = await own_filled(
            conn, _Sources({}), slot, media, None, screen, TODAY  # type: ignore[arg-type]
        )
        assert [("widget" in e) for e in own] == [False] and skipped


async def test_no_widgets_without_a_screen(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot, _ = await _widget_slot(conn, org, 13, "weather")
        own, skipped, _ = await own_filled(
            conn, _tokyo(), slot, Media(tmp_path, "http://x"), None, None, TODAY  # type: ignore[arg-type]
        )
    assert all("widget" not in e for e in own) and skipped


async def test_yesterdays_forecast_is_skipped(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    org = await _org(pool, "a@example.com")
    async with pool.connection() as conn:
        slot, screen = await _widget_slot(conn, org, 13, "weather")
        own, skipped, _ = await own_filled(  # past midnight, before JMA's first report is fetched
            conn, _tokyo(), slot, Media(tmp_path, "http://x"), None, screen, date(2026, 12, 18)  # type: ignore[arg-type]
        )
    assert all("widget" not in e for e in own) and skipped == ["weather: nothing to show"]
