import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

from ohra import (
    ActorContext,
    ActorRef,
    ActorSystem,
    Behavior,
    Behaviors,
    Entity,
    EntityRef,
    Sharding,
    ask,
)

from promoreel.addresses import (
    ADDRESS,
    CEREMONY_TTL_S,
    FAILURES,
    MAX_PER_ADDRESS,
    WINDOW_S,
    AddressCmd,
    CeremonyAdmit,
    CeremonyClosed,
    PairAttempt,
    PairForgive,
    Take,
    address_entity,
)


@asynccontextmanager
async def addresses(now: list[float]) -> AsyncGenerator[Callable[[str], EntityRef[AddressCmd]]]:
    """A one-process region of address entities on a clock the test sets."""
    entity = Entity(ADDRESS, lambda e: address_entity(e, clock=lambda: now[0]))
    regions: list[ActorRef[Any]] = []

    def root(ctx: ActorContext[None]) -> Behavior[None]:
        regions.append(ctx.spawn(Sharding.init(entity), "addresses"))
        return Behaviors.ignore

    system: ActorSystem[None] = ActorSystem(Behaviors.setup(root), "test")
    try:
        while not regions:
            await asyncio.sleep(0)
        yield lambda addr: Sharding.entity_ref_for(regions[0], addr)
    finally:
        system.terminate()
        await system.when_terminated()


async def attempt(ref: EntityRef[AddressCmd]) -> float | None:
    return (await ask(ref, PairAttempt, timeout=3)).at


async def test_five_failures_block_the_sixth_for_ten_minutes() -> None:
    now = [0.0]
    async with addresses(now) as at:
        for _ in range(FAILURES):
            assert await attempt(at("a")) is not None
        assert await attempt(at("a")) is None
        assert await attempt(at("b")) is not None
        now[0] = WINDOW_S + 1
        assert await attempt(at("a")) is not None


async def test_a_forgiven_failure_does_not_count() -> None:
    now = [0.0]
    async with addresses(now) as at:
        times: list[float | None] = []
        for i in range(FAILURES):
            now[0] = float(i)
            times.append(await attempt(at("a")))
        assert isinstance(times[2], float)
        at("a").tell(PairForgive(times[2]))
        assert await attempt(at("a")) is not None


async def test_parallel_attempts_are_all_counted() -> None:
    async with addresses([0.0]) as at:
        got = await asyncio.gather(*(attempt(at("a")) for _ in range(FAILURES + 1)))
        assert sum(g is not None for g in got) == FAILURES
        assert sum(g is None for g in got) == 1


async def test_an_address_admits_twenty_ceremonies_until_one_closes_or_expires() -> None:
    now = [0.0]

    async def admit(addr: str) -> bool:
        return (await ask(at(addr), CeremonyAdmit, timeout=3)).ok

    async with addresses(now) as at:
        for _ in range(MAX_PER_ADDRESS):
            assert await admit("a")
        assert not await admit("a")
        assert await admit("b")
        at("a").tell(CeremonyClosed())
        assert await admit("a")
        assert not await admit("a")
        now[0] += CEREMONY_TTL_S + 1
        assert await admit("a")


async def test_take_admits_up_to_the_limit_per_kind() -> None:
    now = [0.0]

    async def take(kind: str) -> bool:
        return (await ask(at("a"), lambda r: Take(kind, 30, 600.0, r), timeout=3)).ok

    async with addresses(now) as at:
        for _ in range(30):
            assert await take("answer")
        assert not await take("answer")
        assert await take("code")
        now[0] = 600.0
        assert await take("answer")


def test_the_address_entities_are_capped_at_max_addresses() -> None:
    from promoreel.addresses import ADDRESS_ENTITY, MAX_ADDRESSES

    strategy = ADDRESS_ENTITY.effective_settings.passivation_strategy
    assert getattr(strategy, "limit", None) == MAX_ADDRESSES
