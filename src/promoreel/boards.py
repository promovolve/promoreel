"""Boards: an owner's playlist ad with `{name}` text, filled when it plays. Staff type a board's
values on お知らせ (`board_values`, per ad).
Takes `conn`, never commits."""

from dataclasses import dataclass
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import variables
from promoreel.bookings import notify_slot

MAX = 140  # characters a notice field holds: a text layer clips what doesn't fit


async def saved(conn: AsyncConnection, ad_ids: list[UUID]) -> dict[UUID, dict[str, str]]:
    """The values staff saved, per board."""
    out: dict[UUID, dict[str, str]] = {}
    if not ad_ids:
        return out
    cur = await conn.execute(
        "select ad_id, name, value from board_values where ad_id = any(%s)", (ad_ids,)
    )
    for ad, name, value in await cur.fetchall():
        out.setdefault(ad, {})[name] = value
    return out


class NotListedError(Exception):
    """Not one of the organisation's boards on お知らせ."""


class TooLongError(Exception):
    """A value over MAX characters."""


@dataclass(frozen=True)
class Board:
    ad_id: UUID
    name: str
    video_url: str
    fields: list[
        tuple[str, str]
    ]  # (name, current text: saved, else the editor's default, else "")


async def listed(conn: AsyncConnection, org_id: UUID) -> list[Board]:
    """The org's boards for お知らせ: its ads, not hidden, in any of its playlists, whose current
    version uses a name; by name."""
    cur = await conn.execute(
        """select a.id, a.name, c.video_url, c.creative, c.ad_parameters
           from ads a join ad_versions v on v.id = a.current_version
           join creatives c on c.sha256 = v.creative
           where a.org_id = %s and a.hidden_at is null and exists (
             select 1 from playlist p join slots s on s.id = p.slot_id
             where p.ad_id = a.id and s.org_id = %s)
           order by a.name, a.id""",
        (org_id, org_id),
    )
    rows = await cur.fetchall()
    values = await saved(conn, [r[0] for r in rows])
    out: list[Board] = []
    for ad, name, video, creative, params in rows:
        used = variables.used(creative)
        if not used:
            continue
        have = {**variables.defaults(params), **values.get(ad, {})}
        out.append(Board(ad, name, video, [(n, have.get(n, "")) for n in used]))
    return out


async def save(
    conn: AsyncConnection, org_id: UUID, user_id: UUID, ad_id: UUID, values: dict[str, str]
) -> list[UUID]:
    """Saves the board's text: every name it lists, "" when not given. Raises NotListedError or
    TooLongError (nothing saved). Tells the slots whose playlists hold it; returns them."""
    board = next((b for b in await listed(conn, org_id) if b.ad_id == ad_id), None)
    if board is None:
        raise NotListedError
    text = {n: values.get(n, "") for n, _ in board.fields}
    if any(len(v) > MAX for v in text.values()):
        raise TooLongError
    for n, v in text.items():
        await conn.execute(
            "insert into board_values (ad_id, name, value, updated_by) values (%s, %s, %s, %s)"
            " on conflict (ad_id, name) do update set value = excluded.value,"
            " updated_by = excluded.updated_by, updated_at = now()",
            (ad_id, n, v, user_id),
        )
    cur = await conn.execute(
        "select distinct slot_id from playlist where ad_id = %s order by slot_id", (ad_id,)
    )
    slots = [r[0] for r in await cur.fetchall()]
    for s in slots:
        await notify_slot(conn, s)
    return slots
