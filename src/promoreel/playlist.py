"""An owner's own content: per slot, a default reel and up to 8 named reels, each a playlist of
its ads played in order. Each hour plays the reel painted there (`reel_hours`), else the default
reel; in a kind's hours, only in the positions advertisers haven't bought.
Takes `conn`, never commits. Every change tells the screens (`notify_slot`)."""

import json
from dataclasses import dataclass
from collections.abc import Collection
from datetime import date, datetime
from typing import Any, NamedTuple
from uuid import UUID

import psycopg.errors
from psycopg import AsyncConnection

from promoreel import boards, install, sources, variables, weather, widgets
from promoreel.bookings import notify_slot
from promoreel.dayparts import COLOR, Days, Week
from promoreel.i18n import TemplateError
from promoreel.media import Media, as_obj
from promoreel.screens import prefecture
from promoreel.slots import get_slot, news_url, org_slot
from promoreel.venues import PREFECTURES


class PlaylistError(TemplateError):
    pass


# A playlist's most items: sold out, a loop list of 300 (loop.py) still gets through them all.
ITEMS_MAX = 60
FULL = "A playlist holds at most 60 items."


@dataclass(frozen=True)
class Item:
    id: UUID
    ad_id: UUID | None  # None for a widget
    name: str
    position: int
    seconds: float  # the ad's current version; 0 if it has none
    video: str | None  # its /media/ path, for the poster
    widget: str | None  # a `widgets.KINDS`, else None


_SELECT = f"""select p.id, p.ad_id, coalesce(a.name, ''), p.position,
        case when p.widget is null then coalesce((c.creative->>'duration')::float, 0)
             else {widgets.SECONDS} end, c.video_url, p.widget
    from playlist p left join ads a on a.id = p.ad_id
    left join ad_versions v on v.id = a.current_version
    left join creatives c on c.sha256 = v.creative"""


@dataclass(frozen=True)
class Reel:
    id: UUID
    slot_id: UUID
    name: str
    color: str


MAX_REELS = 8


async def reels(conn: AsyncConnection, slot_id: UUID) -> list[Reel]:
    cur = await conn.execute(
        "select id, slot_id, name, color from reels where slot_id = %s order by created_at, id",
        (slot_id,),
    )
    return [Reel(*r) for r in await cur.fetchall()]


def parse_reel(fields: dict[str, str]) -> tuple[str, str]:
    """A new reel's form: its name and colour."""
    name, color = fields.get("name", "").strip(), fields.get("color", "").strip().lower()
    if not name:
        raise PlaylistError("A reel needs a name.")
    if not COLOR.fullmatch(color):
        raise PlaylistError("Not a colour.")
    return name, color


async def create_reel(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, name: str, color: str
) -> Reel:
    """A new reel paints nothing, so screens needn't hear of it."""
    if await org_slot(conn, org_id, slot_id) is None:
        raise PlaylistError("No such slot.")
    if len(await reels(conn, slot_id)) >= MAX_REELS:
        raise PlaylistError("A slot has at most 8 reels.")
    try:
        async with conn.transaction():
            cur = await conn.execute(
                "insert into reels (slot_id, name, color) values (%s, %s, %s)"
                " returning id, slot_id, name, color",
                (slot_id, name, color),
            )
    except psycopg.errors.UniqueViolation:
        raise PlaylistError("A reel by that name already exists.") from None
    row = await cur.fetchone()
    assert row
    return Reel(*row)


