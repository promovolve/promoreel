"""What a playlist can show besides an owner's videos: widgets, each 30 s."""

from datetime import date

from promoreel import install

KINDS = ("weather", "news")
NAMES = {"weather": "Weather", "news": "News"}
SECONDS = 30
TAKEN = ("天気", "最高気温", "降水確率", "ニュース")  # {names} no ad may use: widgets show them


def offered() -> tuple[str, ...]:
    """The kinds an owner can add: the weather reads Japan's forecasts, so only in Japan."""
    return KINDS if install.TIMEZONE == "Asia/Tokyo" else ("news",)


def weather(place: str, forecast: dict | None, today: date) -> dict | None:  # type: ignore[type-arg]
    """The weather widget as a /screen/state entry; None without today's forecast (past midnight,
    until JMA's first report is fetched)."""
    if forecast is None or forecast.get("date") != today.isoformat():
        return None
    return {"widget": "weather", "seconds": SECONDS, "place": place, "forecast": forecast}


def news(feed: dict | None, zone: str) -> dict | None:  # type: ignore[type-arg]
    """The news widget as a /screen/state entry: the feed's source and fresh items, and the
    slot's timezone for their times; None with none."""
    return {"widget": "news", "seconds": SECONDS, "zone": zone, **feed} if feed else None
