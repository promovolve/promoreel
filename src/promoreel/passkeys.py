import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID

import webauthn
from ohra import (
    ActorContext,
    ActorRef,
    Behavior,
    Behaviors,
    ClusterShardingSettings,
    Entity,
    EntityContext,
    EntityTypeKey,
    PassivationStrategySettings,
    Passivate,
    TimerScheduler,
    ask,
    remotable,
)
from psycopg import AsyncConnection
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from promoreel.addresses import (
    CEREMONY_TTL_S,
    AddressCmd,
    CeremonyAdmit,
    CeremonyClosed,
)

from promoreel import install
from promoreel.accounts import token_hash

if TYPE_CHECKING:
    from promoreel.runtime import Refs

_ASK_S = 3.0


@dataclass(frozen=True)
class Passkey:
    id: bytes
    created_at: datetime
    last_used_at: datetime | None
    device: str | None  # pages.device: iPhone, Mac, …; None when unknown


@dataclass(frozen=True)
class NewCredential:
    credential_id: bytes
    public_key: bytes
    sign_count: int


@dataclass(frozen=True)
class WebAuthn:
    rp_id: str
    origin: str
    verify_registration: Callable[[bytes, str], NewCredential]
    verify_authentication: Callable[[bytes, str, bytes, int], int]


class NotUserVerified(Exception):  # noqa: N818
    """The passkey answered without checking it's the user (PIN, fingerprint or face)."""


def real_webauthn(origin: str) -> WebAuthn:
    rp_id = urlsplit(origin).hostname or ""

    def verify_registration(challenge: bytes, response_json: str) -> NewCredential:
        v = webauthn.verify_registration_response(
            credential=response_json,
            expected_challenge=challenge,
            expected_origin=origin,
            expected_rp_id=rp_id,
        )
        if not v.user_verified:  # read after the library has checked the response
            raise NotUserVerified
        return NewCredential(v.credential_id, v.credential_public_key, v.sign_count)

    def verify_authentication(
        challenge: bytes, response_json: str, public_key: bytes, sign_count: int
    ) -> int:
        v = webauthn.verify_authentication_response(
            credential=response_json,
            expected_challenge=challenge,
            expected_origin=origin,
            expected_rp_id=rp_id,
            credential_public_key=public_key,
            credential_current_sign_count=sign_count,
        )
        if not v.user_verified:
            raise NotUserVerified
        return v.new_sign_count

    return WebAuthn(rp_id, origin, verify_registration, verify_authentication)


class CeremoniesFull(Exception): ...  # noqa: N818


@remotable
@dataclass(frozen=True)
class ChallengeOpened:
    pass


@remotable
@dataclass(frozen=True)
class ChallengeOpen:
    challenge: str  # base64url
    payload: dict[str, str]
    addr: str
    reply_to: ActorRef[ChallengeOpened]


@remotable
@dataclass(frozen=True)
class ChallengeTaken:
    challenge: str | None  # base64url; None: gone (unknown, used or expired)
    payload: dict[str, str]


@remotable
@dataclass(frozen=True)
class ChallengeTake:
    reply_to: ActorRef[ChallengeTaken]


@dataclass(frozen=True)
class _Expired:
    pass


type ChallengeCmd = ChallengeOpen | ChallengeTake | _Expired

CHALLENGE = EntityTypeKey[ChallengeCmd]("PasskeyChallenge")
MAX_CEREMONIES = 10_000  # challenges held at once; the least recently used are dropped


def challenge_entity(
    entity: EntityContext[ChallengeCmd],
    address: Callable[[str], ActorRef[AddressCmd]],
    ttl_s: float = CEREMONY_TTL_S,
) -> Behavior[ChallengeCmd]:
    """Holds one challenge, one use, for ttl_s. Its id is the token, so one pod owns it."""

    def setup(
        ctx: ActorContext[ChallengeCmd], timers: TimerScheduler[ChallengeCmd]
    ) -> Behavior[ChallengeCmd]:
        held: ChallengeOpen | None = None

        def finish() -> Behavior[ChallengeCmd]:
            nonlocal held
            if held is not None:
                address(held.addr).tell(CeremonyClosed())
                held = None
            timers.cancel("expiry")
            entity.shard.tell(Passivate(ctx.self))
            return Behaviors.same

        def on_message(msg: ChallengeCmd) -> Behavior[ChallengeCmd]:
            nonlocal held
            match msg:
                case ChallengeOpen() if held is None:
                    held = msg
                    timers.start_single_timer("expiry", _Expired(), ttl_s)
                    msg.reply_to.tell(ChallengeOpened())
                case ChallengeOpen():
                    pass
                case ChallengeTake(reply_to):
                    reply_to.tell(
                        ChallengeTaken(held.challenge, held.payload)
                        if held
                        else ChallengeTaken(None, {})
                    )
                    return finish()
                case _Expired():
                    return finish()
            return Behaviors.same

        return Behaviors.receive_message(on_message)

    return Behaviors.setup(lambda ctx: Behaviors.with_timers(lambda t: setup(ctx, t)))


