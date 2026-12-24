"""Bookings: the operator puts a creative in a slot for a range of days. Takes `conn`, never
commits."""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from promoreel import dayparts
from promoreel.answers import survey_questions
from promoreel.i18n import TemplateError
from promoreel.media import Media, as_obj
from promoreel.push import CHANNEL


class BookingError(TemplateError):
    pass


@dataclass(frozen=True)
class Offer:
    """The advertiser's offer for a member who scans; the owner issues it. Never on a screen."""

    title: str
    code: str | None = None
    days: int = 14  # each member's coupon is valid this long from its claim
    # the owner's own fields, filled in: [{"key", "name", "value"}] (coupon_fields.fit)
    fields: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def json(self) -> dict[str, Any]:
        """As the owner's server gets it."""
        values = {f["key"]: f["value"] for f in self.fields}
        return {"title": self.title, "code": self.code, "fields": values}


def _till_safe(code: str | None) -> str | None:
    """The booking's code as a till takes it: capitals, digits and hyphens; blank is none."""
    code = (code or "").strip().upper()
    if code and not re.fullmatch(r"[A-Z0-9-]{1,16}", code):
        raise BookingError(
            "A coupon code is 1 to 16 capital letters, digits and hyphens, not {code}.",
            code=repr(code),
        )
    return code or None


def _check_survey(
    offer: Offer | None,
    owner: UUID | None,
    creative: Any,
    ad_parameters: str,
    click_through: str | None,
) -> None:
    """A survey booking needs a question Promoreel can ask and a QR code to scan. Without an owner
    it's anonymous (Promoreel's survey page), so no offer; in an owner's slot it's for members,
    and the coupon is the reward for answering, so it needs an offer."""
    if owner is None and offer is not None:
        raise BookingError("A booking is a survey or an offer, not both.")
    if owner is not None and offer is None:
        raise BookingError(
            "A survey in an owner's slot needs an offer: the coupon is the reward for answering."
        )
    if not survey_questions(creative, ad_parameters):
        raise BookingError("A survey needs a question card in the creative.")
    raw = as_obj(creative).get("layers")
    layers = [as_obj(x) for x in cast(list[Any], raw)] if isinstance(raw, list) else []
    if not any(
        as_obj(x.get("content")).get("kind") == "qr"
        and (as_obj(x.get("click")).get("url") or click_through)
        for x in layers
    ):
        raise BookingError("A survey needs a QR code in the creative that links somewhere.")


def check_offer(offer: Offer) -> None:
    """Refuses an offer that can't work anywhere: a code a till can't take, no title, a validity
    outside 1 to 365 days."""
    _till_safe(offer.code)
    if not offer.title.strip():
        raise BookingError("An offer needs a title.")
    if not 1 <= offer.days <= 365:
        raise BookingError("A coupon is valid for 1 to 365 days, not {days}.", days=offer.days)


async def check_options(
    conn: AsyncConnection,
    integration_id: UUID | None,
    creative_sha: str,
    offer: Offer | None,
    survey: bool,
    strict: bool = False,
) -> None:
    """Refuses a booking's offer and survey options that can't work. `strict` also refuses a
    coupon with no owner to issue it (the CLI may still book one in a slot without)."""
    cur = await conn.execute(
        "select creative, ad_parameters, click_through from creatives where sha256 = %s",
        (creative_sha,),
    )
    if not (c := await cur.fetchone()):
        raise BookingError("No such creative: {sha}.", sha=creative_sha)
    if survey:
        _check_survey(offer, integration_id, c[0], c[1], c[2])
    if offer is not None:
        check_offer(offer)
    if strict and offer is not None and integration_id is None and not survey:
        raise BookingError("A coupon needs the owner's member integration.")


