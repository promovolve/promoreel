"""Survey answers (Cuelay's question cards) and page-slot views, per booking: what the ad's
answer link and <cuelay-video>'s view beacon report. Nothing about the viewer is kept."""

import re
from collections.abc import Sequence
from datetime import date
from typing import Any, LiteralString, NamedTuple, cast
from uuid import UUID

from psycopg import AsyncConnection

from promoreel.media import as_obj
from promoreel.variables import REF, defaults

CARD = re.compile(r"[A-Za-z0-9_-]{1,64}")
CHOICE = re.compile(r"skip|[1-6]")  # a card has 2-6 choices, counted from 1


async def record_answer(
    conn: AsyncConnection, booking: UUID, card: str, choice: str, ad: str | None = None
) -> bool:
    """One answer, to the scheduled `ad` that asked (None: the booking's usual one); False
    (nothing stored) for junk or a booking that doesn't exist."""
    if not (CARD.fullmatch(card) and CHOICE.fullmatch(choice)):
        return False
    cur = await conn.execute(
        "insert into answers (booking_id, card, choice, creative) "
        "select id, %s, %s, %s from bookings where id = %s",
        (card, choice, ad, booking),
    )
    return cur.rowcount == 1


async def record_answers(
    conn: AsyncConnection, answers: list[tuple[UUID, str, str, str | None]]
) -> None:
    """A batch of `record_answer`s (booking, card, choice, ad)."""
    for a in answers:
        await record_answer(conn, *a)


# k-anonymity for coupon use by choice: shown for a question only when each of its choices has at
# least this many members whose coupon the till used, so an advertiser that also gets member-level
# till data can't tell what a coupon user answered. Never amounts per choice (matchable to
# purchases).
K_ANONYMITY = 5
# ...and only once the figures are final, so two reports can't be compared to find one new coupon
# user: from the booking's last day + the coupon's days + this. 2 days cover a coupon claimed past
# midnight in any time zone, 7 cover late till reports; uses reported after it never count.
FINAL_AFTER = 9


class Question(NamedTuple):
    text: str
    choices: list[tuple[str, int]]  # (the choice's text, answers), in order
    skips: int
    used: list[int] | None = None  # per choice, members whose coupon was used; None: not shown
    seen: int = 0  # the views of the ad asking it, or a survey's scans
    ad: str | None = None  # the scheduled ad asking it; None: the booking's usual ad


class AnswerCount(NamedTuple):
    booking: UUID
    first: date
    last: date
    views: int
    questions: list[Question]
    survey: bool = False  # its QR code opens the survey page: answers per scan, not view
    scans: int = 0
    members: bool = False  # a survey in an owner's slot: members answer for the coupon
    final_day: date | None = None  # a member survey's figures aren't final: use by choice waits


def _questions(
    creative: Any, ad_parameters: str
) -> tuple[dict[tuple[str, tuple[str, ...]], list[Any]], dict[str, Any]]:
    """The creative's questions in layer order, as the viewer read them (the tag's `{name}`s
    filled in, as Cuelay's runtime fills them), and each card's: cards asking the same question
    with the same choices, in order (a landscape and a portrait card, say), are one question.
    Ingest checks little of a creative, so anything malformed reads as missing."""
    vars = defaults(ad_parameters)

    def text(x: Any) -> str:
        return REF.sub(lambda m: vars.get(m[1], m[0]), x) if isinstance(x, str) else ""

    def items(x: Any) -> list[Any]:
        return cast(list[Any], x) if isinstance(x, list) else []

    rows: dict[tuple[str, tuple[str, ...]], list[Any]] = {}
    of: dict[str, Any] = {}
    for layer in map(as_obj, items(as_obj(creative).get("layers"))):
        c = as_obj(layer.get("content"))
        if c.get("kind") != "card":
            continue
        key = (text(c.get("question")), tuple(text(x) for x in items(c.get("choices"))))
        of[str(layer.get("id"))] = rows.setdefault(key, [[0] * len(key[1]), 0])
    return rows, of


class SurveyQuestion(NamedTuple):
    card: str  # the first card asking it: a survey page's answer is stored under this id
    text: str
    choices: list[str]


def survey_questions(creative: Any, ad_parameters: str) -> list[SurveyQuestion]:
    """The creative's questions as the report counts them, in layer order. One with no choices
    can't be answered, and one whose card id another card took has nowhere to store its answer:
    both are left out."""
    rows, of = _questions(creative, ad_parameters)
    first: dict[int, str] = {}
    for card, row in of.items():
        first.setdefault(id(row), card)
    return [
        SurveyQuestion(first[id(row)], text, list(choices))
        for (text, choices), row in rows.items()
        if choices and id(row) in first
    ]


def booking_filter(
    slot_id: UUID | None, bookings: Sequence[UUID] | None
) -> tuple[LiteralString, Any]:
    """The where clause (on `bookings b`) and its argument; exactly one of a slot or bookings."""
    if (slot_id is None) == (bookings is None):
        raise ValueError("Give a slot or bookings, not both or neither.")
    return (
        ("b.slot_id = %s", slot_id)
        if slot_id is not None
        else ("b.id = any(%s)", list(bookings or []))
    )


# the ad an answer is to: its link's (a page), or its scan's short link's (a survey); null: the
# booking's usual one
_ANSWERED = (
    "from answers a join bookings b on b.id = a.booking_id "
    "left join scans s on s.id = a.scan_id left join short_links k on k.code = s.short_code "
)


