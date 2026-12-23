"""Advertisers' uploads (images, fonts): what is accepted, and the checks on the bytes."""

import asyncio
import hashlib
import logging
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
import xml.etree.ElementTree as ET
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

EXTS = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "svg": "image/svg+xml",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "mp4": "video/mp4",
}
MAX_ASSET = 10 * 1024 * 1024
MAX_VIDEO = 500 * 1024 * 1024
ORG_QUOTA = 5 * 1024**3  # bytes one organisation may upload in total
KEEP_AFTER_SETTLED = timedelta(days=90)  # how long an IO's files stay once its settlement closed
_FILES_LOCK = 0x66696C65  # "file"
SHA256 = re.compile(r"[0-9a-f]{64}")

# User-facing English, passed through t() by the routes.
BAD_EXT = "Only PNG, JPEG, WebP, SVG, WOFF2, TTF and MP4 files can be used."
TOO_BIG = "A file is larger than 10 MB."
VIDEO_TOO_BIG = "A video is larger than 500 MB."
MISMATCH = "The file doesn't match its name."
BAD_SVG = "This SVG has scripts or links in it and can't be used."
FOREIGN_SVG = "This SVG has parts the editor can't show. Save it as plain SVG and try again."
NOT_ARRIVED = "The upload didn't arrive. Try again."
QUOTA_FULL = "Uploads are full (5 GB). Delete files you no longer use."

# a url( that points anywhere but #id: a fetch from an ad on an owner's page is tracking
_EXTERNAL_URL = re.compile(r"url\(\s*+(?!['\"]?\s*#)", re.I)
_SVG_NS = "{http://www.w3.org/2000/svg}"
_XLINK_XML = ("{http://www.w3.org/1999/xlink}", "{http://www.w3.org/XML/1998/namespace}")
# Editor data: browsers ignore it and it carries no script, so it is allowed anywhere.
_EDITOR_NS = (
    "{http://www.inkscape.org/namespaces/inkscape}",
    "{http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd}",
)
# Metadata (RDF, Dublin Core, Creative Commons): allowed only inside an SVG <metadata>.
_META_NS = (
    "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}",
    "{http://purl.org/dc/elements/1.1/}",
    "{http://creativecommons.org/ns#}",
)
_REFUSED_ELEMENTS = {"script", "foreignobject"}
_ANIMATING = {"set", "animate", "animatetransform", "animatemotion"}


class AssetError(ValueError):
    """The message is user-facing English, passed through t()."""


def put_content_type(ext: str) -> str:
    """What a presigned PUT signs: an SVG goes up as octet-stream until it is checked."""
    return "application/octet-stream" if ext == "svg" else EXTS[ext]


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _check_svg(data: bytes) -> None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AssetError(MISMATCH) from None
    low = text.lower()
    if "<!doctype" in low or "<!entity" in low:  # before parsing: no entity expansion at all
        raise AssetError(FOREIGN_SVG)
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, RecursionError):
        raise AssetError(MISMATCH) from None
    if _local(root.tag).lower() != "svg":
        raise AssetError(MISMATCH)
    in_metadata = {
        d for m in root.iter(_SVG_NS + "metadata") for d in m.iter()
    }  # a metadata element and everything in it
    for el in root.iter():
        # XHTML and the like run script in a served SVG; only what is known to be inert passes
        if not el.tag.startswith((_SVG_NS, *_EDITOR_NS)) and not (
            el in in_metadata and el.tag.startswith(_META_NS)
        ):
            raise AssetError(FOREIGN_SVG)
        tag = _local(el.tag).lower()
        if tag in _REFUSED_ELEMENTS:
            raise AssetError(BAD_SVG)
        if tag == "style" and _bad_css(el.text or ""):
            raise AssetError(BAD_SVG)
        for name, value in el.attrib.items():
            if name.startswith("{") and not (
                name.startswith((*_XLINK_XML, *_EDITOR_NS))
                or (el in in_metadata and name.startswith(_META_NS))
            ):
                raise AssetError(FOREIGN_SVG)
            attr = _local(name).lower()
            v = value.strip().lower()
            if attr.startswith("on") or _bad_css(value):
                raise AssetError(BAD_SVG)
            if attr == "href" and not (v.startswith("#") or v.startswith("data:image/")):
                raise AssetError(BAD_SVG)
            if tag in _ANIMATING and attr == "attributename":
                target = v.rsplit(":", 1)[-1]
                if target == "href" or target.startswith("on"):
                    raise AssetError(BAD_SVG)


