"""An owner's shops: where its venue-screen slots play, for advertisers browsing them.
Functions take `conn`, never commit."""

from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from promoreel.i18n import TemplateError
from promoreel.ios import BOOKABLE, SLOT_COLS, Offerable, find_slots, starts
from promoreel.sites import shown_hosts
from promoreel.slots import Slot

# The 47, in JIS order: a venue keeps index + 1.
PREFECTURES = (
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県",
    "群馬県", "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県",
    "山梨県", "長野県", "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府",
    "兵庫県", "奈良県", "和歌山県", "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県",
    "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県",
    "鹿児島県", "沖縄県",
)  # fmt: skip
ABOUT_MAX = 400
NO_VENUE = "No such venue."
NO_KIND = "No such venue type."
KIND_NAMES = "A venue type needs a Japanese and an English name."


class VenueError(TemplateError):
    pass


@dataclass(frozen=True)
class VenueKind:
    """A venue type (種類) from the operator's list; `id` as text, as forms send it."""

    id: str
    ja: str
    en: str


async def venue_kinds(conn: AsyncConnection) -> list[VenueKind]:
    cur = await conn.execute("select id::text, ja, en from venue_kinds order by seq")
    return [VenueKind(*r) for r in await cur.fetchall()]


async def kind_names(conn: AsyncConnection, locale: str) -> dict[str, str]:
    """Each type's id and its name in `locale`, in the operator's order."""
    return {k.id: k.ja if locale == "ja" else k.en for k in await venue_kinds(conn)}


def _names(ja: str, en: str) -> tuple[str, str]:
    ja, en = ja.strip(), en.strip()
    if not (ja and en):
        raise VenueError(KIND_NAMES)
    return ja, en


async def add_kind(conn: AsyncConnection, ja: str, en: str) -> None:
    await conn.execute("insert into venue_kinds (ja, en) values (%s, %s)", _names(ja, en))


async def rename_kind(conn: AsyncConnection, kind_id: UUID, ja: str, en: str) -> None:
    cur = await conn.execute(
        "update venue_kinds set ja = %s, en = %s where id = %s", (*_names(ja, en), kind_id)
    )
    if not cur.rowcount:
        raise VenueError(NO_KIND)


async def delete_kind(conn: AsyncConnection, kind_id: UUID | str) -> None:
    """Its venues keep no type (the foreign key sets theirs to null)."""
    await conn.execute("delete from venue_kinds where id = %s", (kind_id,))


@dataclass(frozen=True)
class Venue:
    id: UUID
    org_id: UUID
    name: str
    prefecture: int | None
    city: str
    street: str
    lat: float | None  # its pin on the map; both or neither
    lng: float | None
    kind: str | None  # a VenueKind's id
    photo: str | None
    about: str
    created_at: datetime

    @property
    def address(self) -> str:
        if self.prefecture is None:
            return ""
        return PREFECTURES[self.prefecture - 1] + self.city + self.street


_COLS = (
    "id, org_id, name, prefecture, city, street, lat, lng, kind::text, photo, about, created_at"
)
_FIELDS = ("name", "prefecture", "city", "street", "lat", "lng", "kind", "about", "photo")


def _pin(lat: str, lng: str) -> tuple[float | None, float | None]:
    """A form's pin: none when both are blank, else two numbers around Japan."""
    if not lat and not lng:
        return None, None
    try:
        y, x = float(lat), float(lng)
    except ValueError:
        y = x = 0.0
    if not (20 <= y <= 46 and 122 <= x <= 154):  # nan and inf too
        raise VenueError("Put the pin in Japan.")
    return y, x


def parse(fields: dict[str, str], kinds: Collection[str]) -> dict[str, Any]:
    """A venue form's values, its type one of `kinds` (ids); the photo is whatever was sent,
    for the route to check."""
    name = fields.get("name", "").strip()
    if not name:
        raise VenueError("A venue needs a name.")
    p = fields.get("prefecture", "").strip()
    if p and not (p.isdecimal() and 1 <= int(p) <= len(PREFECTURES)):
        raise VenueError("Choose a prefecture.")
    kind = fields.get("kind", "").strip() or None
    if kind is not None and kind not in kinds:
        raise VenueError("Choose a venue type.")
    about = fields.get("about", "").strip()
    if len(about) > ABOUT_MAX:
        raise VenueError("About the venue is at most 400 characters.")
    lat, lng = _pin(fields.get("lat", "").strip(), fields.get("lng", "").strip())
    return {
        "name": name, "prefecture": int(p) if p else None, "city": fields.get("city", "").strip(),
        "street": fields.get("street", "").strip(), "lat": lat, "lng": lng, "kind": kind,
        "about": about, "photo": fields.get("photo", "").strip() or None,
    }  # fmt: skip


