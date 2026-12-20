"""The one actor that writes delivery events, so screens catching up after an outage use one
pooled connection, not all of them. A screen's upload is answered after its transaction commits,
or with an error, and the screen keeps its events until then. Web events, views and answers are
told with no reply; a failed or lost batch of them is gone, like any pixel, and pays nothing."""

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from ohra import ActorRef, Behavior, StatusReply, batching
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from promoreel.answers import record_answers
from promoreel.plays import Recorded, record_upload, record_views, record_web
from promoreel.screens import Screen
from promoreel.site_map import SiteMap
from promoreel.sites import hosts_at, is_test, origin_host, record_refused

log = logging.getLogger(__name__)

MAX_N, MAX_WAIT_S, WRITE_TIMEOUT_S, MAX_WEB_PENDING = 200, 0.2, 10, 10_000
MAX_GROUP_EVENTS = 2_000  # uploads commit in groups this size, so each is answered well in time


@dataclass(frozen=True)
class Upload:
    screen: Screen
    ip: str
    at: datetime
    events: list[dict[str, Any]]
    reply_to: ActorRef[StatusReply[Recorded]]


@dataclass(frozen=True)
class WebEvent:
    booking: UUID
    play: UUID
    event: str
    at: datetime
    origin: str | None = None  # the page's Origin; counted only from the slot's sites


@dataclass(frozen=True)
class WebView:
    booking: UUID
    at: datetime
    ad: str | None = None  # the scheduled ad seen; None: the booking's usual one
    origin: str | None = None


@dataclass(frozen=True)
class WebAnswer:
    booking: UUID
    card: str
    choice: str
    ad: str | None
    origin: str | None


@dataclass(frozen=True)
class SiteRefused:
    slot: UUID
    origin: str
    at: datetime


type WriteMsg = Upload | WebEvent | WebView | WebAnswer | SiteRefused


class WebGate:
    """Counts web messages told but not yet written, so anonymous traffic can't fill memory
    while the writer is slow: past `limit`, `admit` refuses and the message is dropped."""

    def __init__(self, limit: int = MAX_WEB_PENDING) -> None:
        self.limit, self.pending = limit, 0

    def admit(self) -> bool:
        if self.pending >= self.limit:
            return False
        self.pending += 1
        return True

    def done(self, n: int) -> None:
        self.pending = max(0, self.pending - n)


async def _counted(
    conn: AsyncConnection, book: SiteMap, pairs: set[tuple[UUID, str | None]]
) -> set[tuple[UUID, str | None]]:
    """The (booking, origin) pairs whose origin is a non-test host of the booking's slot."""
    pairs = {p for p in pairs if (h := p[1] and origin_host(p[1])) and not is_test(h)}
    if not pairs:
        return set()
    cur = await conn.execute(
        "select id, slot_id from bookings where id = any(%s)", ([b for b, _ in pairs],)
    )
    slot_of = dict(await cur.fetchall())
    hosts = {s: book.hosts(s) for s in set(slot_of.values())}
    if any(h is None for h in hosts.values()):  # this pod's map isn't loaded: one read instead
        hosts = (await hosts_at(conn, list(hosts)))[1]
    return {
        (b, o)
        for b, o in pairs
        if b in slot_of and origin_host(o or "") in (hosts.get(slot_of[b]) or ())
    }


async def _write(
    pool: AsyncConnectionPool,
    book: SiteMap,
    web: list[tuple[UUID, UUID, str, datetime, str | None]],
    views: list[tuple[UUID, datetime, str | None, str | None]],
    answers: list[tuple[UUID, str, str, str | None, str | None]],
    refused: list[tuple[UUID, str, datetime]],
    uploads: list[Upload],
) -> list[Recorded]:
    """All of it in one transaction, committed before this returns. Views, plays and answers
    count only from an origin that is one of the slot's sites."""
    async with pool.connection(timeout=WRITE_TIMEOUT_S) as conn, conn.transaction():
        await conn.execute(
            "select set_config('statement_timeout', %s, true)", (f"{WRITE_TIMEOUT_S}s",)
        )
        ok = await _counted(
            conn,
            book,
            {(r[0], r[-1]) for r in (*web, *views, *answers)},
        )
        await record_web(conn, [r[:4] for r in web if (r[0], r[-1]) in ok])
        await record_views(conn, [r[:3] for r in views if (r[0], r[-1]) in ok])
        await record_answers(conn, [r[:4] for r in answers if (r[0], r[-1]) in ok])
        await record_refused(conn, refused)
        return [await record_upload(conn, u.screen, u.ip, u.at, u.events) for u in uploads]


def _groups(uploads: list[Upload]) -> Iterator[list[Upload]]:
    """Uploads in order, in groups of at most MAX_GROUP_EVENTS events (a bigger one alone)."""
    group: list[Upload] = []
    n = 0
    for u in uploads:
        if group and n + len(u.events) > MAX_GROUP_EVENTS:
            yield group
            group, n = [], 0
        group.append(u)
        n += len(u.events)
    if group:
        yield group


def delivery_writer(
    pool: Callable[[], AsyncConnectionPool], gate: WebGate, book: SiteMap
) -> Behavior[WriteMsg]:
    async def handle(batch: list[WriteMsg]) -> None:
        # Never raises: `batching` has already emptied the batch, and an error would stop it.
        uploads = [m for m in batch if isinstance(m, Upload)]
        web = [
            (m.booking, m.play, m.event, m.at, m.origin) for m in batch if isinstance(m, WebEvent)
        ]
        views = [(m.booking, m.at, m.ad, m.origin) for m in batch if isinstance(m, WebView)]
        answers = [
            (m.booking, m.card, m.choice, m.ad, m.origin)
            for m in batch
            if isinstance(m, WebAnswer)
        ]
        refused = [(m.slot, m.origin, m.at) for m in batch if isinstance(m, SiteRefused)]
        answered = 0  # uploads are answered in order, each as soon as it's written or refused

        def answer(reply: StatusReply[Recorded]) -> None:
            nonlocal answered
            uploads[answered].reply_to.tell(reply)
            answered += 1

        async def alone(u: Upload) -> StatusReply[Recorded]:
            try:
                [got] = await _write(pool(), book, [], [], [], [], [u])
                return StatusReply.success(got)
            except PoolTimeout:
                raise
            except Exception:
                log.exception("delivery write for screen %s failed", u.screen.id)
                return StatusReply.error("write failed")

        try:
            if web or views or answers or refused:
                try:
                    await _write(pool(), book, web, views, answers, refused, [])
                except PoolTimeout:
                    raise
                except Exception:  # dropped, like any lost pixel
                    n = len(web) + len(views) + len(answers) + len(refused)
                    log.exception("%d web messages were dropped", n)
                finally:
                    gate.done(len(web) + len(views) + len(answers) + len(refused))
            for group in _groups(uploads):
                try:
                    for got in await _write(pool(), book, [], [], [], [], group):
                        answer(StatusReply.success(got))
                except PoolTimeout:
                    raise
                except Exception:  # each tried alone, so a bad one fails only itself
                    log.exception("delivery write of %d uploads failed", len(group))
                    for u in group:
                        answer(await alone(u))
        except Exception as e:  # no connection (or a bug): refuse the rest now, not one by one
            if isinstance(e, PoolTimeout):
                log.warning("no database connection: %d uploads refused", len(uploads) - answered)
            else:
                log.exception("delivery writer failed")
            while answered < len(uploads):
                answer(StatusReply.error("write failed"))

    return batching(MAX_N, MAX_WAIT_S, handle)