def _bad_css(s: str) -> bool:
    return bool(_EXTERNAL_URL.search(s)) or "@import" in s.lower() or "\\" in s


def max_size(ext: str) -> int:
    return MAX_VIDEO if ext == "mp4" else MAX_ASSET


def check_video_head(head: bytes) -> None:
    """An MP4 starts with a box whose type, at bytes 4-8, is ftyp."""
    if head[4:8] != b"ftyp":
        raise AssetError(MISMATCH)


def hash_chunks(chunks: Iterable[bytes]) -> tuple[str, bytes]:
    """The sha256 (hex) of the pieces and the first 12 bytes, without holding them all."""
    h = hashlib.sha256()
    head = b""
    for c in chunks:
        h.update(c)
        if len(head) < 12:
            head = (head + c)[:12]
    return h.hexdigest(), head


def check(data: bytes, sha256: str, ext: str) -> None:
    """Raises AssetError unless `data` is an allowed type, small enough, hashes to `sha256`
    and looks like `ext`; an SVG must also be free of scripts and links."""
    if ext not in EXTS:
        raise AssetError(BAD_EXT)
    if ext == "mp4":  # videos are streamed: see check_video_head
        raise AssetError(MISMATCH)
    if len(data) > MAX_ASSET:
        raise AssetError(TOO_BIG)
    if hashlib.sha256(data).hexdigest() != sha256:
        raise AssetError(MISMATCH)
    if ext == "svg":
        return _check_svg(data)
    ok = {
        "png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "jpg": data.startswith(b"\xff\xd8\xff"),
        "jpeg": data.startswith(b"\xff\xd8\xff"),
        "webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP",
        "woff2": data.startswith(b"wOF2"),
        "ttf": data.startswith((b"\x00\x01\x00\x00", b"true")),  # not OTTO: Cuelay subsets to TTF
    }[ext]
    if not ok:
        raise AssetError(MISMATCH)


async def hold(conn: AsyncConnection, shared: bool = False) -> None:
    """Until the transaction ends: shared, no file is released under what the caller writes or
    starts to use; not shared, nothing is written or newly used while the caller releases."""
    # ponytail: one lock for every file; a key per hash if uploads queue behind deletes.
    f = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    await conn.execute(f"select {f}(%s)", (_FILES_LOCK,))


async def register(conn: AsyncConnection, sha256: str, ext: str) -> None:
    """Call `hold(conn, shared=True)` before the bytes are written."""
    await conn.execute(
        "insert into assets (sha256, ext) values (%s, %s) on conflict do nothing", (sha256, ext)
    )


async def registered(conn: AsyncConnection, sha256: str, ext: str) -> bool:
    """Whether the file is stored; it stays so until the caller's transaction ends."""
    await hold(conn, shared=True)
    cur = await conn.execute("select 1 from assets where sha256 = %s and ext = %s", (sha256, ext))
    return await cur.fetchone() is not None


async def over_quota(
    conn: AsyncConnection, org_id: UUID, name: str, size: int, staged: str = ""
) -> bool:
    """Whether `size` more bytes take the org's uploads past ORG_QUOTA; a file it already has
    (`name`, <sha256>.<ext>) costs nothing, and its own reservation `staged` isn't counted."""
    cur = await conn.execute(
        "select coalesce(sum(size) filter (where name <> %s), 0) + %s > %s"
        " and not coalesce(bool_or(name = %s), false)"
        " from org_files where org_id = %s",
        (staged, size, ORG_QUOTA, name, org_id),
    )
    row = await cur.fetchone()
    return bool(row and row[0])


