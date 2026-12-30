"""Pushing to screens, and to advertisers' open searches (at the end). `book` and `cancel`
NOTIFY the slot, and an owner's member claim NOTIFYs the scan, inside their transaction, so
Postgres delivers it only if they commit; `listen` hears both, run by the listener singleton."""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from math import inf
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg
from ohra import (
    ActorContext,
    ActorRef,
    Behavior,
    Behaviors,
    PostStop,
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


# Screens. The listener publishes to a topic, which has an actor on every pod; each pod's screen
# holder hears it and tells its own screens' open event streams, which fetch their list again.
# Nothing here holds booking data; Postgres is the truth.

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
class SlotChanged:
    """What the slot's screens play may have changed; None: any slot's (the listener was away).
    A pod just started may miss one; a screen asks again on its own (screen.ts, ASK_MS)."""

    slot: str | None


@remotable
@dataclass(frozen=True)
class SlotScanned:
    slot: str
    screen: str
    booking: str
    age: float


@dataclass(frozen=True)
class _SlotPush:
    slot: str


@dataclass(frozen=True)
class _Push:
    pass


type SlotNews = SlotChanged | SlotScanned  # what the topic carries
type HolderMsg = Subscribe | Unsubscribe | SlotNews | _SlotPush
type SlotMsg = Subscribe | Unsubscribe | WriteMsg  # what the root takes


def holder(
    slots: ActorRef[Topic.Command[SlotNews]], coalesce_s: float = 1.0
) -> Behavior[HolderMsg]:
    """This pod's streams, slot -> screen -> sends: at most one `changed` per slot and coalesce_s,
    the last one trailing."""

    def start(
        ctx: ActorContext[HolderMsg], timers: TimerScheduler[HolderMsg]
    ) -> Behavior[HolderMsg]:
        slots.tell(Topic.Subscribe(ctx.self))
        streams: dict[str, dict[str, set[Send]]] = {}
        pushed: dict[str, float] = {}  # slot -> when it was last told of a change

        def push(slot: str) -> None:
            pushed[slot] = time.monotonic()
            for sends in streams[slot].values():
                for send in sends:
                    send(CHANGED)

        def changed(slot: str) -> None:
            wait = pushed.get(slot, -inf) + coalesce_s - time.monotonic()
            if wait <= 0:
                push(slot)
            elif not timers.is_timer_active(slot):
                timers.start_single_timer(slot, _SlotPush(slot), wait)

        def on_message(msg: HolderMsg) -> Behavior[HolderMsg]:
            match msg:
                case Subscribe(slot_id, screen_id, send):
                    screens = streams.setdefault(str(slot_id), {})
                    screens.setdefault(str(screen_id), set()).add(send)
                case Unsubscribe(slot_id, screen_id, send):
                    slot = str(slot_id)
                    screens = streams.get(slot, {})
                    sends = screens.get(str(screen_id), set())
                    sends.discard(send)
                    if not sends:
                        screens.pop(str(screen_id), None)
                    if not screens:
                        streams.pop(slot, None)
                        pushed.pop(slot, None)
                case SlotChanged(None):
                    for slot in streams:
                        changed(slot)
                case SlotChanged(slot) if slot in streams:
                    changed(slot)
                case _SlotPush(slot) if slot in streams:
                    push(slot)
                case SlotScanned(slot, screen, booking, age):
                    for send in streams.get(slot, {}).get(screen, ()):
                        send(scanned_event(UUID(booking), age))
                case _:  # a slot with no screens on this pod
                    pass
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
    slots: ActorRef[Topic.Command[SlotNews]],
    venues: ActorRef[Topic.Command[VenuesChanged]],
    retry_s: float = 1.0,
) -> Behavior[Any]:
    """Runs `listen` until stopped: slots' changes and scans go to one topic, the venues' to
    another."""

    def start(_ctx: ActorContext[Any]) -> Behavior[Any]:
        def on_slot(slot_id: UUID | None) -> None:
            slots.tell(Topic.Publish(SlotChanged(None if slot_id is None else str(slot_id))))

        def on_scan(s: Scanned) -> None:
            slots.tell(
                Topic.Publish(
                    SlotScanned(str(s.slot_id), str(s.screen_id), str(s.booking_id), s.age)
                )
            )

        def on_venues() -> None:
            venues.tell(Topic.Publish(VenuesChanged()))

        task = asyncio.create_task(
            listen(url, on_slot, on_scan, on_venues, retry_s=retry_s), name="listen"
        )

        def on_signal(_ctx: ActorContext[Any], sig: Signal) -> Behavior[Any]:
            if sig is PostStop:
                task.cancel()
            return Behaviors.same

        return Behaviors.receive_message(lambda _: Behaviors.same).receive_signal(on_signal)

    return Behaviors.setup(start)
