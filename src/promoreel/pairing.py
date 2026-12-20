"""Pairing a screen. The screen asks for a code and shows it; someone signed in claims the code for
a slot; the screen, waiting with the code's secret, hears the claim at once and collects its token
(screens.pair). Each request is an entity keyed by its code, held in memory for its TTL: one lost
with its pod makes the screen ask for a new code."""

import hmac
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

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
    TimerScheduler,
    ask,
    remotable,
)

from promoreel.addresses import AddressCmd, PairAttempt, PairForgive, Take
from promoreel.screens import ALPHABET, CODE_LEN, PAIRING_TTL, hash_secret, normalize_code

if TYPE_CHECKING:
    from promoreel.runtime import Refs

MAX_REQUESTS = 10_000  # held at once; the least recently used are dropped
CODES = ("code", 20, 600.0)  # codes one address may ask for: kind, limit, window (s)
_ASK_S = 3.0
_CODE = re.compile(f"[{ALPHABET}]{{{CODE_LEN}}}")


@remotable
@dataclass(frozen=True)
class Opened:
    ok: bool  # False: the code is taken, draw another


@remotable
@dataclass(frozen=True)
class Open:
    secret_hash: str
    reply_to: ActorRef[Opened]


@remotable
@dataclass(frozen=True)
class Claimed:
    screen_id: str | None  # None: no such code (unknown, claimed or expired)


@remotable
@dataclass(frozen=True)
class Claim:
    slot_id: str
    name: str | None  # a new screen, or
    screen_id: str | None  # this screen, moved to the device
    venue_id: str | None  # the new screen's place
    reply_to: ActorRef[Claimed]


@remotable
@dataclass(frozen=True)
class Answer:
    slot_id: str | None  # None: gone (unknown, wrong secret or expired)
    screen_id: str = ""
    name: str | None = None  # None: an existing screen, moved
    venue_id: str | None = None  # the new screen's place


@remotable
@dataclass(frozen=True)
class Wait:
    secret_hash: str
    reply_to: ActorRef[Answer]


@dataclass(frozen=True)
class _Expired:
    pass


type PairingCmd = Open | Claim | Wait | _Expired

PAIRING = EntityTypeKey[PairingCmd]("ScreenPairing")
GONE = Answer(None)


def pairing_entity(entity: EntityContext[PairingCmd], ttl_s: float) -> Behavior[PairingCmd]:
    """One code: opened once, claimed once, its claim answered to its secret until ttl_s."""

    def setup(
        ctx: ActorContext[PairingCmd], timers: TimerScheduler[PairingCmd]
    ) -> Behavior[PairingCmd]:
        secret_hash: str | None = None
        claim: Answer | None = None
        waiter: ActorRef[Answer] | None = None  # one device waits; a newer wait replaces it

        def stop() -> Behavior[PairingCmd]:
            timers.cancel("expiry")
            entity.shard.tell(Passivate(ctx.self))
            return Behaviors.same

        def on_message(msg: PairingCmd) -> Behavior[PairingCmd]:
            nonlocal secret_hash, claim, waiter
            match msg:
                case Open(h, reply_to):
                    reply_to.tell(Opened(secret_hash is None))
                    if secret_hash is None:
                        secret_hash = h
                        timers.start_single_timer("expiry", _Expired(), ttl_s)
                case Claim(slot, name, screen, venue, reply_to):
                    if claim is not None and (claim.slot_id, claim.name) == (slot, name):
                        if screen in (None, claim.screen_id):  # the same again: a double click
                            reply_to.tell(Claimed(claim.screen_id))
                            return Behaviors.same
                    if secret_hash is None or claim is not None:
                        reply_to.tell(Claimed(None))
                        return stop() if secret_hash is None else Behaviors.same
                    claim = Answer(slot, screen or str(uuid4()), name, venue)
                    reply_to.tell(Claimed(claim.screen_id))
                    if waiter is not None:
                        waiter.tell(claim)
                        waiter = None
                case Wait(h, reply_to):
                    if secret_hash is None or not hmac.compare_digest(h, secret_hash):
                        reply_to.tell(GONE)
                        return stop() if secret_hash is None else Behaviors.same
                    if claim is not None:
                        reply_to.tell(claim)
                    else:
                        waiter = reply_to
                case _Expired():
                    if waiter is not None:
                        waiter.tell(GONE)
                    return stop()
            return Behaviors.same

        return Behaviors.receive_message(on_message)

    return Behaviors.setup(lambda ctx: Behaviors.with_timers(lambda t: setup(ctx, t)))