async def count(conn: AsyncConnection, org_id: UUID, name: str, size: int) -> None:
    """Counts `size` bytes against the org as `name`, once."""
    await hold(conn, shared=True)
    await conn.execute(
        "insert into org_files (org_id, name, size) values (%s, %s, %s) on conflict do nothing",
        (org_id, name, size),
    )


_NAME = re.compile(r"[0-9a-f]{64}\.\w+")
_TEXT = "c.video_url || c.ad_parameters || c.creative::text"  # where a creative names its files
# The one rule for "in use". A file (`names`) is used, by `org` or with none by anyone, when its
# hash is in: a library row; a live ad's project; a version an IO holds, or a live ad's version
# that no IO used or that is its current one (playlists, the sample and own screens play it); a
# venue's photo; a kept slide show template; the site's logo (the house's). An ad is live while
# it isn't deleted (hidden) or an IO holds a version of it. An IO holds what it uses (a line, a
# schedule, a booking, a stop) until its settlement has been closed for `keep`: no day waiting,
# since the last was decided; without days, since it was declined, expired or withdrawn. A
# booking with no IO holds for good, and so does the creative of a booking that no ad has
# (ingested from the command line).
_USED = f"""
with n as (select name, left(name, 64) as sha from unnest(%(names)s::text[]) as name),
closed as (
    select i.id, case when d.n > 0 then case when not d.open then d.last end
                      when i.status in ('declined', 'expired', 'withdrawn') then i.decided_at
                 end as at
    from ios i cross join lateral (
        select count(*) as n, max(d.decided_at) as last,
               coalesce(bool_or(d.status = 'waiting' or d.decided_at is null), false) as open
        from io_days d join io_lines l on l.id = d.line_id where l.io_id = i.id) d),
uses as (
    select l.version_id as vid, l.io_id from io_lines l where l.version_id is not null
    union all select x.version_id, l.io_id from booking_ads x
        left join io_lines l on l.booking_id = x.booking_id
    union all select v.id, l.io_id from bookings b join ad_versions v on v.creative = b.creative
        left join io_lines l on l.booking_id = b.id
    union all select v.id, l.io_id from bookings b
        join ad_versions v on v.ad_id = any(b.stopped_ads)
        left join io_lines l on l.booking_id = b.id),
ver as (
    select v.id, v.ad_id, v.creative, count(u.vid) > 0 as io_used,
           coalesce(bool_or(u.vid is not null and coalesce(c.at, 'infinity')
                            > coalesce(%(at)s, now()) - %(keep)s), false) as io_held
    from ad_versions v left join uses u on u.vid = v.id left join closed c on c.id = u.io_id
    group by v.id),
live as (
    select a.id, a.project, a.current_version from ads a
    where (%(org)s::uuid is null or a.org_id = %(org)s) and (a.hidden_at is null
        or exists (select from ver v where v.ad_id = a.id and v.io_held)))
select n.name from n where
    exists (select from library l where l.sha256 = n.sha
            and (%(org)s::uuid is null or l.org_id = %(org)s))
    or exists (select from live a where position(n.sha in a.project) > 0)
    or exists (
        select from ver v join ads a on a.id = v.ad_id join creatives c on c.sha256 = v.creative
        where (%(org)s::uuid is null or a.org_id = %(org)s) and position(n.sha in {_TEXT}) > 0
          and (v.io_held or (v.ad_id in (select id from live)
                             and (not v.io_used or v.id = a.current_version))))
    or exists (select from venues s where position(n.sha in s.photo) > 0
               and (%(org)s::uuid is null or s.org_id = %(org)s))
    or exists (select from slide_templates s where position(n.sha in s.project) > 0
               and (%(org)s::uuid is null or s.org_id = %(org)s))
    or exists (select from install i where position(n.sha in i.logo) > 0 and (%(org)s::uuid is null
               or exists (select from orgs o where o.id = %(org)s and o.house)))
    or (%(org)s::uuid is null and exists (
        select from bookings b join creatives c on c.sha256 = b.creative
        where position(n.sha in {_TEXT}) > 0
          and not exists (select from ad_versions v where v.creative = c.sha256)))
"""


