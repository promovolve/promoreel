"""Values from outside Promoreel for widgets: JMA's forecast per office and a feed's headlines
per address. One sharded entity per source, cluster-wide: it fetches on its own timer and
answers from what it holds, so a screen's request never fetches, and each source is fetched once
however many pods and screens ask. Nobody asking for IDLE, it stops; its next ask starts it again
with a fresh fetch."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ohra import (
    ActorContext,
    ActorRef,
    Behavior,
    Behaviors,
    ClusterShardingSettings,
    Entity,
    EntityContext,
    EntityTypeKey,
    Passivate,
    PassivationStrategySettings,
    Success,
    TimerScheduler,
    Try,
    ask,
    remotable,
)

from promoreel import news, weather

IDLE = timedelta(hours=2)
RETRY = timedelta(minutes=5)  # after a failed fetch
NEWS_EVERY = timedelta(minutes=20)
# JMA reports at 5, 11 and 17 o'clock; just past midnight, today's forecast is the next one
JMA_AT = ((0, 5), (5, 10), (11, 10), (17, 10))
TIMEOUT_S = 6.0  # one fetch, at most
MAX_SOURCES = 5_000

Load = Callable[[str], Awaitable[dict[str, str]]]  # a key's values; raises when it can't


@remotable
@dataclass(frozen=True)
class Values:
    values: dict[str, str]  # {} until a first fetch succeeds
    refresh_in: float  # seconds until the entity fetches again: the screen asks after that


@remotable
@dataclass(frozen=True)
class Get:
    reply_to: ActorRef[Values]


@dataclass(frozen=True)
class _Loaded:
    values: dict[str, str] | None  # None: the fetch failed


@dataclass(frozen=True)
class _Fetch:
    pass


type SourceCmd = Get | _Loaded | _Fetch

SOURCE = EntityTypeKey[SourceCmd]("OutsideSource")


def weather_key(prefecture: int) -> str:
    return f"jma:{weather.office(prefecture)}"


def news_key(url: str) -> str:
    return f"rss:{url}"


def next_fetch(key: str, now: datetime) -> datetime:
    """When the source is fetched next: after JMA's next report, or a feed's next 20 minutes."""
    if not key.startswith("jma:"):
        return now + NEWS_EVERY
    local = now.astimezone(weather.JST)
    for h, m in JMA_AT:
        if (t := local.replace(hour=h, minute=m, second=0, microsecond=0)) > local:
            return t
    h, m = JMA_AT[0]
    return (local + timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)


def source_entity(
    entity: EntityContext[SourceCmd],
    load: Load,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    timeout: float = TIMEOUT_S,
    schedule: Callable[[str, datetime], datetime] = next_fetch,
    retry: timedelta = RETRY,
    idle: timedelta = IDLE,
) -> Behavior[SourceCmd]:
    key = entity.entity_id

    def setup(
        ctx: ActorContext[SourceCmd], timers: TimerScheduler[SourceCmd]
    ) -> Behavior[SourceCmd]:
        values: dict[str, str] | None = None
        waiting: (
            list[ActorRef[Values]] | None
        ) = []  # asked before the first fetch ended; None after
        asked = due = now()

        def fetch() -> None:
            def adapt(r: Try[dict[str, str]]) -> SourceCmd:
                return _Loaded(r.value if isinstance(r, Success) else None)

            ctx.pipe_to_self(asyncio.wait_for(load(key), timeout), adapt)

        def answer(to: ActorRef[Values]) -> None:
            to.tell(Values(values or {}, max((due - now()).total_seconds(), 0.0)))

        def on_message(msg: SourceCmd) -> Behavior[SourceCmd]:
            nonlocal values, waiting, asked, due
            match msg:
                case Get(reply_to):
                    asked = now()
                    if waiting is not None:
                        waiting.append(reply_to)
                    else:
                        answer(reply_to)
                case _Loaded(got):
                    values = got if got is not None else values
                    at = now()
                    due = schedule(key, at) if got is not None else at + retry
                    timers.start_single_timer("fetch", _Fetch(), (due - at).total_seconds())
                    for w in waiting or ():
                        answer(w)
                    waiting = None
                case _Fetch():
                    if now() - asked > idle:  # nobody has asked lately: stop until one does
                        entity.shard.tell(Passivate(ctx.self))
                    else:
                        fetch()
            return Behaviors.same

        fetch()
        return Behaviors.receive_message(on_message)

    return Behaviors.setup(lambda ctx: Behaviors.with_timers(lambda t: setup(ctx, t)))


def loader(
    weather_fetch: weather.Fetch, news_fetch: news.Fetch, now: Callable[[], datetime]
) -> Load:
    """Fetches and reads a source by its key: JMA's forecast for an office, a feed's headlines
    (a body over news.LIMIT fails)."""

    async def load(key: str) -> dict[str, str]:
        kind, _, rest = key.partition(":")
        if kind == "jma":
            body, day = await weather_fetch(rest), now().astimezone(weather.JST).date()
            f = weather.forecast(body, day)
            return {weather.FORECAST: json.dumps(f, ensure_ascii=False)} if f else {}
        body = await news_fetch(rest)
        if len(body) > news.LIMIT:
            raise ValueError("too large")
        feed = news.parse(body, now())
        return {"ニュース": json.dumps(feed, ensure_ascii=False)} if feed else {}

    return load


def source_entity_type(load: Load, now: Callable[[], datetime]) -> Entity[SourceCmd]:
    return Entity(SOURCE, lambda e: source_entity(e, load, now)).with_settings(
        ClusterShardingSettings().with_passivation_strategy(
            PassivationStrategySettings.defaults.with_idle_entity_passivation(
                IDLE.total_seconds() + 600
            )
            .with_active_entity_limit(MAX_SOURCES)
            .with_least_recently_used_replacement()
        )
    )


class Sources:
    """Asks a source entity for its values; an ask that times out answers {} and asks again
    after RETRY."""

    def __init__(self, ref: Callable[[], Callable[[str], ActorRef[SourceCmd]]]) -> None:
        self._ref = ref

    async def get(self, key: str) -> Values:
        try:
            return await ask(self._ref()(key), Get, timeout=TIMEOUT_S + 1)
        except TimeoutError:
            return Values({}, RETRY.total_seconds())