def pairing_entity_type(ttl_s: float = PAIRING_TTL.total_seconds()) -> Entity[PairingCmd]:
    return Entity(PAIRING, lambda e: pairing_entity(e, ttl_s)).with_settings(
        ClusterShardingSettings().with_passivation_strategy(
            PassivationStrategySettings.defaults.with_idle_entity_passivation(ttl_s + 30)
            .with_active_entity_limit(MAX_REQUESTS)
            .with_least_recently_used_replacement()
        )
    )


@dataclass(frozen=True)
class Claimant:
    """What a waiting screen hears: who claimed its code."""

    slot_id: UUID
    screen_id: UUID
    name: str | None  # None: an existing screen, moved to this device
    venue_id: UUID | None = None  # a new screen's place


class TooMany(Exception):  # noqa: N818
    """Too many wrong codes from this address or this user lately."""


class Gone(Exception):  # noqa: N818
    """The code is unknown, expired, or not this secret's: the screen asks for a new one."""


class Pairings:
    """Pairing requests, each a sharded entity keyed by its code. Asks raise TimeoutError."""

    def __init__(self, refs: "Refs") -> None:
        self._refs = refs

    async def admit(self, addr: str) -> bool:
        """Whether `addr` may ask for one more code: CODES of them at most."""
        return (await ask(self._refs.address(addr), lambda r: Take(*CODES, r), timeout=_ASK_S)).ok

    async def open(self) -> tuple[str, str]:
        """A new code, as XXXX-XXXX, and its secret, which only the asking screen holds."""
        secret = secrets.token_urlsafe(32)
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
            got = await ask(
                self._refs.pairing(code),
                lambda r: Open(hash_secret(secret), r),
                timeout=_ASK_S,
            )
            if got.ok:
                return f"{code[:4]}-{code[4:]}", secret

    async def claim(
        self,
        code: str,
        slot_id: UUID,
        *who: str,
        name: str | None = None,
        screen_id: UUID | None = None,
        venue_id: UUID | None = None,
    ) -> UUID | None:
        """The screen id the code's device will pair as, or None for no such code. Raises TooMany
        once any of `who` (the address, the user) has typed FAILURES wrong codes lately
        (addresses.py); what a refused claim counted is taken back."""
        # each counter and the failure it counted, forgiven on success
        counted: list[tuple[ActorRef[AddressCmd], float]] = []
        for key in who:
            counter = self._refs.address(key)
            at = (await ask(counter, PairAttempt, timeout=_ASK_S)).at
            if at is None:
                for other, t in counted:
                    other.tell(PairForgive(t))
                raise TooMany
            counted.append((counter, at))
        if not _CODE.fullmatch(code := normalize_code(code)):
            return None
        got = await ask(
            self._refs.pairing(code),
            lambda r: Claim(
                str(slot_id),
                name,
                str(screen_id) if screen_id else None,
                str(venue_id) if venue_id else None,
                r,
            ),
            timeout=_ASK_S,
        )
        if got.screen_id is None:
            return None
        for counter, at in counted:
            counter.tell(PairForgive(at))
        return UUID(got.screen_id)

    async def wait(self, code: str, secret: str, timeout: float) -> Claimant | None:
        """The claim, as soon as there is one; None if there is none within `timeout`."""
        if not _CODE.fullmatch(code := normalize_code(code)):
            raise Gone
        try:
            got = await ask(
                self._refs.pairing(code),
                lambda r: Wait(hash_secret(secret), r),
                timeout=timeout,
            )
        except TimeoutError:
            return None
        if got.slot_id is None:
            raise Gone
        venue = UUID(got.venue_id) if got.venue_id else None
        return Claimant(UUID(got.slot_id), UUID(got.screen_id), got.name, venue)