async def used(
    conn: AsyncConnection, names: list[str], org_id: UUID | None, at: datetime | None = None
) -> set[str]:
    """Which of `names` (<sha256>.<ext>) the org still uses; with no org, anyone. `at` is now."""
    cur = await conn.execute(
        _USED,
        {"names": names, "org": org_id, "at": at, "keep": KEEP_AFTER_SETTLED},
    )
    return {r[0] for r in await cur.fetchall()}


async def release(
    conn: AsyncConnection, org_id: UUID, names: list[str], at: datetime | None = None
) -> list[str]:
    """Stops counting the files of `names` the org no longer uses; reservations are left alone.
    Returns those nobody counts or uses any more, no longer registered: the caller deletes their
    bytes with `unlink` once this transaction has committed."""
    names = [n for n in names if _NAME.fullmatch(n)]
    if not names:
        return []
    await hold(conn)
    rest = sorted(set(names) - await used(conn, names, org_id, at))
    await conn.execute(
        "delete from org_files where org_id = %s and name = any(%s)", (org_id, rest)
    )
    cur = await conn.execute("select name from org_files where name = any(%s)", (rest,))
    kept = {r[0] for r in await cur.fetchall()} | await used(conn, rest, None, at)
    free = [n for n in rest if n not in kept]
    await conn.execute("delete from assets where sha256 || '.' || ext = any(%s)", (free,))
    return free


async def in_ads(conn: AsyncConnection, ad_id: UUID | None = None) -> dict[UUID, list[str]]:
    """Each org's counted files that could be released: those `ad_id` names in its project or
    versions, or, with no ad, those any version or any deleted (hidden) ad's project names (an
    ad not deleted uses all its project names)."""
    cur = await conn.execute(
        f"""select f.org_id, array_agg(distinct f.name) from org_files f
            join ads a on a.org_id = f.org_id
            left join ad_versions v on v.ad_id = a.id
            left join creatives c on c.sha256 = v.creative
            where (%(ad)s::uuid is null or a.id = %(ad)s) and f.name ~ '^[0-9a-f]{{64}}[.]'
              and (position(left(f.name, 64) in {_TEXT}) > 0
                   or ((%(ad)s::uuid is not null or a.hidden_at is not null)
                       and position(left(f.name, 64) in a.project) > 0))
            group by f.org_id""",
        {"ad": ad_id},
    )
    return {r[0]: r[1] for r in await cur.fetchall()}


async def release_settled(conn: AsyncConnection, now: datetime) -> list[str]:
    """The sweep's daily step: releases, for every org, the files its ads name that nothing uses
    any more (their IOs closed KEEP_AFTER_SETTLED ago), and gives back the room of uploads that
    never finished (their presigned URL died after 10 minutes). Returns the names to `unlink`."""
    await hold(conn)
    await conn.execute(
        "delete from org_files where name like 'staged:%%' and at < %s", (now - timedelta(days=1),)
    )
    free: list[str] = []
    for org_id, names in (await in_ads(conn)).items():
        free += await release(conn, org_id, names, now)
    return free


async def unlink(
    pool: AsyncConnectionPool, names: list[str], delete: Callable[[str], None]
) -> None:
    """Deletes released files' bytes with `delete` (Media.delete), after the release committed;
    not one stored again since. A failure is logged: the bytes stay, uncounted."""
    for name in names:
        try:
            async with pool.connection() as conn:
                await hold(conn)  # no upload of the same file lands between the check and here
                if not await registered(conn, *name.split(".")):
                    await asyncio.to_thread(delete, name)
        except Exception:
            logging.getLogger("promoreel").exception("Deleting the file %s failed", name)
