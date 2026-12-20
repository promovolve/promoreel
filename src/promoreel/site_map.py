"""Slot → the hosts it plays on, held in memory on every pod: an ohra distributed-data map with
a cluster, a local one without. The database is the record; this is its copy, put after each
commit (`publish`) and filled once on startup."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from ohra import (
    ActorContext,
    Behavior,
    Behaviors,
    DistributedData,
    LWWMap,
    LWWMapKey,
    Replicator,
    remotable,
)
from psycopg import AsyncConnection

from promoreel import sites

KEY: LWWMapKey[str, str] = LWWMapKey("slot-sites")


class SiteMap:
    """What `/slot/` and the writer read. Not loaded until this pod has filled it."""

    def __init__(self) -> None:
        self._hosts: dict[UUID, frozenset[str]] = {}
        self._versions: dict[UUID, int] = {}  # without a cluster: what each slot's hosts reflect
        self.loaded = False

    def hosts(self, slot_id: UUID) -> frozenset[str] | None:
        """None: not loaded yet."""
        return self._hosts.get(slot_id, frozenset()) if self.loaded else None

    def load(self, slots: dict[str, str]) -> None:
        self._hosts = {UUID(k): frozenset(v.split()) for k, v in slots.items()}
        self.loaded = True

    def put(self, slot: str, hosts: str, version: int) -> None:
        """Without a cluster: an older version never replaces a newer one."""
        key = UUID(slot)
        if self._versions.get(key, 0) <= version:
            self._hosts[key], self._versions[key] = frozenset(hosts.split()), version


@remotable
@dataclass(frozen=True)
class PutSlot:
    """`version`: the database's max(site_changes.id), read with the hosts; the highest wins."""

    slot: str
    hosts: str  # space-joined, sorted; "" for none
    version: int


@remotable
@dataclass(frozen=True)
class PutAll:
    slots: dict[str, str]
    version: int


type SiteMapMsg = PutSlot | PutAll


def _as_is(reply: Any) -> Any:
    return reply


def _joined(hosts: Iterable[str]) -> str:
    return " ".join(sorted(hosts))


def site_map(book: SiteMap) -> Behavior[SiteMapMsg]:
    def local(msg: SiteMapMsg) -> Behavior[SiteMapMsg]:
        match msg:
            case PutAll(slots, version):
                for slot, hosts in slots.items():
                    book.put(slot, hosts, version)
                book.loaded = True
            case PutSlot(slot, hosts, version):
                book.put(slot, hosts, version)
        return Behaviors.same

    def start(ctx: ActorContext[Any]) -> Behavior[Any]:
        if ctx.system.cluster is None:
            return Behaviors.receive_message(local)
        dd = DistributedData(ctx.system)
        own = ctx.message_adapter(_as_is)  # the Replicator's replies, as they are
        dd.replicator.tell(Replicator.Subscribe(KEY, own))
        ready = False  # until this pod's PutAll is in: before it, a Changed may hold part of it

        def update(slots: dict[str, str], version: int, reply_to: Any) -> None:
            def modify(m: LWWMap[str, str]) -> LWWMap[str, str]:
                # The version is the LWW timestamp, so the highest database version wins on every
                # pod whoever writes when (the Replicator merges this result too; the check only
                # spares a useless delta). Equal versions hold equal hosts: sites._log serializes
                # site changes, so a read seeing a newer change sees a higher max(id).
                for k, v in slots.items():
                    old = m.underlying.get(k)
                    if old is None or old.timestamp <= version:
                        m = m.put(dd.self_unique_address, k, v, lambda _t, _v: version)
                return m

            dd.replicator.tell(
                Replicator.Update(KEY, LWWMap.empty, Replicator.WriteLocal(), reply_to, modify)
            )

        def receive(msg: Any) -> Behavior[Any]:
            nonlocal ready
            match msg:
                case PutAll(slots, version):
                    update(slots, version, own)
                case PutSlot(slot, hosts, version):
                    update({slot: hosts}, version, ctx.system.ignore_ref)
                case Replicator.UpdateSuccess():  # PutAll's: it may change nothing, so read it
                    dd.replicator.tell(Replicator.Get(KEY, Replicator.ReadLocal(), own))
                case Replicator.GetSuccess(data=data) | Replicator.Changed(data=data):
                    ready = ready or isinstance(msg, Replicator.GetSuccess)
                    if ready:
                        book.load(cast(LWWMap[str, str], data).entries)
                case _:
                    pass
            return Behaviors.same

        return Behaviors.receive_message(receive)

    return cast(Behavior[SiteMapMsg], Behaviors.setup(start))


async def publish(app_state: Any, conn: AsyncConnection, slot_ids: Iterable[UUID]) -> None:
    """After the transaction commits: put each slot's hosts as the database has them now."""
    version, slots = await sites.hosts_at(conn, list(slot_ids))
    for slot_id, hosts in slots.items():
        app_state.refs.sites.tell(PutSlot(str(slot_id), _joined(hosts), version))


async def hosts_now(app_state: Any, conn: AsyncConnection, slot_id: UUID) -> frozenset[str]:
    """The map's answer, or one database read on a pod that hasn't loaded it yet."""
    hosts = app_state.site_map.hosts(slot_id)
    return await sites.slot_hosts(conn, slot_id) if hosts is None else hosts


async def fill(app_state: Any, conn: AsyncConnection) -> None:
    """On startup: every web slot from the database, once per pod ("" for one with no hosts, so a
    slot emptied while this pod was down is put right)."""
    version, slots = await sites.hosts_at(conn, None)
    app_state.refs.sites.tell(PutAll({str(k): _joined(v) for k, v in slots.items()}, version))
