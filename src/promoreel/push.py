"""Pushing to screens, and to advertisers' open searches (at the end). `book` and `cancel`
NOTIFY the slot, and an owner's member claim NOTIFYs the scan, inside their transaction, so
Postgres delivers it only if they commit; `listen` hears both, run by the listener singleton."""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import inf
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg
from ohra import (
    ActorContext,
    ActorRef,
    Behavior,
    Behaviors,
    ClusterShardingSettings,
    Entity,
    EntityContext,
    EntityTypeKey,
    Find,
    Listing,
    PassivationStrategySettings,
    PostStop,
    Receptionist,
    Register,
    ServiceKey,
    Signal,
    TimerScheduler,
    Topic,
    remotable,
)

if TYPE_CHECKING:  # writer -> plays -> dayparts -> bookings imports this module
    from promoreel.writer import WriteMsg

log = logging.getLogger(__name__)

CHANNEL = "promoreel_slot"
SCAN_CHANNEL = "promoreel_scan"  # payload: {"slot": …, "screen": …, "booking": …, "age": seconds}
VENUES_CHANNEL = "promoreel_venues"  # no payload; sent by migration 0079's triggers


@dataclass(frozen=True)
class Scanned:
    """A member's scan of a screen: that screen alone shows the booking's reply."""

    slot_id: UUID
    screen_id: UUID
    booking_id: UUID
    age: float  # seconds from the scan to its claim: the screen shows the reply only in that play


def _scanned(payload: str) -> Scanned | None:
    try:
        d = json.loads(payload)
        age = d["age"]
        if isinstance(age, bool) or not isinstance(age, int | float) or age < 0:
            return None
        return Scanned(UUID(d["slot"]), UUID(d["screen"]), UUID(d["booking"]), float(age))
    except Exception:  # any bad payload (a number for an id, deep nesting) is skipped, never fatal
        return None


async def listen(
    url: str,
    on_slot: Callable[[UUID | None], None],
    on_scan: Callable[[Scanned], None],
    on_venues: Callable[[], None] = lambda: None,
    *,
    retry_s: float = 1.0,
) -> None:
    """Until cancelled: `on_slot(None)` and `on_venues()` on every (re)connect, since a change may
    have been missed while away, then `on_slot(slot)`, `on_scan(scanned)` or `on_venues()` per
    notification; a bad payload is skipped. Scans missed while away are not replayed. Reconnects
    when the connection drops."""
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(f"listen {CHANNEL}")
                await conn.execute(f"listen {SCAN_CHANNEL}")
                await conn.execute(f"listen {VENUES_CHANNEL}")
                on_slot(None)
                on_venues()
                async for n in conn.notifies():
                    if n.channel == VENUES_CHANNEL:
                        on_venues()
                        continue
                    if n.channel == SCAN_CHANNEL:
                        if scanned := _scanned(n.payload):
                            on_scan(scanned)
                        continue
                    try:
                        slot = UUID(n.payload)
                    except ValueError:
                        continue
                    on_slot(slot)
        except psycopg.OperationalError:
            await asyncio.sleep(retry_s)
        except Exception:  # anything else is a bug: say so, and keep the screens updated
            log.exception("listen: reconnecting after an error")
            await asyncio.sleep(retry_s)


# Each pod's screen holder keeps its own screens' open event streams; each slot is a sharded
# entity that knows which holders watch it and pushes to them. They hold no booking data;
# Postgres is the truth.

type Send = Callable[[str], None]

CHANGED = "event: changed\ndata: {}\n\n"


def scanned_event(booking_id: UUID, age: float) -> str:
    return f"event: scanned\ndata: {json.dumps({'booking': str(booking_id), 'age': age})}\n\n"


@dataclass(frozen=True)
class Subscribe:
    slot_id: UUID
    screen_id: UUID
    send: Send


@dataclass(frozen=True)
class Unsubscribe:
    slot_id: UUID
    screen_id: UUID
    send: Send


@remotable
@dataclass(frozen=True)
class SlotWatch:
    """A holder has streams of the slot: at its first one, then every beat."""

    slot: str
    holder: ActorRef["HolderMsg"]


@remotable
@dataclass(frozen=True)
class SlotUnwatch:
    slot: str
    holder: ActorRef["HolderMsg"]


@remotable
@dataclass(frozen=True)
class SlotChanged:
    pass


@remotable
@dataclass(frozen=True)
class SlotScanned:
    screen: str
    booking: str
    age: float