async def create(conn: AsyncConnection, org_id: UUID, values: dict[str, Any]) -> Venue:
    cur = await conn.execute(
        f"insert into venues (org_id, {', '.join(_FIELDS)}) values (%s{', %s' * len(_FIELDS)})"
        f" returning {_COLS}",
        (org_id, *(values[f] for f in _FIELDS)),
    )
    row = await cur.fetchone()
    assert row
    return Venue(*row)


async def update(
    conn: AsyncConnection, org_id: UUID, venue_id: UUID, values: dict[str, Any]
) -> Venue:
    cur = await conn.execute(
        f"update venues set {', '.join(f + ' = %s' for f in _FIELDS)}"
        f" where id = %s and org_id = %s returning {_COLS}",
        (*(values[f] for f in _FIELDS), venue_id, org_id),
    )
    row = await cur.fetchone()
    if not row:
        raise VenueError(NO_VENUE)
    return Venue(*row)


async def delete(conn: AsyncConnection, org_id: UUID, venue_id: UUID) -> None:
    """Refused while a screen (not removed) stands there; removed ones just lose it."""
    cur = await conn.execute(
        "select string_agg(sc.name, ', ' order by sc.name) from screens sc"
        " join venues t on t.id = sc.venue_id"
        " where t.id = %s and t.org_id = %s and sc.removed_at is null",
        (venue_id, org_id),
    )
    row = await cur.fetchone()
    if row and row[0]:
        raise VenueError("Screens are at this venue: {names}.", names=row[0])
    await conn.execute("delete from venues where id = %s and org_id = %s", (venue_id, org_id))


async def org_venues(conn: AsyncConnection, org_id: UUID) -> list[Venue]:
    cur = await conn.execute(
        f"select {_COLS} from venues where org_id = %s order by name, created_at", (org_id,)
    )
    return [Venue(*r) for r in await cur.fetchall()]


async def get(conn: AsyncConnection, venue_id: UUID) -> Venue | None:
    cur = await conn.execute(f"select {_COLS} from venues where id = %s", (venue_id,))
    row = await cur.fetchone()
    return Venue(*row) if row else None


# a place's slots, through the live screens that stand there
_LIVE = (
    "screens sc on sc.venue_id = t.id and sc.removed_at is null join slots s on s.id = sc.slot_id"
)


@dataclass(frozen=True)
class Card:
    """One entry in the advertiser's directory: a venue with its bookable slots, or a bookable slot
    in no venue."""

    venue: Venue | None
    owner: str
    slot: Slot | None  # set only when venue is None
    sites: list[str] = field(default_factory=list[str])  # a page slot's verified sites
    # the month asked for, as the booking table sells it
    offer: Offerable | None = None  # the lowest price still free
    varies: bool = False  # what is free has more than one price
    full: bool = False  # sold by the month, and nothing free
    free_from: date | None = None  # when full: the next month with something free, if soon
    opens: date | None = None  # the month its booking table opens at; None: not sold by the month


