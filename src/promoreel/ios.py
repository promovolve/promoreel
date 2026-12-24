"""Insertion orders: an advertiser's placements ("lines") at one owner. This is the draft half.
Functions take `conn`, never commit; `at=None` means now."""

import asyncio
import calendar
import logging
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, LiteralString, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from promoreel import accounts, coupon_fields, dayparts, install, market, payments, sales
from promoreel import settlement, variables
from promoreel.dayparts import Daypart, DaypartError, Days, Week, running_days
from promoreel.screens import paired_count
from promoreel.i18n import TemplateError
from promoreel.payments import PaymentsOff, Stripe
from promoreel import bookings
from promoreel.bookings import BookingError, Offer, check_offer, check_options, today_in
from promoreel.bookings import _till_safe  # pyright: ignore[reportPrivateUsage]
from promoreel.slots import _COLS as _SLOT_COLS  # pyright: ignore[reportPrivateUsage]
from promoreel.slots import Slot

Kind = Literal["day", "week", "month"]
MAX_COUNT = {"day": 365, "week": 52, "month": 12}
MAX_VALUE = 200

SLOT_COLS = ", ".join("s." + c.strip() for c in _SLOT_COLS.split(","))
SELLABLE = "s.status = 'active' and s.org_id is not null and o.status = 'active'"
# what an advertiser can book: for sale, and a venue-screen slot only with a screen paired to
# play on
# a test site (localhost, *.localhost, 127/8, [::1], any port) as stored; agrees with sites.is_test
TEST_HOST = r"^(localhost|.+\.localhost|127(\.[0-9]+){3}|\[::1\])(:[0-9]+)?$"
# a slot that plays on a verified public site
SITED = (
    "exists (select 1 from slot_sites ss join sites si on si.id = ss.site_id"
    " where ss.slot_id = s.id and si.removed_at is null"
    f" and si.verified_at is not null and si.host !~ '{TEST_HOST}')"
)
BOOKABLE = (
    f"{SELLABLE} and ((s.placement = 'page' and {SITED}) or exists"
    " (select 1 from screens sc where sc.slot_id = s.id and sc.removed_at is null"
    "  and sc.token_hash is not null))"
)

# a slot one of whose live screens stands at the place %(venue)s
AT_VENUE = (
    "exists (select 1 from screens sc where sc.slot_id = s.id and sc.removed_at is null"
    " and sc.venue_id = %(venue)s)"
)


log = logging.getLogger(__name__)
NO_PAYMENTS = "Card payments aren't set up here."
NO_CARD = "Add a card on Wallet first."
FULL = "{name} is full on {days}."
NOT_READY = "{owner} can't take payments yet."
DECLINED = "Your card was declined. Change it on Wallet and send again."
REPRICED = "The owner changed a price since you added it. Check the new total and send again."


class IoError(TemplateError):
    """User-facing: an English template and its values (see TemplateError)."""


@dataclass(frozen=True)
class Io:
    id: UUID
    advertiser_id: UUID
    owner_org_id: UUID
    status: str
    number: str | None
    name: str
    reference: str
    note: str
    decline_reason: str
    sent_at: datetime | None
    starts_at: datetime | None
    expires_at: datetime | None
    decided_at: datetime | None
    created_at: datetime
    fee_pct: int
    held: int
    payment_intent: str | None  # the hold on the advertiser's card, from send
    stripe_account: str | None  # the owner's, where the hold is
    offer_fields: list[dict[str, Any]]  # its coupon's, as the owner asked (coupon_fields.fit)


_IO = (
    "id, advertiser_id, owner_org_id, status, number, name, reference, note, decline_reason,"
    " sent_at, starts_at, expires_at, decided_at, created_at, fee_pct, held, payment_intent,"
    " stripe_account, offer_fields"
)


@dataclass(frozen=True)
class Line:
    id: UUID
    io_id: UUID
    slot_id: UUID
    slot_name: str
    timezone: str
    version_id: UUID | None  # None, with the ad's other fields, only while a draft has no ad
    creative: str | None
    kind: str
    count: int
    first_day: date
    last_day: date
    amount: int
    offer_title: str | None
    offer_code: str | None
    coupon_days: int
    survey: bool
    booking_id: UUID | None
    ad_name: str | None
    version_at: datetime | None
    daypart_id: UUID
    daypart_name: str  # archived dayparts' too
    screens: int | None  # the screens paired when sent; None on a page slot or a draft


_LINE = (
    "l.id, l.io_id, l.slot_id, s.name, s.timezone, l.version_id, v.creative, l.kind, l.count,"
    " l.first_day, l.last_day, l.amount, l.offer_title, l.offer_code, l.coupon_days, l.survey,"
    " l.booking_id, a.name, v.created_at, l.daypart_id, d.name, l.screens"
)
_LINE_FROM = (
    "from io_lines l join slots s on s.id = l.slot_id join dayparts d on d.id = l.daypart_id"
    " left join ad_versions v on v.id = l.version_id left join ads a on a.id = v.ad_id"
)


@dataclass(frozen=True)
class Var:
    name: str
    suggested: str
    accepted: str | None

    @property
    def changed(self) -> bool:
        return self.accepted is not None and self.accepted != self.suggested


@dataclass(frozen=True)
class Quote:
    amount: int
    first: date
    last: date
    days: list[date]  # the running days in [first, last]: the line's settlement days


