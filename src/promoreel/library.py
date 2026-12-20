"""An advertiser's library: the videos and images it has uploaded, by name.
Functions take `conn`, never commit."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg import AsyncConnection

KIND = {
    "mp4": "video",
    "png": "image",
    "jpg": "image",
    "jpeg": "image",
    "webp": "image",
    "svg": "image",
}
PAGE = 60
_COLS = "id, sha256, ext, kind, name, width, height, duration, size, created_at"


@dataclass(frozen=True)
class Item:
    id: UUID
    sha256: str
    ext: str
    kind: str
    name: str
    width: int
    height: int
    duration: float | None
    size: int
    created_at: datetime


async def add(
    conn: AsyncConnection,
    org_id: UUID,
    sha256: str,
    ext: str,
    name: str,
    width: int,
    height: int,
    duration: float | None,
    size: int,
) -> Item:
    """The org's item for this file; the existing one when it already has it."""
    await conn.execute(
        "insert into library (org_id, sha256, ext, kind, name, width, height, duration, size)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " on conflict (org_id, sha256, ext) do nothing",
        (org_id, sha256, ext, KIND[ext], name, width, height, duration, size),
    )
    cur = await conn.execute(
        f"select {_COLS} from library where org_id = %s and sha256 = %s and ext = %s",
        (org_id, sha256, ext),
    )
    return Item(*await cur.fetchone())  # type: ignore[misc]


async def page(
    conn: AsyncConnection, org_id: UUID, kind: str, after: UUID | None
) -> tuple[list[Item], UUID | None] | None:
    """Up to PAGE items, newest first, and the id to pass as `after` for more (None: no more).
    None when `after` isn't this org's item."""
    where, args = "", ()
    if after is not None:
        cur = await conn.execute(
            "select created_at from library where org_id = %s and id = %s", (org_id, after)
        )
        row = await cur.fetchone()
        if row is None:
            return None
        where, args = "and (created_at, id) < (%s, %s)", (row[0], after)
    cur = await conn.execute(
        f"select {_COLS} from library where org_id = %s and kind = %s {where}"
        " order by created_at desc, id desc limit %s",
        (org_id, kind, *args, PAGE + 1),
    )
    items = [Item(*r) for r in await cur.fetchall()]
    more = len(items) > PAGE
    items = items[:PAGE]
    return items, items[-1].id if more else None


async def remove(conn: AsyncConnection, org_id: UUID, item_id: UUID) -> str | None:
    """Removes the item; its file's name (<sha256>.<ext>), or None when there is no such item."""
    cur = await conn.execute(
        "delete from library where org_id = %s and id = %s returning sha256 || '.' || ext",
        (org_id, item_id),
    )
    row = await cur.fetchone()
    return row[0] if row else None
