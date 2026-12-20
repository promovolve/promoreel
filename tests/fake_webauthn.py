"""A WebAuthn that checks only the challenge and the user-verified flag, so tests need no
authenticator."""

import json
from typing import Any
from urllib.parse import urlsplit

from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from promoreel.passkeys import NewCredential, NotUserVerified, WebAuthn


def _check(challenge: bytes, response_json: str) -> dict[str, Any]:
    body = json.loads(response_json)
    if base64url_to_bytes(body["challenge"]) != challenge:
        raise ValueError("wrong challenge")
    if not body["uv"]:
        raise NotUserVerified
    return body


def fake_webauthn(origin: str) -> WebAuthn:
    def verify_registration(challenge: bytes, response_json: str) -> NewCredential:
        body = _check(challenge, response_json)
        return NewCredential(base64url_to_bytes(body["id"]), b"key", 0)

    def verify_authentication(
        challenge: bytes, response_json: str, public_key: bytes, sign_count: int
    ) -> int:
        _check(challenge, response_json)
        return sign_count + 1

    return WebAuthn(
        urlsplit(origin).hostname or "", origin, verify_registration, verify_authentication
    )


def credential(options: dict[str, str], id: bytes, *, uv: bool = True) -> dict[str, Any]:
    """`uv`: the authenticator checked it's the user (PIN, fingerprint or face)."""
    return {"id": bytes_to_base64url(id), "challenge": options["challenge"], "uv": uv}
