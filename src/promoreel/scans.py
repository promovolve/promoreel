"""QR short links, one per (booking, screen, destination, ad), and the scans they count. A scan
stores the link and the time, nothing about the phone or the member; an owner's claim adds its
opaque token for a member. Functions take `conn`, never commit."""

import copy
import hashlib
import json
import secrets
from dataclasses import dataclass
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple, cast
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from promoreel import coupons
from promoreel.answers import SurveyQuestion, booking_filter, survey_questions
from promoreel.bookings import Offer
from promoreel.coupons import Coupon
from promoreel.push import SCAN_CHANNEL

CLAIM_TTL = timedelta(minutes=15)  # long enough to log in; an old scan id is useless after it


class ClaimError(ValueError):
    pass


class ScanNotFoundError(ClaimError):
    pass


class ScanNotClaimedError(ClaimError):
    """An answer for a scan this member didn't claim (409)."""


class NoQuestionsError(ScanNotClaimedError):
    pass


class AnswersError(ValueError):
    """An answer body that doesn't answer the claim's questions (400); its message says why."""


class ScanClaimedError(ClaimError):
    pass


class ScanExpiredError(ClaimError):
    pass


@dataclass(frozen=True)
class Claim:
    booking: UUID
    offer: Offer | None
    destination: str
    coupon: Coupon | None = None
    # a survey booking's questions: asked until the member answers, then []; None without one
    questions: list[SurveyQuestion] | None = None


async def _short_link(
    conn: AsyncConnection, booking: str, screen: UUID, destination: str, ad: str | None
) -> str:
    await conn.execute(
        "insert into short_links (code, booking_id, screen_id, destination, creative) "
        "values (%s, %s, %s, %s, %s) on conflict do nothing",
        (secrets.token_urlsafe(6), booking, screen, destination, ad),
    )
    cur = await conn.execute(
        "select code from short_links where booking_id = %s and screen_id = %s "
        "and destination = %s and creative is not distinct from %s",
        (booking, screen, destination, ad),
    )
    row = await cur.fetchone()
    assert row
    return row[0]


async def with_short_links(
    conn: AsyncConnection, ad: dict[str, Any], origin: str, screen: UUID
) -> dict[str, Any]:
    """A copy of `ad`, as `screen` shows it, whose QR layers encode short links. A QR's
    destination is its own click URL, else the ad's click-through (Cuelay's clickUrl); one with
    neither is left as it is."""
    ad = copy.deepcopy(ad)
    layers: list[Any] = ad["creative"].get("layers") or []
    for raw in layers:
        layer = cast(dict[str, Any], raw)
        if cast(dict[str, Any], layer.get("content") or {}).get("kind") != "qr":
            continue
        click = cast(dict[str, Any], layer.get("click") or {})
        destination = click.get("url") or ad.get("clickThrough")
        if not destination:
            continue
        code = await _short_link(conn, ad["booking"], screen, destination, ad.get("ad"))
        layer["click"] = {**click, "url": f"{origin.rstrip('/')}/q/{code}"}
    return ad


async def scan(conn: AsyncConnection, code: str, at: datetime | None = None) -> str | None:
    """Counts a scan of `code`; returns where to send the phone, or None for no such link: a
    survey booking's survey page on this host when the slot has no owner (survey.py), the
    owner's scan page with the scan's id when the screen's slot has an owner, else the
    advertiser's page."""
    public_id = secrets.token_urlsafe(16)
    cur = await conn.execute(
        "with link as (select l.code, l.destination, r.scan_page, b.survey from short_links l "
        "join bookings b on b.id = l.booking_id "
        "left join screens s on s.id = l.screen_id left join slots t on t.id = s.slot_id "
        "left join integrations r on r.id = t.integration_id where l.code = %s), "
        "counted as (insert into scans (short_code, public_id, at) "
        "select code, %s, coalesce(%s::timestamptz, clock_timestamp()) from link) "
        "select destination, scan_page, survey from link",
        (code, public_id, at),
    )
    row = await cur.fetchone()
    if not row:
        return None
    destination, scan_page, survey = row
    if scan_page is None and survey:  # an owner's survey is for members: its scan page asks
        return f"/s/{public_id}"
    if scan_page is None:
        return destination
    return f"{scan_page}{'&' if '?' in scan_page else '?'}scan={public_id}"


