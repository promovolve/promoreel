import json
from datetime import date
from typing import Any


from promoreel import weather

# The shape of JMA's forecast JSON (bosai/forecast/data/forecast/{office}.json), cut down.
FORECAST = [
    {
        "timeSeries": [
            {
                "timeDefines": ["2026-12-17T11:00:00+09:00", "2026-12-18T00:00:00+09:00"],
                "areas": [
                    {"area": {"name": "東京地方"}, "weathers": ["晴れ　時々　くもり", "くもり"]}
                ],
            },
            {
                "timeDefines": [
                    "2026-12-17T06:00:00+09:00",
                    "2026-12-17T12:00:00+09:00",
                    "2026-12-17T18:00:00+09:00",
                    "2026-12-18T00:00:00+09:00",
                ],  # fmt: skip
                "areas": [{"area": {"name": "東京地方"}, "pops": ["10", "30", "20", "0"]}],
            },
            {
                "timeDefines": [
                    "2026-12-17T09:00:00+09:00",
                    "2026-12-18T00:00:00+09:00",
                    "2026-12-18T09:00:00+09:00",
                ],  # fmt: skip
                "areas": [{"area": {"name": "東京"}, "temps": ["18", "6", "15"]}],
            },
        ]
    }
]
SAMPLE = json.dumps(FORECAST, ensure_ascii=False).encode()
TODAY = date(2026, 12, 17)


def test_office() -> None:
    assert [weather.office(p) for p in (13, 1, 46, 47)] == ["130000", "016000", "460100", "471000"]


def _full() -> list[Any]:
    short = json.loads(SAMPLE)[0]
    area = short["timeSeries"][0]["areas"][0]
    short["timeSeries"][0]["timeDefines"].append("2026-12-19T00:00:00+09:00")
    area["weathers"].append("くもり")
    area["weatherCodes"] = ["101", "202", "200"]
    days = [f"2026-12-{d}T00:00:00+09:00" for d in range(17, 24)]
    weekly = {
        "timeSeries": [
            {
                "timeDefines": days,
                "areas": [
                    {
                        "weatherCodes": ["101", "202", "200", "100", "100", "300", "101"],
                        "pops": ["", "30", "20", "10", "0", "60", "10"],
                    }
                ],
            },
            {
                "timeDefines": days,
                "areas": [
                    {
                        "tempsMin": ["", "6", "5", "4", "3", "7", "4"],
                        "tempsMax": ["", "15", "13", "12", "14", "11", "13"],
                    }
                ],
            },
        ]
    }
    return [short, weekly]


FULL = _full()
EVENING = _full()
_t = EVENING[0]["timeSeries"][2]
_t["timeDefines"], _t["areas"][0]["temps"] = _t["timeDefines"][1:], ["6", "15"]


def _body(data: list[Any]) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode()


def test_forecast_morning_leads_with_today() -> None:
    f = weather.forecast(_body(FULL), TODAY)
    assert f["lead"] == {
        "day": "today",
        "date": "2026-12-17",
        "code": "101",
        "words": "晴れ時々くもり",
        "high": 18,
        "low": None,
    }
    assert f["pops"] == [None, 10, 30, 20]
    assert f["next"]["day"] == "tomorrow" and (f["next"]["high"], f["next"]["low"]) == (15, 6)
    assert len(f["week"]) == 7 and f["week"][0]["pop"] is None
    assert f["week"][0]["high"] == 18 and f["week"][2]["high"] == 13


def test_forecast_evening_leads_with_tomorrow() -> None:
    f = weather.forecast(_body(EVENING), TODAY)
    assert f["lead"]["day"] == "tomorrow" and f["lead"]["date"] == "2026-12-18"
    assert (f["lead"]["high"], f["lead"]["low"]) == (15, 6)
    assert f["next"]["day"] == "after" and (f["next"]["high"], f["next"]["low"]) == (13, 5)
    assert f["week"][0]["date"] == "2026-12-18" and len(f["week"]) == 6


def test_forecast_unreadable_is_none() -> None:
    for body in (b"{}", b"<html>", b"[]", b'[{"timeSeries": [{}]}]'):
        assert weather.forecast(body, TODAY) is None


def test_forecast_todays_low_never_comes_from_todays_midnight() -> None:
    data = _full()
    t = data[0]["timeSeries"][2]
    t["timeDefines"].insert(0, "2026-12-17T00:00:00+09:00")
    t["areas"][0]["temps"].insert(0, "18")  # JMA's morning reports may repeat the high there
    f = weather.forecast(_body(data), TODAY)
    assert (f["lead"]["low"], f["week"][0]["low"], f["next"]["low"]) == (None, None, 6)
    data[1]["timeSeries"][1]["areas"][0]["tempsMin"][0] = "4"  # the week's is today's low
    f = weather.forecast(_body(data), TODAY)
    assert (f["lead"]["low"], f["week"][0]["low"]) == (4, 4)