async def _own_reel(conn: AsyncConnection, org_id: UUID, reel_id: UUID) -> UUID:
    """The slot a reel of this org's is on."""
    cur = await conn.execute(
        "select r.slot_id from reels r join slots s on s.id = r.slot_id"
        " where r.id = %s and s.org_id = %s",
        (reel_id, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise PlaylistError("No such reel.")
    return row[0]


async def remove_reel(conn: AsyncConnection, org_id: UUID, reel_id: UUID) -> None:
    """Its items and painted hours go with it: those hours play the default reel."""
    slot_id = await _own_reel(conn, org_id, reel_id)
    await conn.execute("delete from reels where id = %s", (reel_id,))
    await notify_slot(conn, slot_id)


async def _check_reel(conn: AsyncConnection, slot_id: UUID, reel_id: UUID | None) -> None:
    if reel_id is not None and reel_id not in {r.id for r in await reels(conn, slot_id)}:
        raise PlaylistError("No such reel.")


def parse_reel_week(fields: dict[str, str]) -> Week:
    """The reel timetable form: `c-{weekday}-{hour}` = a reel id, or empty for the default."""
    w: Week = {}
    for wd in range(7):
        for h in range(24):
            if v := fields.get(f"c-{wd}-{h}", "").strip():
                try:
                    w[wd, h] = UUID(v)
                except ValueError:
                    raise PlaylistError("No such reel.") from None
    return w


async def reel_week(conn: AsyncConnection, slot_id: UUID) -> Week:
    cur = await conn.execute(
        "select weekday, hour, reel_id from reel_hours where slot_id = %s", (slot_id,)
    )
    return {(wd, h): r for wd, h, r in await cur.fetchall()}


async def save_reel_week(conn: AsyncConnection, org_id: UUID, slot_id: UUID, w: Week) -> None:
    """Replaces which reel each own-content hour plays."""
    if await org_slot(conn, org_id, slot_id) is None:
        raise PlaylistError("No such slot.")
    if not set(w.values()) <= {r.id for r in await reels(conn, slot_id)}:
        raise PlaylistError("No such reel.")
    await conn.execute("delete from reel_hours where slot_id = %s", (slot_id,))
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into reel_hours (slot_id, weekday, hour, reel_id) values (%s, %s, %s, %s)",
            [(slot_id, wd, h, r) for (wd, h), r in w.items()],
        )
    await notify_slot(conn, slot_id)


def reel_day(rw: Week, day: date) -> Days:
    """The reel each hour of `day` plays, under any kind (in its unsold positions); an hour not
    here plays the default reel. For dayparts.in_force and next_change."""
    wd = day.weekday()
    return {day: {h: rw[wd, h] for h in range(24) if (wd, h) in rw}}


async def items(conn: AsyncConnection, slot_id: UUID, reel_id: UUID | None = None) -> list[Item]:
    """A reel's items in order; None is the default reel."""
    cur = await conn.execute(
        f"{_SELECT} where p.slot_id = %s and p.reel_id is not distinct from %s"
        " order by p.position",
        (slot_id, reel_id),
    )
    return [Item(*r) for r in await cur.fetchall()]


class Addable(NamedTuple):
    id: UUID
    name: str
    seconds: float
    video: str | None  # its /media/ path, for the poster
    made: datetime  # with the poster, tells two of the same name apart


async def addable(conn: AsyncConnection, org_id: UUID) -> list[Addable]:
    """The org's ads that have a current version, by name."""
    cur = await conn.execute(
        """select a.id, a.name, coalesce((c.creative->>'duration')::float, 0), c.video_url,
                  a.created_at
           from ads a join ad_versions v on v.id = a.current_version
           left join creatives c on c.sha256 = v.creative
           where a.org_id = %s and a.hidden_at is null order by a.name, a.created_at, a.id""",
        (org_id,),
    )
    return [Addable(*r) for r in await cur.fetchall()]


async def _check_ad(conn: AsyncConnection, org_id: UUID, ad_id: UUID) -> None:
    """The ad is the org's and has a current version (every version is 30 s at most)."""
    cur = await conn.execute(
        "select a.current_version is null from ads a where a.id = %s and a.org_id = %s"
        " and a.hidden_at is null",
        (ad_id, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise PlaylistError("Choose one of your videos.")
    if row[0]:
        raise PlaylistError("Press Put on screens in the video's editor first.")


async def add(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, ad_id: UUID, reel_id: UUID | None = None
) -> Item:
    """Appends the ad to the reel (None: the default); already there, it stays where it is."""
    if await org_slot(conn, org_id, slot_id) is None:
        raise PlaylistError("No such slot.")
    await _check_reel(conn, slot_id, reel_id)
    await _check_ad(conn, org_id, ad_id)
    await conn.execute(
        """insert into playlist (slot_id, reel_id, ad_id, position)
           select %(s)s, %(r)s, %(a)s, coalesce(max(position), 0) + 1 from playlist
           where slot_id = %(s)s and reel_id is not distinct from %(r)s having count(*) < %(m)s
           on conflict do nothing""",
        {"s": slot_id, "r": reel_id, "a": ad_id, "m": ITEMS_MAX},
    )
    got = next((i for i in await items(conn, slot_id, reel_id) if i.ad_id == ad_id), None)
    if got is None:
        raise PlaylistError(FULL)
    await notify_slot(conn, slot_id)
    return got


async def add_widget(
    conn: AsyncConnection, org_id: UUID, slot_id: UUID, widget: str, reel_id: UUID | None = None
) -> Item:
    """Appends the widget to the reel (None: the default); already there, it stays where it is."""
    if widget not in widgets.offered():
        raise PlaylistError("Choose a widget.")
    if (slot := await org_slot(conn, org_id, slot_id)) is None:
        raise PlaylistError("No such slot.")
    if slot.placement != "screen":  # a page has no screen to draw it
        raise PlaylistError("Widgets are for screens.")
    await _check_reel(conn, slot_id, reel_id)
    await conn.execute(
        """insert into playlist (slot_id, reel_id, widget, position)
           select %(s)s, %(r)s, %(w)s, coalesce(max(position), 0) + 1 from playlist
           where slot_id = %(s)s and reel_id is not distinct from %(r)s having count(*) < %(m)s
           on conflict do nothing""",
        {"s": slot_id, "r": reel_id, "w": widget, "m": ITEMS_MAX},
    )
    got = next((i for i in await items(conn, slot_id, reel_id) if i.widget == widget), None)
    if got is None:
        raise PlaylistError(FULL)
    await notify_slot(conn, slot_id)
    return got


async def add_everywhere(conn: AsyncConnection, org_id: UUID, ad_id: UUID) -> int:
    """Adds the ad to the default reel of every slot of the org whose default reel doesn't have
    it and has room; how many it was added to."""
    await _check_ad(conn, org_id, ad_id)
    cur = await conn.execute(
        """select id from slots where org_id = %s and not exists
           (select 1 from playlist where slot_id = slots.id and ad_id = %s and reel_id is null)
           and (select count(*) from playlist where slot_id = slots.id and reel_id is null) < %s
           order by created_at""",
        (org_id, ad_id, ITEMS_MAX),
    )
    slots = [r[0] for r in await cur.fetchall()]
    for s in slots:
        await add(conn, org_id, s, ad_id)
    return len(slots)


async def _own_item(
    conn: AsyncConnection, org_id: UUID, item_id: UUID
) -> tuple[UUID, UUID | None]:
    """The slot and reel an item of this org's is on."""
    cur = await conn.execute(
        "select p.slot_id, p.reel_id from playlist p join slots s on s.id = p.slot_id "
        "where p.id = %s and s.org_id = %s",
        (item_id, org_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise PlaylistError("No such item.")
    return row[0], row[1]


async def remove(conn: AsyncConnection, org_id: UUID, item_id: UUID) -> None:
    slot_id, _ = await _own_item(conn, org_id, item_id)
    await conn.execute("delete from playlist where id = %s", (item_id,))
    await notify_slot(conn, slot_id)


async def move(conn: AsyncConnection, org_id: UUID, item_id: UUID, by: int) -> None:
    """Moves the item `by` places in its reel, earlier (-) or later (+): out of its place, into the
    new one. Past an end, it goes to that end."""
    slot_id, reel_id = await _own_item(conn, org_id, item_id)
    order = [i.id for i in await items(conn, slot_id, reel_id)]
    i = order.index(item_id)
    order.insert(max(0, min(len(order) - 1, i + by)), order.pop(i))
    for pos, id in enumerate(order):
        await conn.execute("update playlist set position = %s where id = %s", (pos, id))
    await notify_slot(conn, slot_id)


async def own_now(
    conn: AsyncConnection, slot_id: UUID, media: Media | None, reel_id: UUID | None = None,
    widgets: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:  # fmt: skip
    """A reel's items' current versions as /screen/state ads, and why any was skipped. A named
    reel with nothing playable plays the default reel, so painting one never blanks a screen.
    A board's `{names}` are filled in its AdParameters' `vars`: see `_board_vars`. A widget row
    plays as `widgets[its kind]`, and is skipped without one."""
    cur = await conn.execute(
        """select a.id, a.name, a.current_version, c.video_url, c.click_through, c.ad_parameters,
                  c.creative, p.widget
           from playlist p left join ads a on a.id = p.ad_id
           left join ad_versions v on v.id = a.current_version
           left join creatives c on c.sha256 = v.creative
           where p.slot_id = %s and p.reel_id is not distinct from %s order by p.position""",
        (slot_id, reel_id),
    )
    rows = await cur.fetchall()
    values = await boards.saved(conn, [r[0] for r in rows if r[0]])
    shown: list[dict[str, Any]] = []
    skipped: list[str] = []
    for ad, name, current, video, click, params, creative, widget in rows:
        if widget:
            if e := (widgets or {}).get(widget):
                shown.append(e)
            else:
                skipped.append(f"{widget}: nothing to show")
            continue
        if current is None:
            skipped.append(f"{name}: no current version")
            continue
        shown.append(_entry(media, values, ad, click, video, params, creative))
    if reel_id is not None and not shown:
        shown, more = await own_now(conn, slot_id, media, widgets=widgets)
        skipped += more
    return shown, skipped


def _entry(
    media: Media | None, values: dict[UUID, dict[str, str]], ad: UUID, click: str | None,
    video: str, params: str, creative: Any,
) -> dict[str, Any]:  # fmt: skip
    """An ad's current version as a /screen/state entry."""
    return {
        "item": str(ad),  # which of the owner's it is: the Programme names it by this
        "video": media.url(video) if media else video,
        "clickThrough": click,
        "adParameters": _board_vars(params, creative, values.get(ad, {})),
        "creative": media.absolute(creative) if media else creative,
    }


async def sample_ads(conn: AsyncConnection) -> list[tuple[UUID, str, bool, str]]:
    """The house org's ads with a current version, by name: (id, name, in the sample, video)."""
    cur = await conn.execute(
        """select a.id, a.name, s.ad_id is not null, c.video_url from ads a
           join orgs o on o.id = a.org_id and o.house
           join ad_versions v on v.id = a.current_version
           join creatives c on c.sha256 = v.creative
           left join sample_ads s on s.ad_id = a.id
           where a.current_version is not null and a.hidden_at is null
           order by a.name, a.created_at, a.id"""
    )
    return [(r[0], r[1], r[2], r[3]) for r in await cur.fetchall()]


async def set_sample(conn: AsyncConnection, ad_ids: Collection[UUID]) -> None:
    """The sample is exactly these of the house org's ads; others are ignored."""
    await conn.execute("delete from sample_ads")
    await conn.execute(
        """insert into sample_ads select a.id from ads a join orgs o on o.id = a.org_id and o.house
           where a.id = any(%s)""",
        (list(ad_ids),),
    )
    cur = await conn.execute(
        "select id from slots where placement = 'screen' and status not in ('ended', 'rejected')"
    )
    for (slot_id,) in await cur.fetchall():  # an empty screen shows the change now
        await notify_slot(conn, slot_id)


async def sample_now(conn: AsyncConnection, media: Media) -> list[dict[str, Any]]:
    """The sample's ads as /screen/state entries, shaped as own_now's, by name."""
    cur = await conn.execute(
        """select a.id, c.click_through, c.video_url, c.ad_parameters, c.creative
           from sample_ads s join ads a on a.id = s.ad_id
           join ad_versions v on v.id = a.current_version
           join creatives c on c.sha256 = v.creative
           where a.hidden_at is null order by a.name, a.created_at, a.id"""
    )
    rows = await cur.fetchall()
    values = await boards.saved(conn, [r[0] for r in rows])
    return [_entry(media, values, *r) for r in rows]


def _board_vars(params: str, creative: Any, saved: dict[str, str]) -> str:
    """The AdParameters with every name the creative uses in `vars`: its defaults, then what
    staff saved, else "" (Cuelay leaves an unfilled `{name}` as written).
    An ad that uses no names keeps its AdParameters as stored."""
    names = variables.used(creative)
    if not names:
        return params
    try:
        p = as_obj(json.loads(params))
    except ValueError:
        p = {}
    have = {**variables.defaults(params), **saved}
    p["vars"] = {n: have.get(n, "") for n in names}
    return json.dumps(p, ensure_ascii=False)


async def own_filled(
    conn: AsyncConnection, got: sources.Sources, slot_id: UUID, media: Media,
    reel_id: UUID | None, screen_id: UUID | None, today: date,
) -> tuple[list[dict[str, Any]], list[str], list[float]]:  # fmt: skip
    """`own_now` with its widgets: `today`'s (Tokyo) forecast at the screen's venue (none without
    a screen), and the slot's news. Also, in seconds, when each source asked fetches again."""
    kinds: set[str] = set()
    if screen_id:  # the widgets of this reel, or of the default it may fall back to
        cur = await conn.execute(
            "select distinct widget from playlist where slot_id = %s and widget is not null "
            "and (reel_id is null or reel_id is not distinct from %s)",
            (slot_id, reel_id),
        )
        kinds = {r[0] for r in await cur.fetchall()}
    entries: dict[str, dict[str, Any]] = {}
    refresh: list[float] = []
    if "weather" in kinds and screen_id and (place := await prefecture(conn, screen_id)):
        w = await got.get(sources.weather_key(place))
        refresh.append(w.refresh_in)
        f = w.values.get(weather.FORECAST)
        if e := widgets.weather(PREFECTURES[place - 1], json.loads(f) if f else None, today):
            entries["weather"] = e
    if "news" in kinds and (url := await news_url(conn, slot_id)):
        n = await got.get(sources.news_key(url))
        refresh.append(n.refresh_in)
        zone = slot.timezone if (slot := await get_slot(conn, slot_id)) else install.TIMEZONE
        if e := widgets.news(json.loads(v) if (v := n.values.get("ニュース")) else None, zone):
            entries["news"] = e
    own, skipped = await own_now(conn, slot_id, media, reel_id, widgets=entries)
    return own, skipped, refresh