_SCAN_OF_OWNER = (
    "from scans s join short_links l on l.code = s.short_code "
    "join screens sc on sc.id = l.screen_id join slots t on t.id = sc.slot_id "
    "join bookings b on b.id = l.booking_id "
    "join creatives c on c.sha256 = coalesce(l.creative, b.creative) "  # the ad that was scanned
    "where s.public_id = %s and t.integration_id = %s"
)


async def claim(
    conn: AsyncConnection,
    integration_id: UUID,
    scan_id: str,
    member: str,
    at: datetime | None = None,
) -> Claim:
    """A logged-in member's scan, claimed by its owner: the booking's offer to issue. `member`
    is the owner's opaque token, the same for one member on every scan; Promoreel stores only
    its hash with the booking, so two bookings' claims don't link. The member's first claim in a
    booking issues the coupon; a later scan of theirs gets that coupon again. Either tells the
    screen (on commit). The same token again on one scan just answers again, so an owner that
    lost the answer can retry. `at` is the time to claim at, instead of now."""
    if "\x00" in scan_id:  # Postgres text can't hold it, and no scan id has one
        raise ScanNotFoundError("No such scan.")
    s = await _scan_for_update(conn, integration_id, scan_id, at)
    key = hashlib.sha256(f"{s.booking}:{member}".encode()).hexdigest()
    questions: list[SurveyQuestion] | None = (
        survey_questions(s.creative, s.ad_parameters) if s.survey else None
    )
    if s.token == key:  # a retry
        if questions is not None:
            if await _answered(conn, s.booking, key):
                return s.claim(await _coupon_of(conn, s.booking, key), [])
            if not s.fresh:  # its answer would be refused (answer_scan): don't ask
                raise ScanExpiredError("This scan is more than 15 minutes old.")
            return s.claim(None, questions)
        coupon = (
            Coupon(s.coupon_code, s.until)
            if s.coupon_code and s.until
            else await _coupon_of(conn, s.booking, key)
        )
        return s.claim(coupon)
    if not s.fresh:
        raise ScanExpiredError("This scan is more than 15 minutes old.")
    if s.token is not None:
        raise ScanClaimedError("This scan was already claimed.")
    # One member's claims in a booking take turns, so two at once can't both issue.
    await conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (key,))
    if questions is not None:  # the coupon is the reward for answering (answer_scan)
        await _record(conn, s.row_id, key, at)
        if not await _answered(conn, s.booking, key):
            return s.claim(None, questions)  # the screen hears of it when the coupon is issued
        coupon, questions = await _coupon_of(conn, s.booking, key), []
    elif not await _claimed_before(conn, s.booking, key):
        coupon = await _issue(conn, s.row_id, key, s.offer, at)
    else:  # a repeat: counted as a scan of the same member, with the coupon they have
        await _record(conn, s.row_id, key, at)
        coupon = await _coupon_of(conn, s.booking, key)
    await _notify(conn, s)
    return s.claim(coupon, questions)


async def answer_scan(
    conn: AsyncConnection,
    integration_id: UUID,
    scan_id: str,
    member: str,
    answers: object,
    at: datetime | None = None,
) -> Claim:
    """A member's answers to a survey booking's questions, sent by the owner that claimed the
    scan for them: stored with the scan (so with the member's per-booking hash), and the member's
    coupon issued, in one go. A member who has answered in this booking gets their coupon again,
    whatever the scan's age and the body, so an owner that lost the reply can retry."""
    if "\x00" in scan_id:
        raise ScanNotFoundError("No such scan.")
    s = await _scan_for_update(conn, integration_id, scan_id, at)
    key = hashlib.sha256(f"{s.booking}:{member}".encode()).hexdigest()
    if s.token != key:
        raise ScanNotClaimedError("This scan was not claimed by this member.")
    if not s.survey:
        raise NoQuestionsError("This scan's booking asks no question.")
    await conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (key,))
    if await _answered(conn, s.booking, key):
        return s.claim(await _coupon_of(conn, s.booking, key), [])
    if not s.fresh:
        raise ScanExpiredError("This scan is more than 15 minutes old.")
    for card, choice in _chosen(survey_questions(s.creative, s.ad_parameters), answers):
        await conn.execute(
            "insert into answers (booking_id, card, choice, scan_id, at) "
            "values (%s, %s, %s, %s, coalesce(%s::timestamptz, now()))",
            (s.booking, card, choice, s.row_id, at),
        )
    coupon = await _issue(conn, s.row_id, key, s.offer, at)
    await _notify(conn, s)
    return s.claim(coupon, [])