def challenge_entity_type(
    address: Callable[[str], ActorRef[AddressCmd]], ttl_s: float = CEREMONY_TTL_S
) -> Entity[ChallengeCmd]:
    return Entity(CHALLENGE, lambda e: challenge_entity(e, address, ttl_s)).with_settings(
        ClusterShardingSettings().with_passivation_strategy(
            PassivationStrategySettings.defaults.with_idle_entity_passivation(ttl_s + 30)
            .with_active_entity_limit(MAX_CEREMONIES)
            .with_least_recently_used_replacement()
        )
    )


class Ceremonies:
    """Passkey challenges, one use, each a sharded entity keyed by its token."""

    def __init__(self, refs: "Refs") -> None:
        self._refs = refs

    async def put(self, challenge: bytes, payload: dict[str, str], addr: str) -> str:
        try:
            admitted = await ask(self._refs.address(addr), CeremonyAdmit, timeout=_ASK_S)
            if not admitted.ok:
                raise CeremoniesFull
            token = secrets.token_urlsafe(32)
            await ask(
                self._refs.challenge(token),
                lambda r: ChallengeOpen(bytes_to_base64url(challenge), payload, addr, r),
                timeout=_ASK_S,
            )
        except TimeoutError:  # the route answers CeremoniesFull with its 503
            raise CeremoniesFull from None
        return token

    async def take(self, token: object) -> tuple[bytes, dict[str, str]]:
        if not isinstance(token, str) or not token:
            raise KeyError(token)
        try:
            taken = await ask(self._refs.challenge(token), ChallengeTake, timeout=_ASK_S)
        except TimeoutError:  # as good as expired
            raise KeyError(token) from None
        if taken.challenge is None:
            raise KeyError(token)
        return base64url_to_bytes(taken.challenge), taken.payload


def registration_options(
    wa: WebAuthn, *, user_handle: bytes, email: str, display_name: str
) -> tuple[bytes, str]:
    opts = webauthn.generate_registration_options(
        rp_id=wa.rp_id,
        rp_name=install.NAME,
        user_id=user_handle,
        user_name=email,
        user_display_name=display_name,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    return opts.challenge, webauthn.options_to_json(opts)


def authentication_options(wa: WebAuthn) -> tuple[bytes, str]:
    opts = webauthn.generate_authentication_options(
        rp_id=wa.rp_id, user_verification=UserVerificationRequirement.REQUIRED
    )
    return opts.challenge, webauthn.options_to_json(opts)


async def save_credential(
    conn: AsyncConnection, user_id: UUID, cred: NewCredential, device: str | None = None
) -> None:
    await conn.execute(
        "insert into credentials (credential_id, user_id, public_key, sign_count, device) "
        "values (%s, %s, %s, %s, %s)",
        (cred.credential_id, user_id, cred.public_key, cred.sign_count, device),
    )


async def find_credential(
    conn: AsyncConnection, credential_id: bytes
) -> tuple[UUID, bytes, int] | None:
    cur = await conn.execute(
        "select user_id, public_key, sign_count from credentials where credential_id = %s",
        (credential_id,),
    )
    row = await cur.fetchone()
    return (row[0], bytes(row[1]), row[2]) if row else None


async def touch_credential(conn: AsyncConnection, credential_id: bytes, sign_count: int) -> None:
    await conn.execute(
        "update credentials set last_used_at = now(), sign_count = %s where credential_id = %s",
        (sign_count, credential_id),
    )


async def user_passkeys(conn: AsyncConnection, user_id: UUID) -> list[Passkey]:
    cur = await conn.execute(
        "select credential_id, created_at, last_used_at, device from credentials"
        " where user_id = %s order by created_at",
        (user_id,),
    )
    return [Passkey(bytes(r[0]), r[1], r[2], r[3]) for r in await cur.fetchall()]


async def remove_passkey(
    conn: AsyncConnection, user_id: UUID, credential_id: bytes, keep_session: str
) -> bool:
    """False when it isn't theirs or is their only one. Removing one signs out the user's other
    sessions: they don't record which passkey made them, and a lost device must be signed out."""
    await conn.execute("select from users where id = %s for update", (user_id,))
    cur = await conn.execute(
        "delete from credentials where credential_id = %s and user_id = %s"
        " and (select count(*) from credentials where user_id = %s) > 1",
        (credential_id, user_id, user_id),
    )
    if cur.rowcount != 1:
        return False
    await conn.execute(
        "delete from sessions where user_id = %s and token_hash <> %s",
        (user_id, token_hash(keep_session)),
    )  # and links to add a passkey, which a lost device's session may have made
    await conn.execute(
        "delete from passkey_links where user_id = %s and used_at is null", (user_id,)
    )
    return True
