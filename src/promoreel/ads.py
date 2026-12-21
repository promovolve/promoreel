"""An advertiser's ad: its Cuelay project, and the versions frozen from it.
Functions take `conn`, never commit."""

import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, cast
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import assets as asset_store
from promoreel import variables, widgets
from promoreel.bookings import notify_slot
from promoreel.creatives import ASSET, HTTP, IngestError, check_creative, store
from promoreel.media import Media, map_srcs

TOO_LONG = 30.5  # an ad is 30 s at most (as the page rounds, an encoder's 30.09 s is 30 s)

MAX_PROJECT = 20 * 1024 * 1024


class AdError(ValueError):
    pass


@dataclass(frozen=True)
class Ad:
    id: UUID
    org_id: UUID
    name: str
    project: str
    created_at: datetime
    updated_at: datetime
    frozen_at: datetime | None  # last made into a version (or found to be one already)

    @property
    def behind(self) -> bool:
        """Saved since it was last frozen: what plays (bookings, own screens) lacks these edits."""
        return bool(self.project and self.frozen_at and self.updated_at > self.frozen_at)


@dataclass(frozen=True)
class Version:
    id: UUID
    ad_id: UUID
    creative: str
    created_at: datetime
    video_name: str | None = None
    video_url: str | None = None  # a /media/ path: the poster on /ads


_COLS = "id, org_id, name, project, created_at, updated_at, frozen_at"
_VCOLS = "id, ad_id, creative, created_at"


async def create_ad(conn: AsyncConnection, org_id: UUID, name: str = "Untitled") -> Ad:
    cur = await conn.execute(
        f"""insert into ads (org_id, name, created_at, updated_at)
            values (%s, %s, clock_timestamp(), clock_timestamp()) returning {_COLS}""",
        (org_id, name),
    )
    row = await cur.fetchone()
    assert row
    return Ad(*row)


async def org_ad(conn: AsyncConnection, org_id: UUID, ad_id: UUID) -> Ad | None:
    cur = await conn.execute(
        f"select {_COLS} from ads where id = %s and org_id = %s and hidden_at is null",
        (ad_id, org_id),
    )
    row = await cur.fetchone()
    return Ad(*row) if row else None


async def latest_version_at(conn: AsyncConnection, ad_id: UUID) -> datetime | None:
    """When the ad's newest version was made; None before its first."""
    cur = await conn.execute("select max(created_at) from ad_versions where ad_id = %s", (ad_id,))
    row = await cur.fetchone()
    return row[0] if row else None


async def booked(
    conn: AsyncConnection, org_id: UUID, now: datetime
) -> dict[UUID, list[tuple[UUID, str, date]]]:
    """The org's ads a booking plays or will, or an application waits with (remove_ad refuses
    them): each (IO id, number, last day)."""
    cur = await conn.execute(
        "select v.ad_id, i.id, i.number, max(coalesce(b.last_day, l.last_day))"
        " from io_lines l join ios i on i.id = l.io_id join slots s on s.id = l.slot_id"
        " left join bookings b on b.id = l.booking_id"
        " cross join lateral (select (%(now)s at time zone s.timezone)::date as today) z"
        " join ad_versions v on v.id = l.version_id or v.id in (select x.version_id"
        "  from booking_ads x where x.booking_id = b.id and coalesce(x.day, z.today) >= z.today)"
        " join ads a on a.id = v.ad_id where a.org_id = %(org)s and (i.status = 'pending'"
        "  or (i.status = 'accepted' and b.status = 'active' and b.last_day >= z.today))"
        " group by v.ad_id, i.id, i.number order by i.number",
        {"now": now, "org": org_id},
    )
    out: dict[UUID, list[tuple[UUID, str, date]]] = {}
    for ad, io, number, last in await cur.fetchall():
        out.setdefault(ad, []).append((io, number, last))
    return out


