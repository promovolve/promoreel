import asyncio
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from ohra import ActorContext, ActorSystem, Behavior, Behaviors

from promoreel.pairing import Gone, Pairings, TooMany, pairing_entity_type
from promoreel.addresses import ADDRESS_ENTITY
from promoreel.runtime import Refs, start_entity


@asynccontextmanager
async def pairings(ttl_s: float = 900.0) -> AsyncGenerator[Pairings]:
    refs = Refs()

    def root(ctx: ActorContext[None]) -> Behavior[None]:
        refs.address = start_entity(ctx, ADDRESS_ENTITY)
        refs.pairing = start_entity(ctx, pairing_entity_type(ttl_s))
        refs.ready.set()
        return Behaviors.ignore

    system: ActorSystem[None] = ActorSystem(Behaviors.setup(root), "test")
    try:
        await refs.ready.wait()
        yield Pairings(refs)
    finally:
        system.terminate()
        await system.when_terminated()


async def test_a_waiting_screen_hears_its_claim_at_once() -> None:
    async with pairings() as p:
        code, secret = await p.open()
        assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code)
        waiting = asyncio.create_task(p.wait(code, secret, 5))
        await asyncio.sleep(0.05)
        slot = uuid4()
        screen = await p.claim(code.lower(), slot, "a", name="Till")  # typed as people type it
        assert screen
        claim = await waiting
        assert claim and (claim.slot_id, claim.screen_id, claim.name) == (slot, screen, "Till")
        # asked again, say after a lost answer, it is the same screen
        assert await p.wait(code, secret, 1) == claim


async def test_a_claim_carries_its_place() -> None:
    async with pairings() as p:
        code, secret = await p.open()
        waiting = asyncio.create_task(p.wait(code, secret, 5))
        await asyncio.sleep(0.05)
        place = uuid4()
        assert await p.claim(code, uuid4(), "a", name="入口", venue_id=place)
        claim = await waiting
        assert claim and claim.venue_id == place


async def test_unclaimed_waits_time_out_and_a_code_claims_once() -> None:
    async with pairings() as p:
        code, secret = await p.open()
        assert await p.wait(code, secret, 0.1) is None  # still waiting
        screen = uuid4()
        assert await p.claim(code, uuid4(), "a", screen_id=screen) == screen  # to this device
        assert await p.claim(code, uuid4(), "a", name="Again") is None


async def test_a_wrong_secret_or_unknown_code_is_gone() -> None:
    async with pairings() as p:
        code, secret = await p.open()
        with pytest.raises(Gone):
            await p.wait(code, "nope", 1)
        with pytest.raises(Gone):
            await p.wait("AAAA-AAAA", secret, 1)
        assert await p.claim("AAAA-AAAA", uuid4(), "a", name="Till") is None
        assert await p.claim("not a code at all", uuid4(), "a", name="Till") is None
        assert await p.wait(code, secret, 0.1) is None  # the wrong secret harmed nothing


async def test_an_expired_code_is_gone_to_its_waiting_screen_and_claims_nothing() -> None:
    async with pairings(ttl_s=0.2) as p:
        code, secret = await p.open()
        with pytest.raises(Gone):
            await p.wait(code, secret, 5)
        assert await p.claim(code, uuid4(), "a", name="Till") is None


def typed(code: str, how: str) -> str:
    """The code as a person might type it."""
    if how == "lower":
        return code.lower().replace("-", "")
    if how == "full-width":  # a Japanese IME: ＡＢＣＤ－ＥＦＧＨ
        return "".join("－" if ch == "-" else chr(ord(ch) + 0xFEE0) for ch in code)
    return f" {code.lower()} "


async def test_codes_as_people_type_them() -> None:
    async with pairings() as p:
        for how in ("lower", "full-width", "spaced"):
            code, _ = await p.open()
            assert await p.claim(typed(code, how), uuid4(), "a", name=how)


async def test_five_wrong_codes_block_an_address() -> None:
    async with pairings() as p:
        for _ in range(5):
            assert await p.claim("AAAA-AAAA", uuid4(), "a", name="Till") is None
        with pytest.raises(TooMany):
            await p.claim("AAAA-AAAA", uuid4(), "a", name="Till")
        code, _ = await p.open()
        assert await p.claim(code, uuid4(), "b", name="Till")  # another address is not blocked


async def test_the_same_claim_again_is_the_same_screen() -> None:
    async with pairings() as p:  # a double-clicked Save
        code, _ = await p.open()
        slot = uuid4()
        screen = await p.claim(code, slot, "a", name="Till")
        assert screen and await p.claim(code, slot, "a", name="Till") == screen
        assert await p.claim(code, slot, "a", name="Door") is None
        assert await p.claim(code, uuid4(), "a", name="Till") is None


async def test_wrong_codes_count_per_user_too() -> None:
    async with pairings() as p:
        for n in range(5):  # one user, a new address each time
            assert await p.claim("AAAA-AAAA", uuid4(), f"a{n}", "user:u", name="Till") is None
        code, _ = await p.open()
        with pytest.raises(TooMany):
            await p.claim(code, uuid4(), "a9", "user:u", name="Till")
        with pytest.raises(TooMany):  # refused for the user: not counted against the address
            await p.claim(code, uuid4(), "a0", "user:u", name="Till")
        for _ in range(3):  # another user there: the address has 1 of its 5, then 4
            assert await p.claim("AAAA-AAAA", uuid4(), "a0", "user:v", name="Till") is None
        for _ in range(3):  # a right code forgives both: neither fills up
            code, _ = await p.open()
            assert await p.claim(code, uuid4(), "a0", "user:v", name="Till")
