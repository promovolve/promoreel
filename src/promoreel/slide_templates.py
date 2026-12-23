"""Slide shows an organisation keeps as templates: whole Cuelay projects its next ads start from.
Functions take `conn`, never commit."""

from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from psycopg import AsyncConnection

from promoreel import assets
from promoreel.media import Media

# bytes; a picture is only a link in it, so one is some 15 KB. The picker fetches all of them.
MAX_TEMPLATE = 256 * 1024
MAX_TEMPLATES = 30  # an organisation's
NAME_MAX = 100


@dataclass(frozen=True)
class SlideTemplate:
    id: UUID
    name: str
    project: str


def ours(project: dict[str, Any], media: Media) -> bool:
    """Whether every picture and font it names is a stored file or inside it (assets/...): the
    picker draws it in every colleague's browser, which must fetch nothing from elsewhere."""
    todo: list[Any] = [v for k, v in project.items() if k != "variables"]  # those are words
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            d = cast(dict[str, Any], x)
            src = d.get("src", "assets/")
            if not isinstance(src, str) or not (src.startswith("assets/") or media.stored(src)):
                return False
            todo += d.values()
        elif isinstance(x, list):
            todo += cast(list[Any], x)
    return True


async def of_org(conn: AsyncConnection, org_id: UUID) -> list[SlideTemplate]:
    """Newest first."""
    cur = await conn.execute(
        "select id, name, project from slide_templates where org_id = %s"
        " order by created_at desc, id desc",
        (org_id,),
    )
    return [SlideTemplate(*r) for r in await cur.fetchall()]


async def add(
    conn: AsyncConnection, org_id: UUID, name: str, project: str
) -> SlideTemplate | None:
    """None when the organisation already has MAX_TEMPLATES."""
    await assets.hold(conn, shared=True)  # the files it names aren't released meanwhile
    # one save at a time, so two can't both be the last allowed
    await conn.execute("select 1 from orgs where id = %s for no key update", (org_id,))
    cur = await conn.execute(
        "insert into slide_templates (org_id, name, project) select %s, %s, %s"
        " where (select count(*) from slide_templates where org_id = %s) < %s"
        " returning id, name, project",
        (org_id, name, project, org_id, MAX_TEMPLATES),
    )
    row = await cur.fetchone()
    return SlideTemplate(*row) if row else None


async def remove(conn: AsyncConnection, org_id: UUID, template_id: UUID) -> list[str] | None:
    """Deletes it; the organisation's own files it named (<sha256>.<ext>), for `assets.release`.
    None when there is no such template."""
    cur = await conn.execute(
        """with gone as (delete from slide_templates where org_id = %s and id = %s
                         returning org_id, project)
           select array(select f.name from org_files f where f.org_id = gone.org_id
                        and position(left(f.name, 64) in gone.project) > 0) from gone""",
        (org_id, template_id),
    )
    row = await cur.fetchone()
    return row[0] if row else None