async def remove_ad(conn: AsyncConnection, org_id: UUID, ad_id: UUID, now: datetime) -> str:
    """ "deleted" when nothing records it; "hidden" when an IO line, a schedule, a stop, or a
    result (views, scan links, answers) names it or its creative: records keep it. Refused while
    it is booked, or in a draft line or a playlist."""
    cur = await conn.execute(
        "select from ads where id = %s and org_id = %s and hidden_at is null for update",
        (ad_id, org_id),
    )
    if await cur.fetchone() is None:
        raise AdError("No such ad.")
    used = (
        "select i.status = 'draft' from io_lines l join ios i on i.id = l.io_id"
        " join ad_versions v on v.id = l.version_id where v.ad_id = %(ad)s"
        " union all select false from booking_ads x join ad_versions v on v.id = x.version_id"
        " where v.ad_id = %(ad)s"
        " union all select false from bookings where %(ad)s = any(stopped_ads)"
        " union all select false from ad_versions v where v.ad_id = %(ad)s and ("
        "  exists (select from views w where w.creative = v.creative)"
        "  or exists (select from short_links k where k.creative = v.creative)"
        "  or exists (select from answers n where n.creative = v.creative))"
    )
    found = {r[0] for r in await (await conn.execute(used, {"ad": ad_id})).fetchall()}
    if True in found:
        raise AdError("It's in an application. Remove it there first.")
    cur = await conn.execute("select from playlist where ad_id = %s limit 1", (ad_id,))
    if await cur.fetchone() is not None:
        raise AdError("It's in a playlist. Take it out there first.")
    if ad_id in await booked(conn, org_id, now):
        raise AdError("It's booked, so it can't be deleted until the booking ends.")
    if found:
        await conn.execute("update ads set hidden_at = now() where id = %s", (ad_id,))
        return "hidden"
    await conn.execute("update ads set current_version = null where id = %s", (ad_id,))
    await conn.execute("delete from ad_versions where ad_id = %s", (ad_id,))
    await conn.execute("delete from ads where id = %s", (ad_id,))
    return "deleted"


async def in_playlists(
    conn: AsyncConnection, org_id: UUID
) -> dict[UUID, list[tuple[UUID, str, str | None]]]:
    """The org's ads some playlist plays (remove_ad refuses them): each (slot id, slot name,
    playlist name; None for the usual playlist)."""
    cur = await conn.execute(
        "select distinct p.ad_id, s.id, s.name, r.name from playlist p"
        " join ads a on a.id = p.ad_id join slots s on s.id = p.slot_id"
        " left join reels r on r.id = p.reel_id"
        " where a.org_id = %s order by s.name, r.name nulls first",
        (org_id,),
    )
    out: dict[UUID, list[tuple[UUID, str, str | None]]] = {}
    for ad, slot, name, reel in await cur.fetchall():
        out.setdefault(ad, []).append((slot, name, reel))
    return out


async def org_ads(conn: AsyncConnection, org_id: UUID) -> list[tuple[Ad, list[Version]]]:
    """The organisation's ads with their versions: the current one first, then the newest."""
    cur = await conn.execute(
        f"select {_COLS} from ads where org_id = %s and hidden_at is null"
        " order by updated_at desc",
        (org_id,),
    )
    ads = [Ad(*r) for r in await cur.fetchall()]
    cur = await conn.execute(
        """select v.id, v.ad_id, v.creative, v.created_at,
                  (select l.name from library l
                   where l.org_id = %s
                     and '/media/assets/' || l.sha256 || '.' || l.ext = c.video_url),
                  c.video_url
           from ad_versions v join creatives c on c.sha256 = v.creative
           join ads a on a.id = v.ad_id
           where a.org_id = %s
           order by v.id = a.current_version desc nulls last, v.created_at desc""",
        (org_id, org_id),
    )
    versions: dict[UUID, list[Version]] = {}
    for r in await cur.fetchall():
        versions.setdefault(r[1], []).append(Version(*r))
    return [(a, versions.get(a.id, [])) for a in ads]


async def save_project(
    conn: AsyncConnection, org_id: UUID, ad_id: UUID, name: str, project: str
) -> bool:
    cur = await conn.execute(
        # updated_at is when the design last changed: a save that changes nothing (or only
        # the name) doesn't mark the ad as edited since its version
        # an empty name keeps the one the ad has
        """update ads set name = coalesce(nullif(%s, ''), name), project = %s, updated_at = case
             when project is distinct from %s then clock_timestamp() else updated_at end
           where id = %s and org_id = %s""",
        (name.strip(), project, project, ad_id, org_id),
    )
    return cur.rowcount == 1


LICENCE_MAX = 64 * 1024  # bytes of a font's licence text