@remotable
@dataclass(frozen=True)
class SlotNew:
    """The slot's entity didn't know the holder: it may have missed changes, so refresh."""

    slot: str


@remotable
@dataclass(frozen=True)
class SlotPush:
    slot: str
    screen: str | None  # None: every screen of the slot
    event: str


@remotable
@dataclass(frozen=True)
class HoldersChanged:
    """Any slot may have changed (the listener reconnected): refresh every stream."""


@dataclass(frozen=True)
class _Push:
    pass


@dataclass(frozen=True)
class _Beat:
    pass


type SlotCmd = SlotWatch | SlotUnwatch | SlotChanged | SlotScanned | _Push
type HolderMsg = Subscribe | Unsubscribe | SlotNew | SlotPush | HoldersChanged | _Beat
type SlotMsg = Subscribe | Unsubscribe | WriteMsg  # what the root takes

HOLDERS = ServiceKey[HolderMsg]("screen-holders")
SLOT = EntityTypeKey[SlotCmd]("Slot")


def slot_entity(
    entity: EntityContext[SlotCmd], ttl_s: float = 15.0, coalesce_s: float = 1.0
) -> Behavior[SlotCmd]:
    """Pushes to the holders watching the slot; drops those silent for ttl_s; at most one
    `changed` per coalesce_s, the last one trailing."""
    slot = entity.entity_id

    def start(timers: TimerScheduler[SlotCmd]) -> Behavior[SlotCmd]:
        seen: dict[ActorRef[HolderMsg], float] = {}
        pushed = -inf

        def push(msg: SlotPush) -> None:
            for holder in seen:
                holder.tell(msg)

        def on_message(msg: SlotCmd) -> Behavior[SlotCmd]:
            nonlocal pushed
            now = time.monotonic()
            for holder in [h for h, at in seen.items() if at <= now - ttl_s]:
                del seen[holder]
            match msg:
                case SlotWatch(_, holder):
                    if holder not in seen:
                        holder.tell(SlotNew(slot))
                    seen[holder] = now
                case SlotUnwatch(_, holder):
                    seen.pop(holder, None)
                case SlotChanged() if now - pushed < coalesce_s:
                    if not timers.is_timer_active("push"):
                        timers.start_single_timer("push", _Push(), pushed + coalesce_s - now)
                case SlotChanged() | _Push():
                    pushed = now
                    push(SlotPush(slot, None, CHANGED))
                case SlotScanned(screen, booking, age):
                    push(SlotPush(slot, screen, scanned_event(UUID(booking), age)))
            return Behaviors.same

        return Behaviors.receive_message(on_message)

    return Behaviors.with_timers(start)


def slot_entity_type(
    ttl_s: float = 15.0, coalesce_s: float = 1.0, idle_s: float = 30.0
) -> Entity[SlotCmd]:
    return Entity(SLOT, lambda e: slot_entity(e, ttl_s, coalesce_s)).with_settings(
        ClusterShardingSettings().with_passivation_strategy(
            PassivationStrategySettings.defaults.with_idle_entity_passivation(idle_s)
        )
    )


def holder(slot: Callable[[str], ActorRef[SlotCmd]], beat_s: float = 5.0) -> Behavior[HolderMsg]:
    """This pod's streams, slot -> screen -> sends. Watches each slot it has streams of."""

    def start(
        ctx: ActorContext[HolderMsg], timers: TimerScheduler[HolderMsg]
    ) -> Behavior[HolderMsg]:
        Receptionist(ctx.system).ref.tell(Register(HOLDERS, ctx.self))
        timers.start_timer_with_fixed_delay("beat", _Beat(), beat_s)
        streams: dict[str, dict[str, set[Send]]] = {}

        def send(screens: Iterable[set[Send]], event: str) -> None:
            for sends in screens:
                for s in sends:
                    s(event)

        def on_message(msg: HolderMsg) -> Behavior[HolderMsg]:
            match msg:
                case Subscribe(slot_id, screen_id, s):
                    key = str(slot_id)
                    if key not in streams:
                        slot(key).tell(SlotWatch(key, ctx.self))
                    streams.setdefault(key, {}).setdefault(str(screen_id), set()).add(s)
                case Unsubscribe(slot_id, screen_id, s):
                    key = str(slot_id)
                    screens = streams.get(key, {})
                    sends = screens.get(str(screen_id), set())
                    sends.discard(s)
                    if not sends:
                        screens.pop(str(screen_id), None)
                    if not screens and streams.pop(key, None) is not None:
                        slot(key).tell(SlotUnwatch(key, ctx.self))
                case SlotPush(key, screen, event):
                    screens = streams.get(key, {})
                    send(
                        screens.values() if screen is None else [screens.get(screen, set())], event
                    )
                case SlotNew(key):
                    send(streams.get(key, {}).values(), CHANGED)
                case HoldersChanged():
                    for screens in streams.values():
                        send(screens.values(), CHANGED)
                case _Beat():
                    for key in streams:
                        slot(key).tell(SlotWatch(key, ctx.self))
            return Behaviors.same

        return Behaviors.receive_message(on_message)

    return Behaviors.setup(lambda ctx: Behaviors.with_timers(lambda t: start(ctx, t)))