async def directory(
    conn: AsyncConnection, advertiser_id: UUID, month: date, prefecture: int | None, city: str,
    kind: str | None, placement: str | None, at: datetime | None = None,
) -> list[Card]:  # fmt: skip
    """What is free that month, then what isn't sold by the month, then what is full. In each,
    venues by area then name, then slots in no venue by owner then name. A filter that is set
    leaves out what has no value for it.

    ponytail: no paging, and find_slots makes about seven small queries a slot (0.25 s for 200
    slots on a local database); one query for them all when that is too slow."""
    cols = ", ".join("t." + c.strip() for c in _COLS.split(","))
    cur = await conn.execute(
        f"""select distinct {cols}, o.name from venues t join {_LIVE}
            join orgs o on o.id = s.org_id where {BOOKABLE}
            and (%(p)s::smallint is null or t.prefecture = %(p)s)
            and (%(c)s = '' or t.city = %(c)s) and (%(k)s::text is null or t.kind::text = %(k)s)
            and coalesce(%(pl)s, 'screen') = 'screen'
            order by t.prefecture nulls last, t.city, t.name""",
        {"p": prefecture, "c": city, "k": kind, "pl": placement},
    )
    out = [Card(Venue(*r[:-1]), r[-1], None) for r in await cur.fetchall()]
    if prefecture is None and not city and kind is None:
        cur = await conn.execute(
            f"""select {SLOT_COLS}, o.name from slots s join orgs o on o.id = s.org_id
                where {BOOKABLE} and not exists (select 1 from screens sc where
                sc.slot_id = s.id and sc.removed_at is null and sc.venue_id is not null)
                and (%(pl)s::text is null or s.placement = %(pl)s) order by o.name, s.name""",
            {"pl": placement},
        )
        rows = await cur.fetchall()
        hosts = await shown_hosts(conn, [r[0] for r in rows])
        out += [Card(None, r[-1], Slot(*r[:-1]), hosts.get(r[0], [])) for r in rows]

    async def sold(first: date) -> dict[UUID, list[Offerable]]:
        """What is on sale for the month, by venue, or by slot when it stands in none."""
        found = [o for o in await find_slots(conn, advertiser_id, first, "month", 1, at)
                 if not o.daypart.closed]  # fmt: skip
        stands = await places(conn, {o.slot.id for o in found})
        by: dict[UUID, list[Offerable]] = {}
        for o in found:
            for key in [v.id for v in stands.get(o.slot.id, [])] or [o.slot.id]:
                by.setdefault(key, []).append(o)
        return by

    def priced(card: Card) -> Card:
        if not (offers := now.get(_key(card))):
            return card
        free = [o for o in offers if not o.full]
        if not free:
            return replace(card, full=True, opens=month)
        best = min(free, key=lambda o: (o.quote.amount, -(o.daypart.least_plays or 0)))
        varies = len({o.quote.amount for o in free}) > 1
        return replace(card, offer=best, varies=varies, opens=month)

    now = await sold(month)
    out = [priced(c) for c in out]
    if any(c.full for c in out):
        for later in reversed(starts("month", month)[1:]):  # the nearest is written last
            then = await sold(later)
            out = [
                replace(c, free_from=later, opens=later)
                if c.full and any(not o.full for o in then.get(_key(c), []))
                else c
                for c in out
            ]
    return sorted(out, key=lambda c: 0 if c.offer else 2 if c.full else 1)


def _key(card: Card) -> UUID:
    at = card.venue or card.slot
    assert at
    return at.id


async def areas(conn: AsyncConnection) -> dict[int, list[str]]:
    """Each 都道府県 with a listed venue, and its 市区町村, for the directory's filters."""
    cur = await conn.execute(
        f"""select distinct t.prefecture, t.city from venues t join {_LIVE}
            join orgs o on o.id = s.org_id where {BOOKABLE} and t.prefecture is not null
            order by 1, 2"""
    )
    out: dict[int, list[str]] = {}
    for p, c in await cur.fetchall():
        out.setdefault(p, [])
        if c:
            out[p].append(c)
    return out


async def listed(conn: AsyncConnection, org_id: UUID) -> set[UUID]:
    """The org's venues advertisers see in the directory: those with a bookable slot."""
    cur = await conn.execute(
        f"""select distinct t.id from venues t join {_LIVE} join orgs o on o.id = s.org_id
            where s.org_id = %s and {BOOKABLE}""",
        (org_id,),
    )
    return {r[0] for r in await cur.fetchall()}


async def places(conn: AsyncConnection, slot_ids: Collection[UUID]) -> dict[UUID, list[Venue]]:
    """Each slot's places, by name: where its live screens stand."""
    cols = ", ".join("t." + c.strip() for c in _COLS.split(","))
    cur = await conn.execute(
        f"select distinct s.id, {cols} from venues t join {_LIVE}"
        " where s.id = any(%s) order by t.name",
        (list(slot_ids),),
    )
    out: dict[UUID, list[Venue]] = {}
    for slot_id, *row in await cur.fetchall():
        out.setdefault(slot_id, []).append(Venue(*row))
    return out