async def answer_counts(
    conn: AsyncConnection, slot_id: UUID | None = None, *, bookings: Sequence[UUID] | None = None
) -> list[AnswerCount]:
    """Every booking ever in the slot (or the given bookings), oldest first, with its page-slot
    views and its answers per question and choice (zero included): its usual ad's questions, then
    each scheduled ad's, by name. Answers for an ad that isn't the advertiser's, or a card or
    choice the ad lacks, count nowhere."""
    where, arg = booking_filter(slot_id, bookings)
    cur = await conn.execute(
        "select b.id, b.first_day, b.last_day, "
        "(select count(*) from views v where v.booking_id = b.id)::int, b.survey, "
        "(select count(*) from scans s join short_links l on l.code = s.short_code "
        "where l.booking_id = b.id)::int, t.integration_id is not null, "
        "b.last_day + b.coupon_days + %s, current_date >= b.last_day + b.coupon_days + %s "
        "from bookings b join slots t on t.id = b.slot_id "
        f"where {where} order by b.created_at, b.id",
        (FINAL_AFTER, FINAL_AFTER, arg),
    )
    found = await cur.fetchall()
    ads: dict[UUID, list[_Asking]] = {}
    cur = await conn.execute(
        "select b.id, x.sha, x.name, c.creative, c.ad_parameters, case when b.survey then "
        "(select count(*) from scans s join short_links l on l.code = s.short_code "
        "where l.booking_id = b.id and l.creative is not distinct from x.sha) else "
        "(select count(*) from views v "
        "where v.booking_id = b.id and v.creative is not distinct from x.sha) end::int "
        "from bookings b cross join lateral ("
        "select null sha, null name union all "
        "select g.creative, min(a.name) from ("
        "select creative from short_links where booking_id = b.id "
        "union select creative from answers where booking_id = b.id "
        "union select creative from views where booking_id = b.id) g "
        "join io_lines l on l.booking_id = b.id join ios i on i.id = l.io_id "
        "join ad_versions v on v.creative = g.creative "
        "join ads a on a.id = v.ad_id and a.org_id = i.advertiser_id group by g.creative"
        ") x join creatives c on c.sha256 = coalesce(x.sha, b.creative) "
        f"where {where} order by x.sha is not null, x.name, x.sha",
        (arg,),
    )
    for b, *asking in await cur.fetchall():
        ads.setdefault(b, []).append(_Asking(*asking))
    cur = await conn.execute(
        "select a.booking_id, coalesce(a.creative, k.creative), a.card, a.choice, count(*)::int "
        f"{_ANSWERED} where {where} "
        # a survey booking's rate is over its scans: its ad's page answers, if any, don't count
        "and (not b.survey or a.scan_id is not null) group by 1, 2, 3, 4",
        (arg,),
    )
    answers = _by_ad(await cur.fetchall())
    # a member survey's answers whose scan holds a coupon the till used (answer_scan issues the
    # coupon on the answer's scan)
    cur = await conn.execute(
        "select a.booking_id, coalesce(a.creative, k.creative), a.card, a.choice, count(*)::int "
        f"{_ANSWERED} where {where} and b.survey and s.used_at is not null "
        "and s.used_reported_at < (b.last_day + b.coupon_days + %s)::timestamptz "
        "group by 1, 2, 3, 4",
        (arg, FINAL_AFTER),
    )
    used = _by_ad(await cur.fetchall())
    out: list[AnswerCount] = []
    for b, first, last, views, survey, scans, owner, final_day, final in found:
        members = survey and owner
        questions: list[Question] = []
        for x in ads[b]:
            key = (b, x.sha)
            questions += _counted(
                x, answers.get(key, []), used.get(key, []) if members and final else None
            )
        out.append(
            AnswerCount(
                b,
                first,
                last,
                views,
                questions,
                survey,
                scans,
                members,
                final_day if members and not final else None,
            )
        )
    return out


class _Asking(NamedTuple):
    """An ad a booking played, and how often it was seen."""

    sha: str | None  # None: the booking's usual ad
    name: str | None
    creative: Any
    ad_parameters: str
    seen: int


type _Choices = list[tuple[str, str, int]]  # (card, choice, how many)


def _by_ad(rows: list[tuple[Any, ...]]) -> dict[tuple[UUID, str | None], _Choices]:
    out: dict[tuple[UUID, str | None], _Choices] = {}
    for b, ad, card, choice, n in rows:
        out.setdefault((b, ad), []).append((card, choice, n))
    return out


def _counted(x: _Asking, answers: _Choices, used: _Choices | None) -> list[Question]:
    """The ad's questions with their answers; `used`: the final coupon uses, None if not shown."""
    rows, of = _questions(x.creative, x.ad_parameters)
    used_of: dict[int, list[int]] = {id(row): [0] * len(row[0]) for row in rows.values()}
    for card, choice, n in used or []:
        row = of.get(card)
        if row is not None and choice.isdigit() and 1 <= int(choice) <= len(row[0]):
            used_of[id(row)][int(choice) - 1] += n
    for card, choice, n in answers:
        row = of.get(card)
        if row is None:
            continue
        if choice == "skip":
            row[1] += n
        elif choice.isdigit() and 1 <= int(choice) <= len(row[0]):
            row[0][int(choice) - 1] += n
    return [
        Question(
            text,
            list(zip(choices, row[0], strict=True)),
            row[1],
            _k_anonymous(used_of[id(row)]) if used is not None else None,
            x.seen,
            x.name,
        )
        for (text, choices), row in rows.items()
    ]


def _k_anonymous(used: list[int]) -> list[int] | None:
    """`used` if every choice reaches K_ANONYMITY, else None: all of a question's or none."""
    return used if used and min(used) >= K_ANONYMITY else None