@dataclass(frozen=True)
class Offerable:
    """One live daypart of a sellable slot with a price for the length searched."""

    slot: Slot
    owner_name: str
    daypart: Daypart
    quote: Quote
    left: int  # the fewest positions left on any of quote.days
    full: list[date]  # the days with none left
    week: Week  # the slot's template, for hours_text
    days: Days  # the searched dates' hours
    screens: int  # paired now; 0 on a page slot
    own: bool  # the advertiser's own slot: costs nothing

    @property
    def dates(self) -> list[date]:
        """Every date searched, first to last, whether the kind runs on it or not."""
        q = self.quote
        return [q.first + timedelta(days=i) for i in range((q.last - q.first).days + 1)]

    @property
    def day_hours(self) -> list[int]:
        """The kind's hours on each running day, aligned with quote.days."""
        return dayparts.day_hours(self.days, self.daypart.id, self.quote.days)

    @property
    def run_weekdays(self) -> list[int]:
        """The weekdays (Monday 0) the kind runs on in the booking."""
        return sorted({d.weekday() for d in self.quote.days})


def snap(kind: Kind, first: date) -> date:
    """The first day a search can start from: a week's Monday or a month's 1st, on or after."""
    if kind == "week":
        return first + timedelta(days=-first.weekday() % 7)
    if kind == "month" and first.day != 1:
        return date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return first


def last_day(kind: Kind, first: date, count: int) -> date:
    if not 1 <= count <= MAX_COUNT[kind]:
        raise IoError("Choose 1 to {max} {kind}s.", max=MAX_COUNT[kind], kind=kind)
    if kind == "day":
        return first + timedelta(days=count - 1)
    if kind == "week":
        if first.weekday() != 0:
            raise IoError("A week starts on a Monday.")
        return first + timedelta(weeks=count) - timedelta(days=1)
    if first.day != 1:
        raise IoError("A month starts on the 1st.")
    m = first.month - 1 + count - 1
    y, mo = first.year + m // 12, m % 12 + 1
    return date(y, mo, calendar.monthrange(y, mo)[1])


def quote(
    dp: Daypart, d: Days, length: Kind, first: date, count: int, *, own: bool = False
) -> Quote:
    """The one price function: days are charged per running day, weeks and months whole.

    An org's own slot costs nothing, but is still offered only by the kinds it prices."""
    last = last_day(length, first, count)
    each = {"day": dp.price_day, "week": dp.price_week, "month": dp.price_month}[length]
    if each is None:
        raise IoError("This slot isn't offered by the {kind}.", kind=length)
    days = running_days({x: d[x] for x in d if first <= x <= last}, dp.id)
    if not days:
        raise IoError("{name} doesn't run on those days.", name=dp.name)
    amount = 0 if own else each * (len(days) if length == "day" else count)
    return Quote(amount, first, last, days)


async def _left(conn: AsyncConnection, daypart_id: UUID, days: list[date]) -> dict[date, int]:
    """Positions left per day: the daypart's positions less its active bookings that day."""
    cur = await conn.execute("select positions from dayparts where id = %s", (daypart_id,))
    row = await cur.fetchone()
    if not row:
        return {}
    sold = await sales.counts(conn, daypart_id, days)
    return {d: (row[0] or 0) - n for d, (n, _) in sold.items()}


def _now(at: datetime | None) -> datetime:
    return at or datetime.now(UTC)


async def find_slots(
    conn: AsyncConnection,
    advertiser_id: UUID,
    first: date,
    kind: Kind,
    count: int,
    at: datetime | None = None,
    *,
    venue_id: UUID | None = None,
    slot_id: UUID | None = None,
) -> list[Offerable]:
    """One row per live daypart with a price for the length; full and closed ones too. Only one
    venue's slots, or one slot, when given.

    From tomorrow, or from today in the advertiser's own slots, as `add_line` takes them."""
    last = last_day(kind, first, count)  # a bad search is an error, not an empty list
    cur = await conn.execute(
        f"""select {SLOT_COLS}, o.name from slots s join orgs o on o.id = s.org_id
            where {BOOKABLE} and (%(venue)s::uuid is null or {AT_VENUE})
            and (%(slot)s::uuid is null or s.id = %(slot)s) order by o.name, s.name""",
        {"venue": venue_id, "slot": slot_id},
    )
    now = _now(at)
    out: list[Offerable] = []
    for *cols, owner_name in await cur.fetchall():
        slot = Slot(*cols)
        own = slot.org_id == advertiser_id
        if first < today_in(slot.timezone, now) + timedelta(days=0 if own else 1):
            continue
        w = await dayparts.week(conn, slot.id)
        d = await dayparts.days(conn, slot.id, first, last)
        screens = await paired_count(conn, slot.id) if slot.placement == "screen" else 0
        for dp in await dayparts.live(conn, slot.id):
            if dp.positions is None:  # held: the owner hasn't said how many share it
                continue
            try:
                q = quote(dp, d, kind, first, count, own=own)
            except IoError:
                continue
            left = await _left(conn, dp.id, q.days)
            full = [d for d in q.days if left[d] <= 0]
            least = min(left.values())
            out.append(Offerable(slot, owner_name, dp, q, least, full, w, d, screens, own))
    return out


COLUMNS: dict[Kind, int] = {"month": 3, "week": 4, "day": 7}


def starts(kind: Kind, start: date) -> list[date]:
    """The booking table's columns: COLUMNS[kind] periods from the first that can start."""
    out = [snap(kind, start)]
    while len(out) < COLUMNS[kind]:
        out.append(last_day(kind, out[-1], 1) + timedelta(days=1))
    return out


async def first_start(
    conn: AsyncConnection, advertiser_id: UUID, kind: Kind, at: datetime | None = None,
    *, venue_id: UUID | None = None, slot_id: UUID | None = None,
) -> date:  # fmt: skip
    """The table's window when none is asked: the first period from tomorrow, or from today
    where one of the advertiser's own slots sells it."""
    today = today_in(install.TIMEZONE, _now(at))
    if snap(kind, today) == today:
        for o in await find_slots(
            conn, advertiser_id, today, kind, 1, at, venue_id=venue_id, slot_id=slot_id
        ):
            if o.own and not o.daypart.closed:
                return today
    return snap(kind, today + timedelta(days=1))