# Advertisers' open searches. The listener publishes to a topic, which has an actor on every pod;
# each pod's `open_searches` hears it and tells its pages, which fetch their list again.


@remotable
@dataclass(frozen=True)
class VenuesChanged:
    """What a search lists may have changed. It says no more: whoever hears it reads the database.
    A pod just started may miss one; the topic keeps none."""


@dataclass(frozen=True)
class Watch:
    """A page's stream opens (`on`) or closes."""

    send: Send
    on: bool


type SearchMsg = VenuesChanged | Watch | _Push


def open_searches(
    venues: ActorRef[Topic.Command[VenuesChanged]], coalesce_s: float = 1.0
) -> Behavior[SearchMsg]:
    """This pod's open searches: at most one `changed` per coalesce_s, the last one trailing.

    ponytail: any change anywhere makes every open search ask again; when that is too many
    queries, answer them from a copy in memory, refreshed by this topic."""

    def start(
        ctx: ActorContext[SearchMsg], timers: TimerScheduler[SearchMsg]
    ) -> Behavior[SearchMsg]:
        venues.tell(Topic.Subscribe(ctx.self))
        sends: set[Send] = set()
        pushed = -inf

        def on_message(msg: SearchMsg) -> Behavior[SearchMsg]:
            nonlocal pushed
            now = time.monotonic()
            match msg:
                case Watch(send, on):
                    (sends.add if on else sends.discard)(send)
                case VenuesChanged() if now - pushed < coalesce_s:
                    if not timers.is_timer_active("push"):
                        timers.start_single_timer("push", _Push(), pushed + coalesce_s - now)
                case VenuesChanged() | _Push():
                    pushed = now
                    for send in sends:
                        send(CHANGED)
            return Behaviors.same

        return Behaviors.receive_message(on_message)

    return Behaviors.setup(lambda ctx: Behaviors.with_timers(lambda t: start(ctx, t)))


def listener(
    url: str,
    slot: Callable[[str], ActorRef[SlotCmd]],
    venues: ActorRef[Topic.Command[VenuesChanged]],
    retry_s: float = 1.0,
) -> Behavior[Any]:
    """Runs `listen` until stopped: a slot's change and a scan go to its entity, the venues' to
    their topic; a (re)connect
    refreshes every holder, since entities that aren't running can't be told."""

    def start(ctx: ActorContext[Any]) -> Behavior[Any]:
        receptionist = Receptionist(ctx.system).ref

        def on_slot(slot_id: UUID | None) -> None:
            if slot_id is None:
                receptionist.tell(Find(HOLDERS, ctx.self))
            else:
                slot(str(slot_id)).tell(SlotChanged())

        def on_scan(s: Scanned) -> None:
            slot(str(s.slot_id)).tell(SlotScanned(str(s.screen_id), str(s.booking_id), s.age))

        def on_venues() -> None:
            venues.tell(Topic.Publish(VenuesChanged()))

        task = asyncio.create_task(
            listen(url, on_slot, on_scan, on_venues, retry_s=retry_s), name="listen"
        )

        def on_message(msg: Any) -> Behavior[Any]:
            if isinstance(msg, Listing):
                for h in cast(Listing[HolderMsg], msg).service_instances:
                    h.tell(HoldersChanged())
            return Behaviors.same

        def on_signal(_ctx: ActorContext[Any], sig: Signal) -> Behavior[Any]:
            if sig is PostStop:
                task.cancel()
            return Behaviors.same

        return Behaviors.receive_message(on_message).receive_signal(on_signal)

    return Behaviors.setup(start)
