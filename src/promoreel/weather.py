"""Weather for widgets from the Japan Meteorological Agency's forecast JSON (free, no key; credit
出典：気象庁). Undocumented, so read defensively: any part it can't read is left out. Fetched
per forecast office by the server, cached; screens never ask JMA."""

import asyncio
import json
import urllib.request
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo


FORECAST = "予報"  # the values key of the structured forecast, as JSON
JST = ZoneInfo("Asia/Tokyo")
URL = "https://www.jma.go.jp/bosai/forecast/data/forecast/{office}.json"
# Prefectures with several offices use their main one: 札幌, 鹿児島, 沖縄本島.
_MAIN = {1: "016000", 46: "460100", 47: "471000"}

Fetch = Callable[[str], Awaitable[bytes]]


def office(prefecture: int) -> str:
    """The forecast office of a prefecture (JIS code 1–47)."""
    return _MAIN.get(prefecture, f"{prefecture:02d}0000")


def _num(v: Any) -> int | None:
    s = str(v).strip()
    return int(s) if s.lstrip("-").isdigit() else None


def _series(data: Any, element: int, i: int) -> tuple[list[str], dict[str, Any]]:
    """(timeDefines, first area) of a series; ([], {}) when it isn't there."""
    try:
        s = data[element]["timeSeries"][i]
        return [str(t) for t in s["timeDefines"]], dict(s["areas"][0])
    except (LookupError, TypeError, ValueError):
        return [], {}


def _at(area: dict[str, Any], key: str, i: int) -> Any:
    try:
        return area[key][i]
    except (LookupError, TypeError):
        return None


def forecast(body: bytes, today: date) -> dict[str, Any] | None:
    """Everything a widget shows: the lead day (today while today's high is still given, else
    tomorrow), its 6-hourly chance of rain, the day after, and the week. None when the lead
    day has no weather words."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    days, wx = _series(data, 0, 0)
    ptimes, pa = _series(data, 0, 1)
    ttimes, ta = _series(data, 0, 2)
    wdays, wk = _series(data, 1, 0)
    wtimes, wt = _series(data, 1, 1)
    iso = [(today + timedelta(d)).isoformat() for d in range(3)]
    temp = {t: _num(v) for t, v in zip(ttimes, ta.get("temps") or [], strict=False)}

    def short(day: str, hour: str) -> int | None:
        # today's 00:00 may repeat the high: today's low is the week's only
        if hour == "00:00" and day <= iso[0]:
            return None
        return next((v for t, v in temp.items() if t[:10] == day and t[11:16] == hour), None)

    start = 0 if any(t[:10] == iso[0] and t[11:16] == "09:00" for t in ttimes) else 1

    def entry(n: int, label: str) -> dict[str, Any] | None:
        day = iso[n]
        i = next((k for k, t in enumerate(days) if t[:10] == day), None)
        words = _at(wx, "weathers", i) if i is not None else None
        if not words:
            return None
        w = next((k for k, t in enumerate(wdays) if t[:10] == day), None)
        high = short(day, "09:00")
        low = short(day, "00:00")
        if w is not None:
            high = _num(_at(wt, "tempsMax", w)) if high is None else high
            low = _num(_at(wt, "tempsMin", w)) if low is None else low
        return {
            "day": label,
            "date": day,
            "code": str(_at(wx, "weatherCodes", i) or ""),
            "words": "".join(str(words).split()),
            "high": high,
            "low": low,
        }

    labels = ("today", "tomorrow", "after")
    lead, nxt = entry(start, labels[start]), entry(start + 1, labels[start + 1])
    if lead is None:
        return None
    pops = [
        next(
            (
                _num(v)
                for t, v in zip(ptimes, pa.get("pops") or [], strict=False)
                if t[:10] == lead["date"] and t[11:13] == h
            ),
            None,
        )
        for h in ("00", "06", "12", "18")
    ]
    week = [
        {
            "date": t[:10],
            "code": str(_at(wk, "weatherCodes", k) or ""),
            "pop": _num(_at(wk, "pops", k)),
            "high": _num(_at(wt, "tempsMax", k))
            if short(t[:10], "09:00") is None
            else short(t[:10], "09:00"),
            "low": _num(_at(wt, "tempsMin", k))
            if short(t[:10], "00:00") is None
            else short(t[:10], "00:00"),
        }
        for k, t in enumerate(wdays)
        if t[:10] >= lead["date"]
    ][:7]
    return {"date": today.isoformat(), "lead": lead, "pops": pops, "next": nxt, "week": week}


async def jma(office_code: str) -> bytes:
    """JMA's forecast JSON for an office. The standard library in a thread: httpx is only a
    test dependency."""

    def get() -> bytes:
        with urllib.request.urlopen(URL.format(office=office_code), timeout=5) as r:  # noqa: S310  # a fixed https URL
            return r.read(2_000_000)

    return await asyncio.to_thread(get)