async def book(
    conn: AsyncConnection,
    slot_id: UUID,
    creative_sha: str,
    first: date,
    last: date,
    offer: Offer | None = None,
    survey: bool = False,
    vars: dict[str, str] | None = None,
    *,
    daypart_id: UUID | None = None,
) -> UUID:
    """`daypart_id` None is the slot's only live daypart (`dayparts.only`)."""
    if last < first:
        raise BookingError(f"The last day {last} is before the first {first}.")
    cur = await conn.execute(
        "select integration_id from slots where id = %s for key share", (slot_id,)
    )
    if not (slot := await cur.fetchone()):
        raise BookingError(f"No such slot: {slot_id}.")
    await check_options(conn, slot[0], creative_sha, offer, survey)
    if daypart_id is None:
        daypart_id = (await dayparts.only(conn, slot_id)).id
    # before the booking exists, so it doesn't hold its own dates; an IO's frozen days are kept
    await dayparts.freeze(
        conn, slot_id, [first + timedelta(days=i) for i in range((last - first).days + 1)]
    )
    cur = await conn.execute(
        "insert into bookings "
        "(slot_id, daypart_id, creative, first_day, last_day, offer_title, offer_code,"
        " coupon_days, survey, vars, offer_fields) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (
            slot_id,
            daypart_id,
            creative_sha,
            first,
            last,
            offer and offer.title.strip(),
            offer and _till_safe(offer.code),
            offer.days if offer else 14,
            survey,
            Jsonb(vars or {}),
            Jsonb(offer.fields if offer else []),
        ),
    )
    row = await cur.fetchone()
    assert row
    await notify_slot(conn, slot_id)
    return row[0]


async def cancel(conn: AsyncConnection, booking_id: UUID, *, from_io: bool = False) -> None:
    if not from_io:
        cur = await conn.execute("select 1 from io_lines where booking_id = %s", (booking_id,))
        if await cur.fetchone():
            raise BookingError(
                "This booking came from an IO: cancel it on the operator's IOs page."
            )
    cur = await conn.execute(
        "update bookings set status = 'cancelled' where id = %s and status = 'active' "
        "returning slot_id",
        (booking_id,),
    )
    row = await cur.fetchone()
    if not row:
        raise BookingError(f"No active booking {booking_id}.")
    await notify_slot(conn, row[0])


async def end_before(conn: AsyncConnection, booking_id: UUID, day: date) -> None:
    """Stops an active booking the day before `day`, which must be after its first day."""
    cur = await conn.execute("select first_day from bookings where id = %s", (booking_id,))
    row = await cur.fetchone()
    if row and day <= row[0]:
        raise BookingError("A booking can only end after its first day: cancel it instead.")
    cur = await conn.execute(
        "update bookings set last_day = %s where id = %s and status = 'active' returning slot_id",
        (day - timedelta(days=1), booking_id),
    )
    row = await cur.fetchone()
    if not row:
        raise BookingError(f"No active booking {booking_id}.")
    await notify_slot(conn, row[0])


async def notify_slot(conn: AsyncConnection, slot_id: UUID) -> None:
    """Tells the app's `listen` (push.py) that the slot changed; Postgres sends it on commit."""
    await conn.execute("select pg_notify(%s, %s)", (CHANNEL, str(slot_id)))


def today_in(timezone: str, now: datetime) -> date:
    return now.astimezone(ZoneInfo(timezone)).date()


def next_midnight(timezone: str, now: datetime) -> datetime:
    """When `today_in(timezone, …)` next changes: the screen refetches its ads then."""
    tz = ZoneInfo(timezone)
    return datetime.combine(today_in(timezone, now) + timedelta(days=1), time(), tzinfo=tz)


def merge_vars(params: str, vars: dict[str, str]) -> str:
    """The AdParameters JSON with `vars` merged over its own `vars` (a non-dict `vars`, or JSON
    that isn't an object, counts as `{}`). Unchanged when `vars` is empty."""
    if not vars:
        return params
    p = as_obj(_loads(params))
    p["vars"] = {**as_obj(p.get("vars")), **vars}
    return json.dumps(p, ensure_ascii=False)


def _loads(params: str) -> Any:
    try:
        return json.loads(params)
    except ValueError:
        return {}