async def periods(
    conn: AsyncConnection, advertiser_id: UUID, kind: Kind, start: date,
    at: datetime | None = None, *, venue_id: UUID | None = None, slot_id: UUID | None = None,
) -> list[list[Offerable | None]]:  # fmt: skip
    """One row per open kind with anything on sale, one cell per column of `starts`: None where
    that period isn't offered (no price, doesn't run, too soon)."""
    cols = starts(kind, start)
    rows: dict[tuple[UUID, UUID], list[Offerable | None]] = {}
    for i, first in enumerate(cols):
        for o in await find_slots(
            conn, advertiser_id, first, kind, 1, at, venue_id=venue_id, slot_id=slot_id
        ):
            if not o.daypart.closed:
                rows.setdefault((o.slot.id, o.daypart.id), [None] * len(cols))[i] = o
    by_slot: dict[UUID, list[list[Offerable | None]]] = {}
    for (s, _), row in rows.items():  # each slot's kinds together, slots as first found
        by_slot.setdefault(s, []).append(row)
    return [row for group in by_slot.values() for row in group]


def covers(lines: list[Line], slot_id: UUID, daypart_id: UUID, first: date, last: date) -> bool:
    """Any of the lines already holds some of that time in that kind."""
    return any(
        ln.slot_id == slot_id and ln.daypart_id == daypart_id
        and ln.first_day <= last and ln.last_day >= first
        for ln in lines
    )  # fmt: skip


async def _line(conn: AsyncConnection, line_id: UUID) -> Line:
    cur = await conn.execute(f"select {_LINE} {_LINE_FROM} where l.id = %s", (line_id,))
    row = await cur.fetchone()
    assert row
    return Line(*row)


async def _own_creative(conn: AsyncConnection, advertiser_id: UUID, version_id: UUID) -> str:
    cur = await conn.execute(
        "select v.creative from ad_versions v join ads a on a.id = v.ad_id "
        "where v.id = %s and a.org_id = %s and a.hidden_at is null",
        (version_id, advertiser_id),
    )
    if not (row := await cur.fetchone()):
        raise IoError("Choose one of your ads.")
    return row[0]


async def add_line(
    conn: AsyncConnection,
    advertiser_id: UUID,
    slot_id: UUID,
    version_id: UUID | None,
    kind: Kind,
    first: date,
    count: int,
    offer: Offer | None,
    survey: bool,
    at: datetime | None = None,
    *,
    daypart_id: UUID | None = None,
    once: bool = False,
) -> Line:
    """`once` (the booking page): the same dates again are the line already there, and any
    other overlap with a line of the kind is refused, under the draft's lock. `daypart_id`
    None is the slot's only live daypart (`dayparts.only`). `version_id` None: the ad is
    chosen later, in the draft; dates already in it, ad or not, keep their line.
    Without `once`, two lines may share a day (tests of contested days)."""
    # Key share holds off a timetable edit (which locks the slot, then the drafts) until this
    # line is in, and takes the slot before the draft as the edit does, so neither waits on both.
    cur = await conn.execute(
        f"select {SLOT_COLS} from slots s join orgs o on o.id = s.org_id "
        f"where s.id = %s and {SELLABLE} for key share of s",
        (slot_id,),
    )
    row = await cur.fetchone()
    if not row:
        raise IoError("That slot isn't for sale.")
    slot = Slot(*row)
    assert slot.org_id
    if slot.placement == "page" and not await _sited(conn, slot_id):
        raise IoError("That slot isn't for sale.")
    creative = version_id and await _own_creative(conn, advertiser_id, version_id)
    if daypart_id is None:
        dp = await dayparts.only(conn, slot_id)
    elif (dp := await dayparts.get(conn, daypart_id)) is None or dp.slot_id != slot_id:
        cur = await conn.execute(
            "select name from dayparts where id = %s and slot_id = %s", (daypart_id, slot_id)
        )
        if not (archived := await cur.fetchone()):
            raise DaypartError("Choose a kind.")
        raise IoError("{name} isn't on sale.", name=archived[0])
    if dp.closed or dp.positions is None:
        raise IoError("{name} isn't on sale.", name=dp.name)
    hours = await dayparts.days(conn, slot_id, first, last_day(kind, first, count))
    own = slot.org_id == advertiser_id
    q = quote(dp, hours, kind, first, count, own=own)
    left = await _left(conn, dp.id, q.days)  # as search shows it; accept checks again
    if full := [d for d in q.days if left[d] <= 0]:
        raise IoError(FULL, name=dp.name, days=", ".join(map(str, full)))
    # An org booking its own slot answers itself, so it needs no night to decide: today is fine.
    if first < today_in(slot.timezone, _now(at)) + timedelta(days=0 if own else 1):
        raise IoError("The first day must be after today.")
    if creative and (offer or survey):  # given (tests): refused if it can't work
        await check_options(conn, slot.integration_id, creative, offer, survey, strict=True)
    io = None
    for _ in range(2):  # a Send that committed while we waited leaves no draft: make a new one
        await conn.execute(
            "insert into ios (advertiser_id, owner_org_id) values (%s, %s) on conflict do nothing",
            (advertiser_id, slot.org_id),
        )
        # lock the draft so a concurrent send can't leave this line on a pending IO
        cur = await conn.execute(
            "select id from ios where advertiser_id = %s and owner_org_id = %s "
            "and status = 'draft' for no key update",
            (advertiser_id, slot.org_id),
        )
        io = await cur.fetchone()
        if io:
            break
    assert io
    if once:
        cur = await conn.execute(
            "select id, first_day = %s and last_day = %s from io_lines where io_id = %s"
            " and daypart_id = %s and first_day <= %s and last_day >= %s order by 2 desc",
            (first, q.last, io[0], dp.id, q.last, first),
        )
        if held := await cur.fetchone():
            if held[1]:
                return await _line(conn, held[0])
            raise IoError("That time is already in your application.")
    elif version_id is None:
        cur = await conn.execute(
            "select id from io_lines where io_id = %s and daypart_id = %s"
            " and first_day = %s and last_day = %s",
            (io[0], dp.id, first, q.last),
        )
        if same := await cur.fetchone():
            return await _line(conn, same[0])
    if offer is None and not survey and creative:  # the draft's, where they fit
        offer, survey = await _fit(conn, slot.integration_id, creative, *await extras(conn, io[0]))
    cur = await conn.execute(
        "insert into io_lines (io_id, slot_id, daypart_id, version_id, kind, count, first_day,"
        " last_day, amount, offer_title, offer_code, coupon_days, survey) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (io[0], slot_id, dp.id, version_id, kind, count, first, q.last, q.amount,
         offer and offer.title.strip(), offer and _till_safe(offer.code),
         offer.days if offer else 14, survey),
    )  # fmt: skip
    new = await cur.fetchone()
    assert new
    return await _line(conn, new[0])


