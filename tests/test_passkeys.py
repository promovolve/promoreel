import asyncio
import json
import re
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any
from contextlib import asynccontextmanager

import pytest
import webauthn
from ohra import ActorContext, ActorSystem, AskTimeoutError, Behavior, Behaviors
from psycopg_pool import AsyncConnectionPool

from promoreel import accounts, passkeys
from promoreel.addresses import ADDRESS_ENTITY, CEREMONY_TTL_S, MAX_PER_ADDRESS
from promoreel.passkeys import (
    Ceremonies,
    CeremoniesFull,
    NewCredential,
    NotUserVerified,
    challenge_entity_type,
    real_webauthn,
)
from promoreel.runtime import Refs, start_entity
from webauthn.helpers import base64url_to_bytes


@asynccontextmanager
async def ceremonies(ttl_s: float = CEREMONY_TTL_S) -> AsyncGenerator[Ceremonies]:
    refs = Refs()

    def root(ctx: ActorContext[None]) -> Behavior[None]:
        refs.address = start_entity(ctx, ADDRESS_ENTITY)
        refs.challenge = start_entity(ctx, challenge_entity_type(refs.address, ttl_s))
        refs.ready.set()
        return Behaviors.ignore

    system: ActorSystem[None] = ActorSystem(Behaviors.setup(root), "test")
    try:
        await refs.ready.wait()
        yield Ceremonies(refs)
    finally:
        system.terminate()
        await system.when_terminated()


async def test_a_ceremony_is_taken_once() -> None:
    async with ceremonies() as c:
        tok = await c.put(b"\x00chal", {"kind": "login"}, "a")
        assert await c.take(tok) == (b"\x00chal", {"kind": "login"})
        with pytest.raises(KeyError):
            await c.take(tok)


async def test_a_ceremony_expires() -> None:
    async with ceremonies(ttl_s=0.2) as c:
        tok = await c.put(b"ch", {}, "a")
        await asyncio.sleep(0.4)
        with pytest.raises(KeyError):
            await c.take(tok)
        for _ in range(MAX_PER_ADDRESS):  # CeremonyClosed freed the address's slot
            await c.put(b"ch", {}, "a")


async def test_one_address_has_at_most_20_ceremonies() -> None:
    async with ceremonies() as c:
        first = await c.put(b"0", {}, "a")
        for _ in range(MAX_PER_ADDRESS - 1):
            await c.put(b"ch", {}, "a")
        with pytest.raises(CeremoniesFull):
            await c.put(b"ch", {}, "a")
        await c.put(b"ch", {}, "b")  # another address still begins
        await c.take(first)  # a finished one frees its slot
        await c.put(b"ch", {}, "a")


async def test_a_take_of_nothing_is_a_key_error() -> None:
    async with ceremonies() as c:
        for token in (None, "", 123, "never-opened"):
            with pytest.raises(KeyError):
                await c.take(token)


def test_real_webauthn_options() -> None:
    """What a browser gets from the real path: the RP is the origin's host, and a passkey is
    a discoverable credential, since sign-in asks for no email."""
    wa = real_webauthn("http://localhost:8140")
    challenge, options = passkeys.registration_options(
        wa, user_handle=b"h" * 16, email="a@example.com", display_name="A"
    )
    reg = json.loads(options)
    assert reg["rp"]["id"] == "localhost"
    assert reg["authenticatorSelection"]["residentKey"] == "required"
    assert reg["authenticatorSelection"]["userVerification"] == "required"
    assert re.fullmatch(r"[\w-]+", reg["challenge"])
    assert base64url_to_bytes(reg["challenge"]) == challenge
    challenge, options = passkeys.authentication_options(wa)
    auth = json.loads(options)
    assert auth["rpId"] == "localhost"
    assert auth["userVerification"] == "required"
    assert base64url_to_bytes(auth["challenge"]) == challenge


def test_real_webauthn_refuses_a_passkey_that_did_not_verify_the_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The flag is read from a response whose signature the library has checked."""
    unverified = SimpleNamespace(
        user_verified=False,
        credential_id=b"id",
        credential_public_key=b"key",
        sign_count=0,
        new_sign_count=1,
    )
    monkeypatch.setattr(webauthn, "verify_registration_response", lambda **_: unverified)
    monkeypatch.setattr(webauthn, "verify_authentication_response", lambda **_: unverified)
    wa = real_webauthn("http://localhost:8140")
    with pytest.raises(NotUserVerified):
        wa.verify_registration(b"c", "{}")
    with pytest.raises(NotUserVerified):
        wa.verify_authentication(b"c", "{}", b"key", 0)


async def test_credentials_round_trip(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        u = await accounts.make_operator(conn, "op@example.com")
        await passkeys.save_credential(conn, u.id, NewCredential(b"id", b"key", 0))
        assert await passkeys.find_credential(conn, b"id") == (u.id, b"key", 0)
        await passkeys.touch_credential(conn, b"id", 5)
        assert await passkeys.find_credential(conn, b"id") == (u.id, b"key", 5)
        assert await passkeys.find_credential(conn, b"nope") is None


async def test_a_timeout_on_put_is_full_and_on_take_is_a_key_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(*_: Any, **__: Any) -> Any:
        raise AskTimeoutError("no reply in time")

    async with ceremonies() as c:
        monkeypatch.setattr("promoreel.passkeys.ask", never)
        with pytest.raises(CeremoniesFull):
            await c.put(b"ch", {}, "a")
        with pytest.raises(KeyError):
            await c.take("some-token")
