"""The actor tree's root: starts the sharded entity types and the singletons, and fills `Refs`,
which routes use."""

import asyncio
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from ohra import (
    ActorContext,
    ActorRef,
    Behavior,
    Behaviors,
    ClusterBootstrapSettings,
    ClusterSettings,
    ClusterSharding,
    ClusterSingleton,
    Entity,
    EntityRef,
    KubernetesApiServiceDiscovery,
    KubernetesApiSettings,
    ManagementSettings,
    Sharding,
    SingletonActor,
    SplitBrainResolverSettings,
    Topic,
)
from ohra.remote import RotatingKeysSSLEngineProvider

from promoreel.addresses import ADDRESS_ENTITY, AddressCmd
from promoreel.pairing import PairingCmd, pairing_entity_type
from promoreel.passkeys import ChallengeCmd, challenge_entity_type
from promoreel.push import (
    SearchMsg,
    SlotCmd,
    SlotMsg,
    Subscribe,
    Unsubscribe,
    VenuesChanged,
    holder,
    listener,
    open_searches,
    slot_entity_type,
)
from promoreel.site_map import SiteMap, SiteMapMsg, site_map
from promoreel.sources import SourceCmd
from promoreel.writer import WriteMsg

SLOT_ENTITY = slot_entity_type()
TLS_DIR = "/var/run/secrets/promoreel-cluster-tls"  # the Secret dev/cluster-tls.sh makes


class Refs:
    """Where routes find the actors. `root` fills it, then sets `ready`."""

    ready: asyncio.Event
    searches: ActorRef[SearchMsg]  # this pod's open searches
    venues: ActorRef[Topic.Command[VenuesChanged]]  # this pod's end of the topic
    address: Callable[[str], EntityRef[AddressCmd]]
    challenge: Callable[[str], EntityRef[ChallengeCmd]]
    pairing: Callable[[str], EntityRef[PairingCmd]]
    site_map: SiteMap  # slot → hosts, read in memory
    sites: ActorRef[SiteMapMsg]  # where changes to it go
    slot: Callable[[UUID], EntityRef[SlotCmd]]
    source: Callable[[str], EntityRef[SourceCmd]]

    def __init__(self) -> None:
        self.ready = asyncio.Event()
        self.site_map = SiteMap()


def actor_settings(env: Mapping[str, str]) -> dict[str, Any]:
    """The ActorSystem's settings: none for one process; with PROMOREEL_CLUSTER, a pod that finds
    the others through the Kubernetes API and talks to them over mutual TLS."""
    if "PROMOREEL_CLUSTER" not in env:
        return {}
    ip = env["POD_IP"]
    return {
        "address": (ip, 2551),
        "ssl": RotatingKeysSSLEngineProvider(secret_mount_point=TLS_DIR),
        "cluster": ClusterSettings(downing=SplitBrainResolverSettings(stable_after=5.0)),
        "management": ManagementSettings(
            hostname=ip,
            port=7626,
            bind_hostname="0.0.0.0",
            discovery=KubernetesApiServiceDiscovery(KubernetesApiSettings(use_raw_ip=True)),
            bootstrap=ClusterBootstrapSettings(
                service_name="promoreel", port_name="management", required_contact_point_nr=2
            ),
        ),
    }


def start_entity[M](ctx: ActorContext[Any], entity: Entity[M]) -> Callable[[str], EntityRef[M]]:
    if ctx.system.cluster is not None:
        sharding = ClusterSharding(ctx.system)
        sharding.init(entity)
        return lambda entity_id: sharding.entity_ref_for(entity.type_key, entity_id)
    region = ctx.spawn(Sharding.init(entity), entity.type_key.name)
    return lambda entity_id: Sharding.entity_ref_for(region, entity_id)


def start_singleton[M](ctx: ActorContext[Any], behavior: Behavior[M], name: str) -> ActorRef[M]:
    if ctx.system.cluster is not None:
        return ClusterSingleton(ctx.system).init(SingletonActor(behavior, name))
    return ctx.spawn(behavior, name)


def root(
    writer: Behavior[WriteMsg],
    refs: Refs,
    listen_url: str | None = None,
    *,
    slots: Entity[SlotCmd] = SLOT_ENTITY,
    beat_s: float = 5.0,
    sweep: Behavior[Any] | None = None,
    sources: Entity[SourceCmd] | None = None,
) -> Behavior[SlotMsg]:
    """`slots` and `beat_s` are for tests; None for `listen_url`, `sweep` or `sources` starts
    none of it."""

    def start(ctx: ActorContext[SlotMsg]) -> Behavior[SlotMsg]:
        to_writer = ctx.spawn(writer, "delivery-writer")
        slot = start_entity(ctx, slots)
        to_holder = ctx.spawn(holder(slot, beat_s), "screen-holder")
        refs.slot = lambda slot_id: slot(str(slot_id))
        refs.address = start_entity(ctx, ADDRESS_ENTITY)
        refs.challenge = start_entity(ctx, challenge_entity_type(refs.address))
        refs.pairing = start_entity(ctx, pairing_entity_type())
        refs.sites = ctx.spawn(site_map(refs.site_map), "site-map")
        refs.venues = ctx.spawn(Topic.create(VenuesChanged, "venues"), "venues-topic")
        refs.searches = ctx.spawn(open_searches(refs.venues), "open-searches")
        if sources is not None:
            refs.source = start_entity(ctx, sources)
        if listen_url is not None:
            start_singleton(ctx, listener(listen_url, slot, refs.venues), "listener")
        if sweep is not None:
            start_singleton(ctx, sweep, "sweep")
        refs.ready.set()

        def forward(msg: SlotMsg) -> Behavior[SlotMsg]:
            if isinstance(msg, Subscribe | Unsubscribe):
                to_holder.tell(msg)
            else:
                to_writer.tell(msg)
            return Behaviors.same

        return Behaviors.receive_message(forward)

    return Behaviors.setup(start)