def _params(
    params: str, booking: UUID, base: str, vars: dict[str, str], ad: str | None = None
) -> str:
    """The tag's AdParameters with the booking's `vars` over its own and, with an origin,
    Promoreel's answer link for `booking` as `answers`, replacing the tag's: a booking's answers
    belong to the booking, and name the scheduled `ad` that asked."""
    params = merge_vars(params, vars)
    if not base:
        return params
    p = as_obj(_loads(params))
    p["answers"] = f"{base}/a/{booking}?card={{card}}&choice={{choice}}" + (
        f"&ad={ad}" if ad else ""
    )
    return json.dumps(p, ensure_ascii=False)


# The set of ads scheduled for the day (schedule.py) in place of the booking's own, in turn
# order (the usual one first, then by name): a date's, else its weekday's, from an advertiser the
# owner pre-approved or in its own slot; none, the booking's own. One row per turn, `t.n` from 1.
_SCHEDULED = """left join lateral (
    select array_agg(v.creative order by v.creative <> b.creative, a.name, v.id) turns
    from booking_ads x join ad_versions v on v.id = x.version_id join ads a on a.id = v.ad_id
    join io_lines l on l.booking_id = b.id join ios i on i.id = l.io_id
    where x.booking_id = b.id
      and (x.day = %(day)s or x.weekday = extract(isodow from %(day)s::date)::int - 1
           and not exists (select 1 from booking_ads y
                           where y.booking_id = b.id and y.day = %(day)s))
      and (i.advertiser_id = i.owner_org_id or exists (select 1 from preapprovals p
           where p.owner_org_id = i.owner_org_id and p.advertiser_id = i.advertiser_id))
) s on true
cross join lateral unnest(coalesce(s.turns, array[b.creative])) with ordinality t(creative, n)"""


async def ads_today(
    conn: AsyncConnection,
    slot_id: UUID,
    today: date,
    media: Media | None = None,
    *,
    daypart_id: UUID | None = None,
) -> list[dict[str, Any]]:
    """The slot's active bookings covering `today` (with `daypart_id`, only that daypart's),
    oldest first, as the /slot JSON lists them; with `media`, their files at its origin (as
    served), and when it has an origin, the booking's answer link (in `adParameters`), views
    link and play tracking link (`track`, to which the player adds `/{play}/{event}`). `ad` is
    the creative's hash when a scheduled ad plays instead of the booking's usual one. A day's set
    of two or more is each one's entry, in turn order, under `turns`; the first is the entry."""
    base = media.base_url.rstrip("/") if media else ""
    cur = await conn.execute(
        "select b.id, c.video_url, c.click_through, c.ad_parameters, c.creative, b.vars, "
        "nullif(t.creative, b.creative) "
        f"from bookings b {_SCHEDULED} "
        "join creatives c on c.sha256 = t.creative "
        "where b.slot_id = %(slot)s and b.status = 'active' "
        "and %(day)s between b.first_day and b.last_day "
        "and (%(kind)s::uuid is null or b.daypart_id = %(kind)s) "
        "order by b.created_at, b.id, t.n",
        {"slot": slot_id, "day": today, "kind": daypart_id},
    )
    entries = [
        {
            "booking": str(id),
            "video": media.url(video) if media else video,
            "clickThrough": click,
            "adParameters": _params(params, id, base, vars, ad),
            "creative": media.absolute(creative) if media else creative,
            **({"ad": ad} if ad else {}),
            **(
                {"views": f"{base}/v/{id}{f'?ad={ad}' if ad else ''}", "track": f"{base}/p/{id}"}
                if base
                else {}
            ),
        }
        for id, video, click, params, creative, vars, ad in await cur.fetchall()
    ]
    out: list[dict[str, Any]] = []
    for e in entries:
        if out and out[-1]["booking"] == e["booking"]:
            out[-1].setdefault("turns", [dict(out[-1])]).append(e)
        else:
            out.append(e)
    return out