async def set_ad(
    conn: AsyncConnection, advertiser_id: UUID, line_id: UUID, version_id: UUID
) -> None:
    """Chooses, or changes, the ad of a draft's line."""
    cur = await conn.execute(
        "select l.offer_title, l.offer_code, l.coupon_days, l.survey, s.integration_id, i.id"
        " from ios i join io_lines l on l.io_id = i.id join slots s on s.id = l.slot_id"
        " where l.id = %s and i.advertiser_id = %s and i.status = 'draft' for no key update of i",
        (line_id, advertiser_id),
    )
    if not (row := await cur.fetchone()):
        raise IoError("No such IO.")
    title, code, days, survey, integration_id, io_id = row
    creative = await _own_creative(conn, advertiser_id, version_id)
    offer = Offer(title, code, days) if title else None
    mine = await extras(conn, io_id)
    if mine[0] or mine[1]:  # the draft's, where they fit
        offer, survey = await _fit(conn, integration_id, creative, *mine)
    elif offer or survey:  # the line's own (tests): refused if they don't fit this ad
        await check_options(conn, integration_id, creative, offer, survey, strict=True)
    await _set_line(conn, line_id, offer, survey, version_id)


async def set_ads(
    conn: AsyncConnection, advertiser_id: UUID, io_id: UUID, version_id: UUID
) -> int:
    """The draft's usual ad, on every line still without one; how many took it."""
    cur = await conn.execute(
        "select l.id from io_lines l join ios i on i.id = l.io_id where i.id = %s"
        " and i.advertiser_id = %s and l.version_id is null order by l.first_day, l.id",
        (io_id, advertiser_id),
    )
    ids = [r[0] for r in await cur.fetchall()]
    for line_id in ids:
        await set_ad(conn, advertiser_id, line_id, version_id)
    return len(ids)


async def extras(conn: AsyncConnection, io_id: UUID) -> tuple[Offer | None, bool]:
    """The coupon and survey a draft's advertiser set for all its lines."""
    cur = await conn.execute(
        "select offer_title, offer_code, coupon_days, survey, offer_fields from ios where id = %s",
        (io_id,),
    )
    row = await cur.fetchone()
    if not row:
        return None, False
    return (Offer(row[0], row[1], row[2], row[4]) if row[0] else None), row[3]


async def set_extras(
    conn: AsyncConnection, advertiser_id: UUID, io_id: UUID, offer: Offer | None, survey: bool,
    given: Mapping[str, str] | None = None,
) -> None:  # fmt: skip
    """Sets a draft's coupon, with what was `given` for the owner's fields, and survey, and applies
    them to each line with an ad where they fit (a line without one takes them with its ad).
    Refused when they fit no such line."""
    io = await _lock(conn, "advertiser_id", advertiser_id, io_id)
    if offer is not None:
        check_offer(offer)
        asked = await coupon_fields.of_owner(conn, io.owner_org_id)
        filled = coupon_fields.fit(asked, given or {})
        offer = Offer(offer.title.strip(), _till_safe(offer.code), offer.days, filled)
    cur = await conn.execute(
        "update ios set offer_title = %s, offer_code = %s, coupon_days = %s, survey = %s,"
        " offer_fields = %s where id = %s and advertiser_id = %s and status = 'draft' returning id",
        (offer and offer.title, offer and offer.code, offer.days if offer else 14, survey,
         Jsonb(offer.fields if offer else []), io_id, advertiser_id),
    )  # fmt: skip
    if not await cur.fetchone():
        raise IoError("No such IO.")
    cur = await conn.execute(
        "select l.id, s.integration_id, v.creative from io_lines l"
        " join slots s on s.id = l.slot_id join ad_versions v on v.id = l.version_id"
        " where l.io_id = %s",
        (io_id,),
    )
    rows = await cur.fetchall()
    refused: BookingError | None = None
    took = 0
    for line_id, integration_id, creative in rows:
        try:
            if offer or survey:
                await check_options(conn, integration_id, creative, offer, survey, strict=True)
            await _set_line(conn, line_id, offer, survey)
            took += 1
        except BookingError as e:
            refused = e
            await _set_line(conn, line_id, None, False)
    if refused and not took:
        raise refused


async def _fit(
    conn: AsyncConnection, integration_id: UUID | None, creative: str, offer: Offer | None,
    survey: bool,
) -> tuple[Offer | None, bool]:  # fmt: skip
    """The coupon and survey if they work with this creative on this slot, else none."""
    if offer is None and not survey:
        return None, False
    try:
        await check_options(conn, integration_id, creative, offer, survey, strict=True)
    except BookingError:
        return None, False
    return offer, survey