async def freeze(
    conn: AsyncConnection,
    media: Media,
    org_id: UUID,
    ad_id: UUID,
    ad_json: str,
    assets: dict[str, str],
    licences: dict[str, str],
) -> tuple[Version, bool] | None:
    """Stores the creative from Cuelay's ad.json and ties it to the ad as a version: (version,
    True) when new; the same creative for the same ad is the version already there, (version,
    False). Files must be Promoreel's own registered ones (or fonts uploaded, named in `assets`).
    None: not this org's ad."""
    if await org_ad(conn, org_id, ad_id) is None:
        return None
    try:
        d = json.loads(ad_json)
        video, creative, params, click = (
            d["video"],
            d["creative"],
            d["adParameters"],
            d.get("clickThrough"),
        )
        if not (
            isinstance(video, str)
            and isinstance(creative, dict)
            and isinstance(params, str)
            and (click is None or isinstance(click, str))
        ):
            raise TypeError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise IngestError("It couldn't be read.") from None

    # before any file is looked up: none is released until this version names it
    await asset_store.hold(conn, shared=True)
    cur = await conn.execute(
        "select sha256 || '.' || ext from assets where sha256 = any(%s)",
        ([h for h in assets.values() if asset_store.SHA256.fullmatch(h)],),
    )
    uploaded = {r[0] for r in await cur.fetchall()}

    async def own(src: str, exts: tuple[str, ...] | None = None) -> str | None:
        path = media.stored(src)
        if path is None:
            return None
        sha, ext = path.rsplit("/", 1)[1].split(".")
        if exts and ext not in exts:
            return None
        return path if await asset_store.registered(conn, sha, ext) else None

    seconds = cast(dict[str, Any], creative).get("duration") or 0
    if not isinstance(seconds, (int, float)) or seconds >= TOO_LONG:
        raise IngestError("An ad is at most 30 seconds.")  # the minimum plays an hour rest on it
    if taken := [n for n in variables.used(creative) if n in widgets.TAKEN]:
        raise IngestError(
            "{name} can't be used: add weather and news as widgets in a playlist.",
            name=f"{{{taken[0]}}}",
        )
    video_path = await own(video, ("mp4",))
    if video_path is None:
        raise IngestError("Pick a video from your library first.")
    # What would fail on a screen: a QR code with nowhere to go is left off it, and a question
    # with no choices can't be answered.
    raw_layers: Any = cast(dict[str, Any], creative).get("layers")
    for raw in cast(list[Any], raw_layers) if isinstance(raw_layers, list) else []:
        layer = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
        content = cast(dict[str, Any], layer.get("content") or {})
        name = str(layer.get("name") or layer.get("id") or "")
        url = cast(dict[str, Any], layer.get("click") or {}).get("url")
        if url not in (None, "") and not (isinstance(url, str) and url.startswith(HTTP)):
            raise IngestError("The click-through is not an http(s) URL.")
        if content.get("kind") == "qr" and not url and not click:
            raise IngestError(
                "The QR code {name} leads nowhere: give it a link.",
                name=name,
            )
        if content.get("kind") == "card" and not content.get("choices"):
            raise IngestError("The question {name} has no choices to answer with.", name=name)

    # map_srcs is synchronous: look the files up first, then map
    srcs: list[str] = []
    map_srcs(creative, lambda src, _: srcs.append(src) if isinstance(src, str) else None)
    known = {s: await own(s) for s in srcs if not ASSET.fullmatch(s)}

    hosted: list[tuple[str, str]] = []  # (font file, licence text), written once the ad passes

    def put(src: Any, _where: str) -> Any:
        if isinstance(src, str) and ASSET.fullmatch(src):
            sha, ext = assets.get(src), src.rsplit(".", 1)[1].lower()
            if ext not in asset_store.EXTS or f"{sha}.{ext}" not in uploaded:
                raise IngestError("{src} wasn't uploaded. Try again.", src=src)
            if ext in ("ttf", "woff2"):
                text = licences.get(src, "")
                if (
                    not text
                    or len(text.encode()) > LICENCE_MAX
                    or "SIL Open Font License" not in text
                ):
                    raise IngestError("{src}: the font's licence is missing.", src=src)
                hosted.append((f"{sha}.{ext}", text))
            return f"/media/assets/{sha}.{ext}"
        if isinstance(src, str) and known.get(src):
            return known[src]
        raise IngestError(
            "Only files from your library can be used, not {src}.", src=f"{src!r:.80}"
        )

    mapped = map_srcs(creative, put)
    if click is not None and not click.startswith(HTTP):
        raise IngestError("The click-through is not an http(s) URL.")
    check_creative(mapped, "ad.json")
    for font, text in hosted:
        media.put_licence(font, text)
    c = await store(conn, video_path, click, params, mapped)
    cur = await conn.execute(
        f"""insert into ad_versions (ad_id, creative) values (%s, %s)
            on conflict (ad_id, creative) do nothing returning {_VCOLS}""",
        (ad_id, c.sha256),
    )
    row = await cur.fetchone()
    created = row is not None
    if row is None:
        cur = await conn.execute(
            f"select {_VCOLS} from ad_versions where ad_id = %s and creative = %s",
            (ad_id, c.sha256),
        )
        row = await cur.fetchone()
    assert row
    version = Version(*row)
    await conn.execute(
        "update ads set current_version = %s, frozen_at = clock_timestamp() where id = %s",
        (version.id, ad_id),
    )
    cur = await conn.execute("select slot_id from playlist where ad_id = %s", (ad_id,))
    for (slot_id,) in await cur.fetchall():
        await notify_slot(conn, slot_id)
    return version, created