def _chosen(questions: list[SurveyQuestion], answers: object) -> list[tuple[str, str]]:
    """(card, choice) for every question, or AnswersError: exactly the questions' cards, each a
    choice counted from 1, as a string."""
    cards = [q.card for q in questions]
    if not isinstance(answers, dict) or set(cast(dict[str, object], answers)) != set(cards):
        raise AnswersError(f'"answers" must answer exactly these cards: {", ".join(cards)}.')
    given = cast(dict[str, object], answers)
    out: list[tuple[str, str]] = []
    for q in questions:
        choice = given[q.card]
        if not (
            isinstance(choice, str) and choice in {str(n) for n in range(1, len(q.choices) + 1)}
        ):
            raise AnswersError(f'Card {q.card}: the choice is "1" to "{len(q.choices)}".')
        out.append((q.card, choice))
    return out


@dataclass(frozen=True)
class _Scan:
    """An owner's scan, locked for a claim or an answer."""

    row_id: int
    token: str | None
    fresh: bool
    booking: UUID
    screen: UUID
    slot: UUID
    destination: str
    offer: Offer | None
    coupon_code: str | None
    until: datetime | None
    age: float
    survey: bool
    creative: Any
    ad_parameters: str

    def claim(self, coupon: Coupon | None, questions: list[SurveyQuestion] | None = None) -> Claim:
        return Claim(self.booking, self.offer, self.destination, coupon, questions)


async def _scan_for_update(
    conn: AsyncConnection, integration_id: UUID, scan_id: str, at: datetime | None = None
) -> _Scan:
    cur = await conn.execute(
        "select s.id, s.member_token, s.at > coalesce(%s::timestamptz, now()) - %s, "
        "l.booking_id, l.screen_id, t.id, "
        "l.destination, b.offer_title, b.offer_code, b.coupon_days, b.offer_fields, s.coupon_code, "
        "s.coupon_until, "
        "round(extract(epoch from coalesce(%s::timestamptz, now()) - s.at)::numeric, 1)::float8, "
        "b.survey, c.creative, c.ad_parameters "
        f"{_SCAN_OF_OWNER} for update of s",
        (at, CLAIM_TTL, at, scan_id, integration_id),
    )
    row = await cur.fetchone()
    if not row:
        raise ScanNotFoundError("No such scan.")
    row_id, token, fresh, booking, screen, slot, destination, title, code, days, fields, *rest = row
    offer = Offer(title, code, days, fields) if title else None
    return _Scan(row_id, token, fresh, booking, screen, slot, destination, offer, *rest)


async def _notify(conn: AsyncConnection, s: _Scan) -> None:
    """Tells the scanned screen, on commit, that its scan's member got the coupon."""
    payload = {
        "slot": str(s.slot),
        "screen": str(s.screen),
        "booking": str(s.booking),
        "age": s.age,
    }
    await conn.execute("select pg_notify(%s, %s)", (SCAN_CHANNEL, json.dumps(payload)))


async def _record(
    conn: AsyncConnection, row_id: int, key: str, at: datetime | None = None
) -> None:
    """Records the member's claim on this scan, issuing nothing."""
    cur = await conn.execute(
        "update scans set member_token = %s, member_at = coalesce(%s::timestamptz, now()) "
        "where id = %s and member_token is null returning id",
        (key, at, row_id),
    )
    if await cur.fetchone() is None:
        raise ScanClaimedError("This scan was already claimed.")