async def _set_line(
    conn: AsyncConnection, line_id: UUID, offer: Offer | None, survey: bool,
    version_id: UUID | None = None,
) -> None:  # fmt: skip
    await conn.execute(
        "update io_lines set offer_title = %s, offer_code = %s, coupon_days = %s, survey = %s,"
        " version_id = coalesce(%s, version_id) where id = %s",
        (offer and offer.title, offer and offer.code, offer.days if offer else 14, survey,
         version_id, line_id),
    )  # fmt: skip


def default_name(lines: list[Line]) -> str:
    """What an IO is called until its advertiser says: its first line's place and dates."""
    if not lines:
        return ""
    ln = lines[0]
    first, last = (f"{d.month}/{d.day}" for d in (ln.first_day, ln.last_day))
    return f"{ln.slot_name} {first}" + (f"–{last}" if last != first else "")


async def remove_line(conn: AsyncConnection, advertiser_id: UUID, line_id: UUID) -> bool:
    cur = await conn.execute(
        "select i.id from ios i join io_lines l on l.io_id = i.id "
        "where l.id = %s and i.advertiser_id = %s and i.status = 'draft' for no key update of i",
        (line_id, advertiser_id),
    )
    if not await cur.fetchone():
        return False
    cur = await conn.execute(
        "delete from io_lines l using ios i where l.id = %s and i.id = l.io_id "
        "and i.status = 'draft' returning l.id",
        (line_id,),
    )
    gone = await cur.fetchone() is not None
    await conn.execute(  # a draft with no line left is no draft
        "delete from ios i where i.status = 'draft' and i.advertiser_id = %s"
        " and not exists (select from io_lines l where l.io_id = i.id)",
        (advertiser_id,),
    )
    return gone


async def delete_draft(conn: AsyncConnection, advertiser_id: UUID, io_id: UUID) -> bool:
    """The whole draft: nothing was sent or held for it."""
    cur = await conn.execute(
        "select from ios where id = %s and advertiser_id = %s and status = 'draft' for update",
        (io_id, advertiser_id),
    )
    if await cur.fetchone() is None:
        return False
    await conn.execute("delete from io_lines where io_id = %s", (io_id,))
    await conn.execute("delete from ios where id = %s", (io_id,))
    return True


async def get_io(conn: AsyncConnection, org_id: UUID, io_id: UUID) -> Io | None:
    cur = await conn.execute(
        f"select {_IO} from ios where id = %s "
        "and (advertiser_id = %s or (owner_org_id = %s and status <> 'draft'))",
        (io_id, org_id, org_id),
    )
    row = await cur.fetchone()
    return Io(*row) if row else None


async def sent_io(conn: AsyncConnection, io_id: UUID) -> Io | None:
    """Any org's IO once it is sent (never a draft), for the operator."""
    cur = await conn.execute(
        f"select {_IO} from ios where id = %s and status <> 'draft'", (io_id,)
    )
    row = await cur.fetchone()
    return Io(*row) if row else None


async def io_lines(conn: AsyncConnection, io_id: UUID) -> list[Line]:
    cur = await conn.execute(
        f"select {_LINE} {_LINE_FROM} where l.io_id = %s order by l.first_day, l.created_at",
        (io_id,),
    )
    return [Line(*r) for r in await cur.fetchall()]


async def org_ios(conn: AsyncConnection, org_id: UUID) -> list[Io]:
    cur = await conn.execute(
        f"""select {_IO} from ios
            where advertiser_id = %(o)s or (owner_org_id = %(o)s and status <> 'draft')
            order by (owner_org_id = %(o)s and status = 'pending') desc,
                     sent_at desc nulls first, created_at desc""",
        {"o": org_id},
    )
    return [Io(*r) for r in await cur.fetchall()]


