"""One Example per state of each component in templates/components/, with fixed values and no
database. The catalogue (catalogue.py) draws them; a test holds every macro to one."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from promoreel import dayparts, sales
from promoreel.dayparts import Daypart
from promoreel.ios import Offerable, Quote
from promoreel.slots import Slot
from promoreel.venues import Venue


@dataclass(frozen=True)
class Example:
    component: str  # file stem in templates/components/
    name: str  # the id is f"{component}/{name}"
    source: str  # Jinja calling the macros as `c.<macro>(…)`, call blocks allowed
    context: dict[str, Any] = field(default_factory=dict[str, Any])


_WD = '{% set wd = [t("Mon"), t("Tue"), t("Wed"), t("Thu"), t("Fri"), t("Sat"), t("Sun")] %}'
_ID = UUID(int=1)
_MON = date(2026, 12, 7)
_WEEK: dayparts.Week = {(d, h): _ID for d in range(7) for h in (6, 7, 8, 17, 18)}


def _daypart(closed: bool = False, positions: int = 3) -> Daypart:
    return Daypart(_ID, _ID, "Morning", "#2e7d6b", positions, 300, 1800, 6000, closed)


def _offer(n: int, full: list[int] = [], closed: bool = False) -> Offerable:
    dates = [_MON + timedelta(days=i) for i in range(n)]
    slot = Slot(_ID, "Entrance screen", "Asia/Tokyo", datetime(2026, 1, 1), _ID)
    return Offerable(
        slot,
        "Hanamaru",
        _daypart(closed),
        Quote(1800, dates[0], dates[-1], dates),
        1,
        [dates[i] for i in full],
        _WEEK,
        {d: {h: _ID for h in (6, 7, 8, 17, 18)} for d in dates},
        2,
        False,
    )


# a 4:3 grey stand-in for a venue's photo (media_url passes it through)
_PHOTO = (
    "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 4 3'>"
    "<rect width='4' height='3' fill='%23bbb'/></svg>"
)


def _venue(**kw: Any) -> Venue:
    f: dict[str, Any] = dict(
        id=_ID,
        org_id=_ID,
        name="Hanamaru Aoba",
        prefecture=14,
        city="Yokohama",
        street="1-2-3",
        lat=35.45,
        lng=139.63,
        kind="retail",
        photo=None,
        about="Open until 22:00.",
        created_at=datetime(2026, 1, 1),
    )
    return Venue(**{**f, **kw})


def _cells(runs: bool = True) -> list[sales.Cell]:
    return [
        sales.Cell(_MON + timedelta(days=i), runs and i != 3, 3, i % 4, i % 2) for i in range(14)
    ]


_KEPT = {"id": "1", "reason": "Not a fit for this venue."}
_DECIDE = (
    '{{ c.decide("/inbox/1", 1, "Acme", "The advertiser is told, and the dates are freed.") }}'
)
_LINK = "https://www.google.com/maps/search/?api=1&query=Yokohama"

EXAMPLES = [
    Example("alert", "error", '{{ c.alert(error="Enter a positive amount.") }}'),
    Example("alert", "notice", '{{ c.alert(notice="Saved.") }}'),
    Example("alert", "both", '{{ c.alert(error="Not saved.", notice="Another was.") }}'),
    Example("alert", "note", "{% call c.note() %}Nothing matches.{% endcall %}"),
    Example("alert", "status", '{% call c.note("status") %}Added to the draft.{% endcall %}'),
    Example("alert", "advisory", '{% call c.note("advisory") %}Add a card first.{% endcall %}'),
    Example(
        "alert",
        "error-with-link",
        '{% call c.note("error") %}Add a card first. <a href="/wallet">Wallet</a>{% endcall %}',
    ),
    Example("done", "two-lines", '{{ c.done(["Approved 2 lines.", "Freed 3 days."]) }}'),
    Example("decide", "waiting", _DECIDE),
    Example("decide", "refused", _DECIDE, {"kept": _KEPT, "error": "Give a reason."}),
    Example(
        "part",
        "now",
        '{% call c.part("needs", "Needs you", "now") %}<p>Two IOs wait.</p>{% endcall %}',
    ),
    Example(
        "part",
        "other",
        '{% call c.part("as-advertiser", "As Advertiser", "other") %}'
        "<p>One draft.</p>{% endcall %}",
    ),
    Example(
        "part",
        "lead",
        '{% call c.part("money", "Earn", "lead") %}<div><p>Still to air.</p></div>{% endcall %}',
    ),
    Example(
        "part",
        "two-on-a-page",
        '{% call c.part("money-advertiser", "Advertiser") %}<p>Held ¥12,000</p>{% endcall %}'
        '{% call c.part("money-owner", "Owner") %}<p>Received ¥0</p>{% endcall %}',
    ),
    Example(
        "figure", "lead", '<div class="lead">{{ c.figure("Still to come", "¥12,000") }}</div>'
    ),
    Example("figure", "zero", '<div class="lead">{{ c.figure("Still to come", "¥0") }}</div>'),
    Example("figure", "today", '{{ c.figure("Earned today", "¥1,800", "today") }}'),
    Example(
        "figure",
        "values",
        '{% call c.figures("Values") %}{{ c.amount("Still to air", "¥9,000") }}'
        '{{ c.amount("Being checked", "") }}{% endcall %}',
    ),
    Example("period", "1-day", '{{ c.period("day", 1) }}'),
    Example("period", "3-days", '{{ c.period("day", 3) }}'),
    Example("period", "1-week", '{{ c.period("week", 1) }}'),
    Example("period", "4-weeks", '{{ c.period("week", 4) }}'),
    Example("period", "1-month", '{{ c.period("month", 1) }}'),
    Example("period", "3-months", '{{ c.period("month", 3) }}'),
    Example("day", "day", _WD + "{{ c.day(d, wd) }}", {"d": _MON}),
    Example("day", "wday", _WD + "{{ c.wday(d, wd) }}", {"d": _MON}),
    Example("day", "md", "{{ c.md(d) }}", {"d": _MON}),
    Example("day", "days", _WD + "{{ c.days(ds, wd) }}", {"ds": [_MON, _MON + timedelta(days=2)]}),
    Example(
        "sales",
        "table",
        _WD + "{{ c.sales(rows, wd, hours_text, week) }}",
        {
            "rows": [
                sales.KindRow(_daypart(), _cells()),
                sales.KindRow(_daypart(closed=True), _cells()),
                sales.KindRow(_daypart(positions=6), _cells(runs=False)),
            ],
            "hours_text": dayparts.hours_text,
            "week": _WEEK | {(5, 20): _ID},
        },
    ),
    Example(
        "venue_head",
        "full",
        "{{ c.venue_head(venue, owner, kinds, link) }}",
        {
            "venue": _venue(photo=_PHOTO),
            "owner": "Hanamaru",
            "kinds": {"retail": "Retail"},
            "link": _LINK,
        },
    ),
    Example(
        "venue_head",
        "bare",
        "{{ c.venue_head(venue, owner, kinds, link) }}",
        {
            "venue": _venue(prefecture=None, kind=None, about=""),
            "owner": "Hanamaru",
            "kinds": {"retail": "Retail"},
            "link": None,
        },
    ),
    Example(
        "venue_form",
        "in-place",
        '{{ c.venue_form("/settings/venues", venue, venue.photo, "/start", hx) }}',
        {
            "venue": _venue(photo=_PHOTO),
            "prefectures": ["Tokyo", "Kanagawa"],
            "kinds": {"retail": "Retail"},
            "hx": 'hx-target="#start"',
            "address_data": "/addresses/ja",
        },
    ),
    Example("strip", "week", _WD + "{{ c.strip(o, wd) }}", {"o": _offer(7, [2])}),
    Example("strip", "closed", _WD + "{{ c.strip(o, wd) }}", {"o": _offer(7, closed=True)}),
    Example(
        "strip",
        "week-mine",
        _WD + "{{ c.strip(o, wd, mine=mine, sold_out=sold_out) }}",
        {
            "o": _offer(7, [2]),
            "mine": {_MON + timedelta(days=i) for i in (0, 1, 4)},
            "sold_out": {_MON + timedelta(days=2)},
        },
    ),
    Example("strip", "month", _WD + "{{ c.strip(o, wd) }}", {"o": _offer(28, [9, 10])}),
    Example("strip", "full", _WD + "{{ c.strip(o, wd) }}", {"o": _offer(7, list(range(7)))}),
    Example("strip", "long", _WD + "{{ c.strip(o, wd) }}", {"o": _offer(70, [9, 10])}),
    Example("loop", "picker", '{{ c.picker("positions", 8, 4) }}'),
    Example("loop", "capped", '{{ c.picker("positions", 10, 1, "At most 10.") }}'),
    Example("loop", "held", '{{ c.picker("positions", none, 4) }}'),
    Example("loop", "span", "{{ c.span(150) }}"),
    Example("loop", "step", '{{ c.step("Up", "One advertiser more") }}'),
    Example("remove", "delete", '{{ c.remove("/x/delete", "Delete", "Delete it? It can\'t be undone.") }}'),
    Example(
        "panel",
        "form",
        '{% call c.panel("p1", "+ New kind") %}<form><label>Name<input></label>'
        "<button>Add</button></form>{% endcall %}",
    ),
    Example("swatch", "color", '{{ c.swatch("#2e7d6b") }}'),
    Example("swatch", "eraser", "{{ c.swatch() }}"),
    Example(
        "table",
        "default",
        '{% set k = cols("Kind", Col("Total", num=True)) %}'
        "{% call c.table(k) %}<tr>{{ c.td(k[0], 'Morning') }}"
        "{{ c.td(k[1], 12000|money) }}</tr>{% endcall %}",
    ),
    Example(
        "table",
        "empty",
        '{% set k = cols("Kind", Col("Total", num=True), Col("Remove", cls="act")) %}'
        "{% call c.table(k, label='Sales') %}"
        "<tr>{% call c.td(k[0], span=3) %}Nothing yet.{% endcall %}</tr>{% endcall %}",
    ),
    Example(
        "table",
        "total",
        '{% set k = cols("Kind", Col("Total", num=True), Col("Remove", cls="act")) %}'
        "{% call c.table(k) %}"
        "<tr>{{ c.td(k[0], 'Morning') }}{{ c.td(k[1], 12000|money) }}"
        "{% call c.td(k[2]) %}<form><button>Remove</button></form>{% endcall %}</tr>"
        '<tr class="total"><th>Total</th>{{ c.td(k[1], 12000|money) }}{{ c.td(k[2], "") }}</tr>'
        "{% endcall %}",
    ),
    Example(
        "table",
        "long-words",
        '{% set k = cols("Name", Col("Total", num=True)) %}'
        "{% call c.table(k) %}<tr>"
        "{{ c.td(k[0], 'ハナマルスーパーマーケット駅前第二店舗営業所特別価格販売促進部門') }}"
        "{{ c.td(k[1], 12000|money) }}</tr>{% endcall %}",
    ),
    Example(
        "week",
        "grid",
        _WD + '<div class="grid">{% call(w, h) c.week(wd) %}<i>{{ h if h % 6 == 0 }}</i>'
        "{% endcall %}</div>",
    ),
]


def example(id: str) -> Example:
    for ex in EXAMPLES:
        if f"{ex.component}/{ex.name}" == id:
            return ex
    raise KeyError(id)
