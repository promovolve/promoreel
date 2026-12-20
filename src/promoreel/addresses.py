"""What Promoreel remembers per client address, one entity each: the failed screen pairings of the
last WINDOW_S, the passkey ceremonies still open, and what it took lately of each limited kind."""

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from ohra import (
    ActorRef,
    Behavior,
    Behaviors,
    ClusterShardingSettings,
    Entity,
    EntityContext,
    EntityTypeKey,
    PassivationStrategySettings,
    remotable,
)

FAILURES = 5
WINDOW_S = 600.0
MAX_ADDRESSES = 10_000  # addresses remembered at once; the least recently used are forgotten
MAX_PER_ADDRESS = 20  # passkey ceremonies one address may have open
CEREMONY_TTL_S = 300.0


@remotable
@dataclass(frozen=True)
class PairAttempted:
    at: float | None  # None: the address is blocked


@remotable
@dataclass(frozen=True)
class PairAttempt:
    """Counts a failure and answers its time, for `PairForgive`, unless FAILURES are already
    counted. Counting before the pairing runs keeps parallel attempts from all passing."""

    reply_to: ActorRef[PairAttempted]


@remotable
@dataclass(frozen=True)
class PairForgive:
    """Takes back the failure counted at `at`: the attempt succeeded."""

    at: float


@remotable
@dataclass(frozen=True)
class CeremonyAdmitted:
    ok: bool


@remotable
@dataclass(frozen=True)
class CeremonyAdmit:
    reply_to: ActorRef[CeremonyAdmitted]


@remotable
@dataclass(frozen=True)
class CeremonyClosed:
    pass


@remotable
@dataclass(frozen=True)
class Taken:
    ok: bool


@remotable
@dataclass(frozen=True)
class Take:
    """Counts one of `kind` and answers ok, unless `limit` are counted in the last `window_s`
    (at most WINDOW_S: an idle entity forgets after that)."""

    kind: str
    limit: int
    window_s: float
    reply_to: ActorRef[Taken]


type AddressCmd = PairAttempt | PairForgive | CeremonyAdmit | CeremonyClosed | Take

ADDRESS = EntityTypeKey[AddressCmd]("ClientAddress")


def address_entity(
    entity: EntityContext[AddressCmd], clock: Callable[[], float] = time.monotonic
) -> Behavior[AddressCmd]:
    failed: deque[float] = deque()  # times, oldest first, at most FAILURES
    open_until: deque[float] = deque()  # expiry times of open ceremonies, earliest first
    taken: dict[str, deque[float]] = {}  # per kind: times, oldest first, at most its limit

    def on_message(msg: AddressCmd) -> Behavior[AddressCmd]:
        now = clock()
        match msg:
            case PairAttempt(reply_to):
                while failed and failed[0] <= now - WINDOW_S:
                    failed.popleft()
                if len(failed) >= FAILURES:
                    reply_to.tell(PairAttempted(None))
                else:
                    failed.append(now)
                    reply_to.tell(PairAttempted(now))
            case PairForgive(at):
                if at in failed:
                    failed.remove(at)
            case CeremonyAdmit(reply_to):
                while open_until and open_until[0] <= now:
                    open_until.popleft()
                ok = len(open_until) < MAX_PER_ADDRESS
                if ok:
                    open_until.append(now + CEREMONY_TTL_S)
                reply_to.tell(CeremonyAdmitted(ok))
            case CeremonyClosed():
                if open_until:
                    open_until.popleft()
            case Take(kind, limit, window_s, reply_to):
                times = taken.setdefault(kind, deque())
                while times and times[0] <= now - window_s:
                    times.popleft()
                ok = len(times) < limit
                if ok:
                    times.append(now)
                reply_to.tell(Taken(ok))
        return Behaviors.same

    return Behaviors.receive_message(on_message)


ADDRESS_ENTITY = Entity(ADDRESS, address_entity).with_settings(
    ClusterShardingSettings().with_passivation_strategy(
        PassivationStrategySettings.defaults.with_idle_entity_passivation(WINDOW_S)
        .with_active_entity_limit(MAX_ADDRESSES)
        .with_least_recently_used_replacement()
    )
)


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"
