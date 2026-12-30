import asyncio
from contextlib import AsyncExitStack
from typing import Any
from uuid import uuid4

import pytest
from ohra import (
    ActorRef,
    ActorSystem,
    Address,
    Cluster,
    ClusterSettings,
    DistributedData,
    Replicator,
    Topic,
    ask,
    batching,
)
from ohra.remote import RotatingKeysSSLEngineProvider
from ohra.remote.serialization import Serialization
from ohra.testkit.multi_node_spec import free_port

from promoreel import runtime
from promoreel.addresses import (
    CeremonyAdmit,
    CeremonyAdmitted,
    CeremonyClosed,
    PairAttempt,
    PairAttempted,
    PairForgive,
)
from promoreel.passkeys import (
    Ceremonies,
    ChallengeOpen,
    ChallengeOpened,
    ChallengeTake,
    ChallengeTaken,
)
from promoreel.push import (
    CHANGED,
    SlotChanged,
    SlotScanned,
    Subscribe,
    VenuesChanged,
    scanned_event,
)
from promoreel.runtime import Refs, root
from promoreel.site_map import KEY, PutAll, PutSlot


class _Ref(ActorRef[Any]):
    @property
    def path(self) -> str:
        return "ohra://promoreel@10.0.0.5:2551/user/x"

    def tell(self, msg: Any) -> None: ...


def test_every_remotable_message_round_trips() -> None:
    ref, slot = _Ref(), str(uuid4())
    messages = [
        PairAttempted(12.5),
        PairAttempted(None),
        PairAttempt(ref),
        PairForgive(12.5),
        CeremonyAdmitted(True),
        CeremonyAdmit(ref),
        CeremonyClosed(),
        ChallengeOpened(),
        ChallengeOpen("Y2hhbGxlbmdl", {"user": "u1", "email": "a@example.com"}, "10.1.1.1", ref),
        ChallengeTaken("Y2hhbGxlbmdl", {"user": "u1"}),
        ChallengeTaken(None, {}),
        ChallengeTake(ref),
        SlotChanged(slot),
        SlotChanged(None),
        SlotScanned(slot, str(uuid4()), str(uuid4()), 42.5),
        VenuesChanged(),
        PutSlot(slot, "example.com", 7),
        PutAll({slot: "example.com localhost:8799", str(uuid4()): ""}, 7),
    ]
    for msg in messages:
        wire = Serialization.encode(msg, lambda r: r.path)
        assert Serialization.decode(wire, lambda _: ref) == msg


def test_actor_settings() -> None:
    assert runtime.actor_settings({}) == {}
    settings = runtime.actor_settings({"PROMOREEL_CLUSTER": "1", "POD_IP": "10.0.0.5"})
    assert settings["address"] == ("10.0.0.5", 2551)
    assert settings["management"].port == 7626
    assert settings["management"].bootstrap.required_contact_point_nr == 2


def test_a_cluster_pod_talks_over_mutual_tls() -> None:
    ssl = runtime.actor_settings({"PROMOREEL_CLUSTER": "1", "POD_IP": "10.0.0.5"})["ssl"]
    assert isinstance(ssl, RotatingKeysSSLEngineProvider)
    assert ssl.cert_file == f"{runtime.TLS_DIR}/tls.crt"
    assert "ssl" not in runtime.actor_settings({})


async def all_up(systems: list[ActorSystem[Any]]) -> None:
    while not all(
        len(members := Cluster(s).state.members) == len(systems)
        and all(m.status == "up" for m in members)
        for s in systems
    ):
        await asyncio.sleep(0.1)


@pytest.mark.timeout(60)
async def test_a_change_crosses_nodes() -> None:
    host, ports = "127.0.0.1", (free_port(), free_port())
    seed = Address("promoreel", host, ports[0])
    a_refs, b_refs = Refs(), Refs()
    async with AsyncExitStack() as stack:  # exits B, then A
        a, b = [
            await stack.enter_async_context(
                ActorSystem(
                    root(batching(1, 1, lambda _: None), refs),
                    "promoreel",
                    address=(host, port),
                    cluster=ClusterSettings(seed_nodes=(seed,)),
                )
            )
            for refs, port in ((a_refs, ports[0]), (b_refs, ports[1]))
        ]
        await asyncio.wait_for(all_up([a, b]), 30)
        slot, screen, booking, q = uuid4(), uuid4(), uuid4(), asyncio.Queue[str]()
        b.tell(Subscribe(slot, screen, q.put_nowait))

        async def crosses() -> None:  # A learns of B's topic a moment after B is up
            while q.empty():
                a_refs.slots.tell(Topic.Publish(SlotChanged(str(slot))))
                await asyncio.sleep(0.2)

        await asyncio.wait_for(crosses(), 20)
        assert q.get_nowait() == CHANGED
        a_refs.slots.tell(Topic.Publish(SlotScanned(str(slot), str(screen), str(booking), 3.0)))
        while (event := await asyncio.wait_for(q.get(), 10)) == CHANGED:  # the last of the burst
            pass
        assert event == scanned_event(booking, 3.0)

        payload = {"user": "u1"}
        token = await Ceremonies(a_refs).put(b"challenge", payload, "10.1.1.1")
        assert await Ceremonies(b_refs).take(token) == (b"challenge", payload)


@pytest.mark.timeout(60)
async def test_a_site_crosses_nodes() -> None:
    host, ports = "127.0.0.1", (free_port(), free_port())
    seed = Address("promoreel", host, ports[0])
    a_refs, b_refs = Refs(), Refs()
    async with AsyncExitStack() as stack:  # exits B, then A
        a, b = [
            await stack.enter_async_context(
                ActorSystem(
                    root(batching(1, 1, lambda _: None), refs),
                    "promoreel",
                    address=(host, port),
                    cluster=ClusterSettings(seed_nodes=(seed,)),
                )
            )
            for refs, port in ((a_refs, ports[0]), (b_refs, ports[1]))
        ]
        await asyncio.wait_for(all_up([a, b]), 30)
        slot = uuid4()
        a_refs.sites.tell(PutAll({}, 0))
        a_refs.sites.tell(PutSlot(str(slot), "example.com", 2))
        replica = DistributedData(b).replicator

        async def in_b_replica() -> None:
            while True:
                got = await ask(
                    replica, lambda r: Replicator.Get(KEY, Replicator.ReadLocal(), r), 5
                )
                if isinstance(got, Replicator.GetSuccess) and str(slot) in got.data.entries:
                    return
                await asyncio.sleep(0.05)

        await asyncio.wait_for(in_b_replica(), 20)
        assert b_refs.site_map.hosts(slot) is None  # B hasn't filled: it doesn't answer yet
        # B fills from an older database read: the newer version stays
        b_refs.sites.tell(PutAll({str(slot): "stale.example"}, 1))

        async def shown() -> None:
            while b_refs.site_map.hosts(slot) is None:
                await asyncio.sleep(0.05)

        await asyncio.wait_for(shown(), 20)
        assert b_refs.site_map.hosts(slot) == {"example.com"}