async def _answered(conn: AsyncConnection, booking: UUID, key: str) -> bool:
    """Whether the member has answered the booking's survey, on any of their scans."""
    cur = await conn.execute(
        "select 1 from answers a join scans s on s.id = a.scan_id "
        "where a.booking_id = %s and s.member_token = %s limit 1",
        (booking, key),
    )
    return await cur.fetchone() is not None


_OF_MEMBER = (
    "from scans s join short_links l on l.code = s.short_code "
    "where l.booking_id = %s and s.member_token = %s"
)


async def _claimed_before(conn: AsyncConnection, booking: UUID, key: str) -> bool:
    cur = await conn.execute(f"select 1 {_OF_MEMBER} limit 1", (booking, key))
    return await cur.fetchone() is not None


async def _coupon_of(conn: AsyncConnection, booking: UUID, key: str) -> Coupon | None:
    """The member's coupon in the booking: the one scan of theirs that holds it, whichever."""
    cur = await conn.execute(
        f"select s.coupon_code, s.coupon_until {_OF_MEMBER} and s.coupon_code is not null",
        (booking, key),
    )
    row = await cur.fetchone()
    return Coupon(row[0], row[1]) if row else None


async def _issue(
    conn: AsyncConnection,
    row_id: int,
    member: str,
    offer: Offer | None,
    at: datetime | None = None,
) -> Coupon | None:
    """Records the member's claim and, with an offer, a coupon with a code no other has."""
    for _ in range(5):
        new = offer and "-".join(filter(None, [offer.code, coupons.draw()]))
        try:
            async with conn.transaction():  # a savepoint: a taken code draws again
                cur = await conn.execute(
                    "update scans set member_token = %s, "
                    "member_at = coalesce(%s::timestamptz, now()), coupon_code = %s, "
                    "coupon_until = case when %s::text is null then null "
                    "else coalesce(%s::timestamptz, now()) "
                    "+ make_interval(days => %s) end "
                    # safe if the caller autocommits; a survey's claim recorded the member first
                    "where id = %s and (member_token is null or member_token = %s) "
                    "returning coupon_until",
                    (member, at, new, new, at, offer and offer.days, row_id, member),
                )
                row = await cur.fetchone()
        except UniqueViolation:
            continue
        if row is None:
            raise ScanClaimedError("This scan was already claimed.")
        return Coupon(new, row[0]) if new else None
    raise RuntimeError("Five coupon codes in a row were taken.")


async def lookup(
    conn: AsyncConnection, integration_id: UUID, scan_id: str
) -> tuple[UUID, str] | None:
    """A scan's booking and the advertiser's page, for someone who doesn't log in."""
    if "\x00" in scan_id:
        return None
    cur = await conn.execute(
        f"select l.booking_id, l.destination {_SCAN_OF_OWNER}", (scan_id, integration_id)
    )
    row = await cur.fetchone()
    return (row[0], row[1]) if row else None


class ScanCount(NamedTuple):
    booking: UUID
    first: date
    last: date
    scans: int
    members: int  # distinct members who claimed (a repeat scan by one counts once)
    used: int
    amount: int | None  # the counted uses' amounts, in minor units; None if none had one


async def scan_counts(
    conn: AsyncConnection, slot_id: UUID | None = None, *, bookings: Sequence[UUID] | None = None
) -> list[ScanCount]:
    """Every booking ever in the slot (or the given bookings), oldest first, with its scans,
    member scans and coupons used (zero included)."""
    where, arg = booking_filter(slot_id, bookings)
    cur = await conn.execute(
        "select b.id, b.first_day, b.last_day, count(s.id)::int, "
        "count(distinct s.member_token)::int, "
        "count(s.used_at)::int, sum(s.used_amount)::bigint "
        "from bookings b "
        "left join short_links l on l.booking_id = b.id "
        "left join scans s on s.short_code = l.code "
        f"where {where} group by b.id order by b.created_at, b.id",
        (arg,),
    )
    return [ScanCount(*r) for r in await cur.fetchall()]