async def count_pending(conn: AsyncConnection, owner_org_id: UUID) -> int:
    cur = await conn.execute(
        "select count(*) from ios where owner_org_id = %s and status = 'pending'",
        (owner_org_id,),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def io_vars(conn: AsyncConnection, io: Io) -> list[Var]:
    if io.status != "draft":
        cur = await conn.execute(
            "select name, suggested, accepted from io_vars where io_id = %s order by name",
            (io.id,),
        )
        return [Var(*r) for r in await cur.fetchall()]
    cur = await conn.execute(
        f"select c.creative, c.ad_parameters {_LINE_FROM} "
        "join creatives c on c.sha256 = v.creative "
        "where l.io_id = %s order by l.first_day, l.created_at",
        (io.id,),
    )
    rows = await cur.fetchall()
    names = sorted({n for creative, _ in rows for n in variables.used(creative)})
    first = variables.defaults(rows[0][1]) if rows else {}
    return [Var(n, first.get(n, ""), None) for n in names]


async def _lock(conn: AsyncConnection, who: LiteralString, org_id: UUID, io_id: UUID) -> Io:
    cur = await conn.execute(
        f"select {_IO} from ios where id = %s and {who} = %s for update", (io_id, org_id)
    )
    row = await cur.fetchone()
    if not row:
        raise IoError("No such IO.")
    return Io(*row)


async def _sited(conn: AsyncConnection, slot_id: UUID) -> bool:
    cur = await conn.execute(f"select {SITED} from slots s where s.id = %s", (slot_id,))
    row = await cur.fetchone()
    return bool(row and row[0])


async def _check_sellable(conn: AsyncConnection, lines: list[Line]) -> None:
    # the slots stay as checked until commit: slots.end_slot waits (FOR UPDATE), then sees the IO
    await conn.execute(
        "select from slots where id = any(%s) order by id for key share",
        (sorted({ln.slot_id for ln in lines}),),
    )
    for n, line in enumerate(lines, 1):
        cur = await conn.execute(
            f"select 1 from slots s join orgs o on o.id = s.org_id where s.id = %s and {SELLABLE}",
            (line.slot_id,),
        )
        if not await cur.fetchone():
            raise IoError("{slot} isn't for sale any more (line {n}).", slot=line.slot_name, n=n)


async def reprice(conn: AsyncConnection, advertiser_id: UUID, io_id: UUID) -> bool:
    """A draft's lines at today's prices, before send holds the card: True if one changed, so the
    advertiser sees the new total first. An archived kind is left for send to refuse."""
    io = await _lock(conn, "advertiser_id", advertiser_id, io_id)
    if io.status != "draft":
        return False
    own, changed = io.advertiser_id == io.owner_org_id, False
    for ln in await io_lines(conn, io_id):
        if (dp := await dayparts.get(conn, ln.daypart_id)) is None:
            continue
        hours = await dayparts.days(conn, ln.slot_id, ln.first_day, ln.last_day)
        q = quote(dp, hours, cast(Kind, ln.kind), ln.first_day, ln.count, own=own)
        if q.amount != ln.amount:
            await conn.execute("update io_lines set amount = %s where id = %s", (q.amount, ln.id))
            changed = True
    return changed


async def send(
    conn: AsyncConnection,
    advertiser_id: UUID,
    io_id: UUID,
    name: str,
    reference: str,
    note: str,
    values: dict[str, str],
    at: datetime | None = None,
    *,
    stripe: Stripe | None,
) -> Io:
    io = await _lock(conn, "advertiser_id", advertiser_id, io_id)
    if io.status != "draft":
        return io
    now = _now(at)
    name = name.strip()
    if not name:
        raise IoError("Give the IO a name.")
    lines = await io_lines(conn, io_id)  # never none: a draft goes with its last line
    if any(ln.version_id is None for ln in lines):
        raise IoError("Choose an ad before sending.")
    await _check_sellable(conn, lines)
    bought: dict[UUID, int] = {}  # line -> screens paired now, on a screen slot
    for n, line in enumerate(lines, 1):
        cur = await conn.execute("select placement from slots where id = %s", (line.slot_id,))
        row = await cur.fetchone()
        assert row
        if row[0] == "screen":
            bought[line.id] = await paired_count(conn, line.slot_id)
            if not bought[line.id]:
                raise IoError("{slot} has no screens paired (line {n}).", slot=line.slot_name, n=n)
        elif not await _sited(conn, line.slot_id):
            raise IoError("{slot} has no verified website (line {n}).", slot=line.slot_name, n=n)
    # a closed or held kind takes no new sales; accept still takes an IO sent before it closed
    cur = await conn.execute(
        "select name from dayparts where id = any(%s)"
        " and (closed or positions is null or archived_at is not null)"
        " order by name limit 1",
        ([ln.daypart_id for ln in lines],),
    )
    if off := await cur.fetchone():
        raise IoError("{name} isn't on sale.", name=off[0])
    own = io.advertiser_id == io.owner_org_id
    for n, line in enumerate(lines, 1):
        if line.first_day < today_in(line.timezone, now) + timedelta(days=0 if own else 1):
            raise IoError("The first day must be after today (line {n}).", n=n)
    names = [v.name for v in await io_vars(conn, io)]
    if sorted(values) != names:
        raise IoError("Give a value for exactly: {names}.", names=", ".join(names) or "(nothing)")
    values = {k: v.strip() for k, v in values.items()}
    if any(len(v) > MAX_VALUE for v in values.values()):
        raise IoError("A value is at most {max} characters.", max=MAX_VALUE)
    if any(ln.offer_title for ln in lines):  # as the owner asks today; agreed from here on
        given = {f["key"]: str(f["value"]) for f in io.offer_fields}
        try:
            filled = coupon_fields.fit(await coupon_fields.of_owner(conn, io.owner_org_id), given)
        except BookingError as e:
            raise IoError(e.template, **e.params) from None
        await conn.execute(
            "update ios set offer_fields = %s where id = %s", (Jsonb(filled), io_id)
        )
    cfg = await market.settings(conn)
    fee_pct, deadline_h = cfg.fee_pct, cfg.deadline_h
    total = sum(ln.amount for ln in lines)
    starts = min(
        datetime.combine(ln.first_day, time(), tzinfo=ZoneInfo(ln.timezone)) for ln in lines
    )
    expires = now + timedelta(hours=deadline_h)
    expires = expires if own else min(expires, starts)
    intent = account = None
    if total:  # an own IO costs nothing; held before any write, so a refusal leaves the draft
        if stripe is None:
            raise IoError(NO_PAYMENTS)
        card = await payments.card_for(conn, advertiser_id)
        if card is None:
            raise IoError(NO_CARD)
        acct = await payments.owner_account(conn, io.owner_org_id)
        if acct is None or not acct[1]:
            raise IoError(NOT_READY, owner=await accounts.org_name(conn, io.owner_org_id))
        account = acct[0]
        try:
            intent = await asyncio.to_thread(stripe.hold, io_id, *card, account, total)
        except payments.Declined:
            raise IoError(DECLINED) from None
    cur = await conn.execute(
        "insert into io_numbers (year, last) values (%s, 1) "
        "on conflict (year) do update set last = io_numbers.last + 1 returning last",
        (now.astimezone(UTC).year,),
    )
    row = await cur.fetchone()
    assert row
    number = f"{now.astimezone(UTC).year}-{row[0]:04d}"
    for n, v in values.items():
        await conn.execute(
            "insert into io_vars (io_id, name, suggested) values (%s, %s, %s)", (io_id, n, v)
        )
    for line_id, count in bought.items():
        await conn.execute("update io_lines set screens = %s where id = %s", (count, line_id))
    for line in lines:  # before the IO is pending, so it doesn't hold its own dates
        n = (line.last_day - line.first_day).days + 1  # every held date, running or not
        await dayparts.freeze(
            conn, line.slot_id, [line.first_day + timedelta(days=i) for i in range(n)]
        )
    cur = await conn.execute(
        f"update ios set status = 'pending', number = %s, name = %s, reference = %s, note = %s,"
        " sent_at = %s, starts_at = %s, expires_at = %s, fee_pct = %s, held = %s,"
        " payment_intent = %s, stripe_account = %s "
        f"where id = %s and advertiser_id = %s and status = 'draft' returning {_IO}",
        (number, name, reference.strip(), note.strip(), now, starts,
         expires, fee_pct, total, intent, account, io_id, advertiser_id),
    )  # fmt: skip
    row = await cur.fetchone()
    assert row
    return Io(*row)


def _open(io: Io, at: datetime) -> None:
    if io.status != "pending" or not io.expires_at or at >= io.expires_at:
        raise IoError("This IO is no longer waiting for an answer.")


async def accept(
    conn: AsyncConnection,
    owner_org_id: UUID,
    io_id: UUID,
    values: dict[str, str],
    at: datetime | None = None,
    *,
    stripe: Stripe | None,
) -> Io:
    now = _now(at)
    io = await _lock(conn, "owner_org_id", owner_org_id, io_id)
    _open(io, now)
    if io.payment_intent and stripe is None:
        raise PaymentsOff(io.id)
    lines = await io_lines(conn, io_id)
    accepted: dict[str, str] = {}
    for v in await io_vars(conn, io):
        val = values.get(v.name, v.suggested).strip()
        if not val:
            raise IoError("Fill in {name} to accept.", name=v.name)
        if len(val) > MAX_VALUE:
            raise IoError("{name} is at most {max} characters.", name=v.name, max=MAX_VALUE)
        accepted[v.name] = val
    await conn.execute(
        "select 1 from slots where id = any(%s) order by id for update",
        ([ln.slot_id for ln in lines],),
    )
    await _check_sellable(conn, lines)
    for n, line in enumerate(lines, 1):
        if line.screens and (have := await paired_count(conn, line.slot_id)) < line.screens:
            raise IoError(
                "{slot} has {have} of {need} screens paired (line {n}). Pair them, then accept.",
                slot=line.slot_name, have=have, need=line.screens, n=n,
            )  # fmt: skip
        if line.screens is None and not await _sited(conn, line.slot_id):
            raise IoError("{slot} has no verified website (line {n}).", slot=line.slot_name, n=n)
    taken: dict[tuple[UUID, date], int] = {}  # this IO's earlier lines, per daypart and day
    days: dict[UUID, list[date]] = {}  # each line's running days
    for n, line in enumerate(lines, 1):
        d = await dayparts.days(conn, line.slot_id, line.first_day, line.last_day)
        days[line.id] = running_days(d, line.daypart_id)
        if not days[line.id]:  # a sent line locks its kind, so only a guard: no days, no split
            raise IoError("{name} doesn't run on those days.", name=line.daypart_name)
        for day, left in (await _left(conn, line.daypart_id, days[line.id])).items():
            key = (line.daypart_id, day)
            if left - taken.get(key, 0) <= 0:
                raise IoError(
                    "No room in {slot} · {name} on {day} (line {n}).",
                    slot=line.slot_name, name=line.daypart_name, day=day, n=n,
                )  # fmt: skip
            taken[key] = taken.get(key, 0) + 1
    for line in lines:
        assert line.creative  # only a draft's line has no ad
        cur = await conn.execute(
            "select creative from creatives where sha256 = %s", (line.creative,)
        )
        row = await cur.fetchone()
        assert row
        offer = None
        if line.offer_title:
            offer = Offer(
                line.offer_title, line.offer_code, line.coupon_days, io.offer_fields
            )
        booking = await bookings.book(
            conn, line.slot_id, line.creative, line.first_day, line.last_day, offer, line.survey,
            {n: accepted[n] for n in variables.used(row[0])}, daypart_id=line.daypart_id,
        )  # fmt: skip
        await conn.execute("update io_lines set booking_id = %s where id = %s", (booking, line.id))
        if io.held > 0:
            await settlement.make_days(conn, line.id, days[line.id], line.amount, io.fee_pct)
    for n, val in accepted.items():
        await conn.execute(
            "update io_vars set accepted = %s where io_id = %s and name = %s", (val, io_id, n)
        )
    if io.payment_intent:  # last: the money moves only once everything else holds
        assert stripe and io.stripe_account
        cur = await conn.execute(
            "select coalesce(sum(d.fee), 0) from io_days d join io_lines l on l.id = d.line_id"
            " where l.io_id = %s",
            (io_id,),
        )
        row = await cur.fetchone()
        assert row
        app_fee = await asyncio.to_thread(
            stripe.capture, io_id, io.stripe_account, io.payment_intent, int(row[0])
        )
        await conn.execute("update ios set application_fee = %s where id = %s", (app_fee, io_id))
    cur = await conn.execute(
        f"update ios set status = 'accepted', decided_at = %s where id = %s returning {_IO}",
        (now, io_id),
    )
    row = await cur.fetchone()
    assert row
    return Io(*row)


async def _close(
    conn: AsyncConnection, io: Io, status: str, at: datetime, stripe: Stripe | None
) -> Io:
    """Closes an open IO and gives the money back, once: the hold on the card of a pending IO,
    or the waiting days of an accepted one."""
    held = io.status == "pending" and io.payment_intent is not None
    if held and stripe is None:
        raise PaymentsOff(io.id)
    cur = await conn.execute(
        "update ios set status = %s, decided_at = %s where id = %s "
        f"and status in ('pending', 'accepted') returning {_IO}",
        (status, at, io.id),
    )
    row = await cur.fetchone()
    if not row:
        raise IoError("This IO is no longer open.")
    if held:
        assert stripe and io.stripe_account and io.payment_intent
        await asyncio.to_thread(stripe.cancel, io.id, io.stripe_account, io.payment_intent)
    elif io.status == "accepted":
        cur = await conn.execute(
            "select d.line_id, d.day, d.amount, d.fee, d.status, d.release_pct from io_days d "
            "join io_lines l on l.id = d.line_id where l.io_id = %s and d.status = 'waiting' "
            "order by d.line_id, d.day for update of d",
            (io.id,),
        )
        for r in await cur.fetchall():
            await settlement.close_day(
                conn, settlement.Day(*r), status="released", release_pct=100, at=at,
                stripe=stripe,
            )  # fmt: skip
    return Io(*row)


async def decline(
    conn: AsyncConnection,
    owner_org_id: UUID,
    io_id: UUID,
    reason: str,
    at: datetime | None = None,
    *,
    stripe: Stripe | None,
) -> Io:
    now = _now(at)
    io = await _lock(conn, "owner_org_id", owner_org_id, io_id)
    _open(io, now)
    if not reason.strip():
        raise IoError("Give the advertiser a reason.")
    await conn.execute("update ios set decline_reason = %s where id = %s", (reason.strip(), io_id))
    return await _close(conn, io, "declined", now, stripe)


def can_withdraw(io: Io, vars: list[Var], at: datetime, running: bool) -> bool:
    """Accepted: until it starts if the owner changed a value; on the org's own slot, where nobody
    else agreed to it and nothing was paid, while a line is `running` (on air or still to air)."""
    if io.status != "accepted":
        return io.status == "pending"
    if io.advertiser_id == io.owner_org_id:
        return running
    return any(v.changed for v in vars) and io.starts_at is not None and at < io.starts_at


async def _running(
    conn: AsyncConnection, io_id: UUID, now: datetime
) -> list[tuple[UUID, UUID, date, date]]:
    """The lines on air or still to air: (line, booking, first day, today in its zone)."""
    cur = await conn.execute(
        "select l.id, b.id, b.first_day, (%(now)s at time zone s.timezone)::date from io_lines l"
        " join bookings b on b.id = l.booking_id join slots s on s.id = l.slot_id"
        " where l.io_id = %(io)s and b.status = 'active'"
        " and b.last_day >= (%(now)s at time zone s.timezone)::date",
        {"now": now, "io": io_id},
    )
    return await cur.fetchall()


async def withdraw(
    conn: AsyncConnection,
    advertiser_id: UUID,
    io_id: UUID,
    at: datetime | None = None,
    *,
    stripe: Stripe | None,
) -> Io:
    now = _now(at)
    io = await _lock(conn, "advertiser_id", advertiser_id, io_id)
    running = await _running(conn, io_id, now)
    if not can_withdraw(io, await io_vars(conn, io), now, bool(running)):
        raise IoError("This IO can't be withdrawn now.")
    if io.status == "accepted" and io.starts_at and io.starts_at <= now:
        # its own slot's, on air: ended from today; the days before stay in its results
        for line_id, booking, first_day, today in running:
            await settlement.end_line(conn, line_id, booking, first_day, today)
        return io
    if io.status == "accepted":
        for line in await io_lines(conn, io_id):
            if line.booking_id:
                with suppress(bookings.BookingError):  # already cancelled: nothing to do
                    await bookings.cancel(conn, line.booking_id, from_io=True)
    return await _close(conn, io, "withdrawn", now, stripe)


async def expire_overdue(
    conn: AsyncConnection, at: datetime | None = None, *, stripe: Stripe | None
) -> int:
    """Each in its own savepoint: a hold Stripe won't release keeps only that IO pending."""
    now = _now(at)
    cur = await conn.execute(
        f"select {_IO} from ios where status = 'pending' and expires_at <= %s "
        "order by id for update",
        (now,),
    )
    n = 0
    for r in await cur.fetchall():
        try:
            async with conn.transaction():
                await _close(conn, Io(*r), "expired", now, stripe)
            n += 1
        except (payments.StripeError, PaymentsOff) as e:
            log.warning("IO %s's hold wasn't released: %s %s", r[0], type(e).__name__,
                        getattr(e, "request_id", None))  # fmt: skip
    return n


OWNER_STOPPED = "Not taking bookings now"  # the decline_reason of a stopped owner; through t()


async def close_stopped(
    conn: AsyncConnection, at: datetime | None = None, *, stripe: Stripe | None
) -> int:
    """Closes the IOs waiting for an answer whose owner or advertiser is suspended or leaving:
    declined for the owner, withdrawn for the advertiser, the hold released. Each in its own
    savepoint, as `expire_overdue`: one Stripe won't release stays pending, for the next run."""
    now = _now(at)
    stopped = "(select id from orgs where status in ('suspended', 'closing'))"
    cur = await conn.execute(
        f"select {_IO}, owner_org_id in {stopped} from ios where status = 'pending'"
        f" and (owner_org_id in {stopped} or advertiser_id in {stopped}) order by id for update",
    )
    n = 0
    for *r, owner_stopped in await cur.fetchall():
        try:
            async with conn.transaction():
                io = Io(*r)
                if owner_stopped:
                    await conn.execute(
                        "update ios set decline_reason = %s where id = %s", (OWNER_STOPPED, io.id)
                    )
                await _close(conn, io, "declined" if owner_stopped else "withdrawn", now, stripe)
            n += 1
        except (payments.StripeError, PaymentsOff) as e:
            log.warning("IO %s's hold wasn't released: %s %s", r[0], type(e).__name__,
                        getattr(e, "request_id", None))  # fmt: skip
    return n


async def share(conn: AsyncConnection, io: Io) -> int:
    """What the owner gets from the IO, at its fee (the current one while a draft)."""
    fee_pct = io.fee_pct if io.status != "draft" else (await market.settings(conn)).fee_pct
    return sum((await sales.line_shares(conn, io.id, fee_pct)).values())
