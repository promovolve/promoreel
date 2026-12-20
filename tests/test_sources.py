import asyncio
import json
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from ohra import (
    ActorContext,
    ActorRef,
    ActorSystem,
    Behavior,
    Behaviors,
    Entity,
    EntityRef,
    Sharding,
)

from promoreel import sources, weather
from promoreel.sources import SOURCE, Get, SourceCmd, Values, next_fetch, source_entity
from test_news import rss
from test_weather import SAMPLE

JST = ZoneInfo("Asia/Tokyo")


def test_next_fetch() -> None:
    def at(h: int, m: int = 0, day: int = 17) -> datetime:
        return datetime(2026, 12, day, h, m, tzinfo=JST)

    assert next_fetch("jma:130000", at(12)) == at(17, 10)  # after JMA's 11, 17 and 5 o'clock
    assert next_fetch("jma:130000", at(3)) == at(5, 10)
    assert next_fetch("jma:130000", at(18)) == at(0, 5, 18)  # past midnight: today's entry
    assert next_fetch("rss:https://x/f", at(12)) == at(12, 20)


@asynccontextmanager
async def region(
    load: Callable[[str], Any], **kw: Any
) -> AsyncGenerator[Callable[[str], EntityRef[SourceCmd]]]:
    entity = Entity(SOURCE, lambda e: source_entity(e, load, **kw))
    regions: list[ActorRef[Any]] = []

    def root(ctx: ActorContext[None]) -> Behavior[None]:
        regions.append(ctx.spawn(Sharding.init(entity), "sources"))
        return Behaviors.ignore

    system: ActorSystem[None] = ActorSystem(Behaviors.setup(root), "test")
    try:
        while not regions:
            await asyncio.sleep(0)
        yield lambda key: Sharding.entity_ref_for(regions[0], key)
    finally:
        system.terminate()
        await system.when_terminated()


async def get(ref: EntityRef[SourceCmd]) -> Values:
    from ohra import ask  # noqa: PLC0415

    return await ask(ref, Get, timeout=2)


def soon(key: str, now: datetime) -> datetime:
    return now + timedelta(seconds=0.05)


async def test_many_first_asks_wait_for_one_fetch() -> None:
    asked: list[str] = []

    async def load(key: str) -> dict[str, str]:
        asked.append(key)
        await asyncio.sleep(0.05)
        return {"天気": "晴れ"}

    async with region(load) as at:
        got = await asyncio.gather(*(get(at("jma:130000")) for _ in range(20)))
    assert all(g.values == {"天気": "晴れ"} for g in got) and asked == ["jma:130000"]
    assert 0 < got[0].refresh_in <= 24 * 3600


async def test_it_fetches_again_on_its_timer_and_keeps_values_through_a_failure() -> None:
    answers: list[dict[str, str] | Exception] = [
        {"ニュース": "一"},
        OSError("down"),
        {"ニュース": "二"},
    ]
    asked: list[int] = []

    async def load(key: str) -> dict[str, str]:
        asked.append(1)
        a = answers[min(len(asked), len(answers)) - 1]
        if isinstance(a, Exception):
            raise a
        return a

    retry = timedelta(seconds=0.05)
    async with region(load, schedule=soon, retry=retry) as at:
        assert (await get(at("rss:f"))).values == {"ニュース": "一"}
        while len(asked) < 2:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.01)
        failed = await get(at("rss:f"))
        assert failed.values == {"ニュース": "一"}  # the last values stay
        assert failed.refresh_in <= 0.05  # and the screen asks again when it retries
        while len(asked) < 3:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.01)
        assert (await get(at("rss:f"))).values == {"ニュース": "二"}


@pytest.mark.parametrize("how", ["raises", "hangs"])
async def test_a_failed_first_fetch_answers_empty(how: str) -> None:
    async def load(key: str) -> dict[str, str]:
        if how == "raises":
            raise OSError("down")
        await asyncio.sleep(10)
        return {"天気": "晴れ"}

    async with region(load, timeout=0.05) as at:
        assert (await get(at("jma:130000"))).values == {}


async def test_an_idle_source_stops_fetching() -> None:
    asked: list[int] = []

    async def load(key: str) -> dict[str, str]:
        asked.append(1)
        return {}

    async with region(load, schedule=soon, idle=timedelta(seconds=0.1)) as at:
        await get(at("rss:f"))
        await asyncio.sleep(0.4)
        n = len(asked)
        await asyncio.sleep(0.2)
        assert len(asked) == n <= 4  # nobody asked for a while: no more fetches


async def test_the_loader_reads_jma_and_feeds() -> None:
    async def jma(office: str) -> bytes:
        assert office == "130000"
        return SAMPLE

    async def feed(url: str) -> bytes:
        body = rss(datetime(2026, 12, 17, 2, tzinfo=UTC))
        return body if url == "https://93.184.216.34/f" else body + b" " * 2_000_000

    load = sources.loader(jma, feed, lambda: datetime(2026, 12, 17, 3, tzinfo=UTC))
    got = await load(sources.weather_key(13))
    assert list(got) == [weather.FORECAST]  # widgets read the forecast, nothing else
    assert json.loads(got[weather.FORECAST])["lead"]["words"] == "晴れ時々くもり"
    feed = json.loads((await load(sources.news_key("https://93.184.216.34/f")))["ニュース"])
    assert (feed["source"], feed["items"][0]["title"]) == ("T", "見出し1")
    with pytest.raises(ValueError, match="too large"):
        await load(sources.news_key("https://93.184.216.34/big"))
