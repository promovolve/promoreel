"""A survey booking's QR code opens this page on the member's phone: the ad's questions, one
answer per question per scan, then a link to the advertiser. Nothing about the member is kept: no
IP (app.py keeps /s/ out of the access log), only the scan the answer came from. One cookie per
booking, "answered", tells this browser's later scans to thank rather than ask; Promoreel stores
nothing of it."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from html import escape
from urllib.parse import urlsplit

from psycopg import AsyncConnection

from promoreel.answers import SurveyQuestion, survey_questions
from promoreel.scans import CLAIM_TTL

HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",  # the advertiser's page never sees the scan id
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
}


@dataclass(frozen=True)
class Survey:
    row: int  # the scan's row id
    booking: str
    destination: str
    questions: list[SurveyQuestion]
    answered: set[str]
    closed: bool
    last_day: date


async def find(conn: AsyncConnection, scan_id: str) -> Survey | None:
    """The scan's survey; None for no such scan, or a scan of a booking that isn't an anonymous
    survey (an owner's survey is asked on the owner's page).
    Its age is the database's clock, as a claim's is (scans.py)."""
    cur = await conn.execute(
        "select s.id, s.at <= now() - %s, b.id, l.destination, c.creative, c.ad_parameters, "
        "array(select card from answers a where a.scan_id = s.id), b.last_day "
        "from scans s join short_links l on l.code = s.short_code "
        "join bookings b on b.id = l.booking_id "
        "join creatives c on c.sha256 = coalesce(l.creative, b.creative) "  # the ad scanned
        "join slots t on t.id = b.slot_id "
        # an owner's survey is for its members, asked on its own page
        "where s.public_id = %s and b.survey and t.integration_id is null",
        (CLAIM_TTL, scan_id),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    id, closed, booking, destination, creative, params, answered, last_day = row
    questions = survey_questions(creative, params)
    return Survey(id, booking, destination, questions, set(answered), closed, last_day)


async def answer(conn: AsyncConnection, s: Survey, card: str, choice: str) -> bool:
    """Stores the answer if the survey is open, `card` asks one of its questions and `choice` is
    one of that question's; a question already answered on this scan keeps its first answer.
    True when it was stored."""
    q = next((q for q in s.questions if q.card == card), None)
    if s.closed or q is None or choice not in {str(n) for n in range(1, len(q.choices) + 1)}:
        return False
    cur = await conn.execute(
        "insert into answers (booking_id, card, choice, scan_id) values (%s, %s, %s, %s) "
        "on conflict (scan_id, card) do nothing",
        (s.booking, card, choice, s.row),
    )
    return cur.rowcount == 1


def cookie_name(s: Survey) -> str:
    return f"answered-{s.booking}"


def cookie_expires(s: Survey) -> datetime:
    """Two days after the booking's last day, whatever the slot's timezone."""
    return datetime.combine(s.last_day + timedelta(days=2), time(), UTC)


def repeat(s: Survey, cookies: Mapping[str, str]) -> Survey:
    """A scan with no answers of its own, from a browser that answered this booking before, has
    no questions left: the page thanks, a post stores nothing."""
    if not s.answered and cookies.get(cookie_name(s)):
        return replace(s, questions=[])
    return s


STYLE = (
    "body{font:18px/1.4 system-ui,sans-serif;margin:0 auto;max-width:28rem;padding:24px 16px}"
    "form{margin:0 0 32px}button{display:block;width:100%;margin:8px 0;padding:14px;"
    "font:inherit;border:1px solid #888;border-radius:10px;background:#fff;color:#111}"
    "a{display:block;padding:14px 0;font-weight:600}"
)


def page(s: Survey | None) -> tuple[int, str]:
    """The status and the page for this scan's survey."""
    if s is None:
        return 404, _html("No such survey", "<p>No such survey.</p>")
    if s.closed:
        return 410, _html("Survey closed", "<p>This survey has closed.</p>")
    left = [q for q in s.questions if q.card not in s.answered]
    if not left:
        link = ""
        if s.destination.startswith(("https://", "http://")):  # a QR's own link isn't checked
            host = urlsplit(s.destination).hostname or s.destination
            link = f'<a href="{escape(s.destination)}" rel="noreferrer">Visit {escape(host)} →</a>'
        return 200, _html("Thanks!", f"<h1>Thanks!</h1>{link}")
    forms = "".join(
        f'<form method="post"><h1>{escape(q.text)}</h1>'
        + "".join(
            f'<button name="{escape(q.card)}" value="{n}">{escape(text)}</button>'
            for n, text in enumerate(q.choices, 1)
        )
        + "</form>"
        for q in left
    )
    return 200, _html("Survey", forms)


def _html(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>"
    )
