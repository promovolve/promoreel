"""The coupon fields an owner defines, because each till needs its own (a JAN code, the amount off):
the advertiser fills them in with the coupon, and the owner's server gets them with it. Functions
take `conn`, never commit."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from promoreel.bookings import BookingError
from promoreel.integrations import IntegrationError

MAX_FIELDS = 10
MAX_TEXT = 200
MAX_DIGITS = 32
MAX_WHOLE = 10**12
KINDS = {"text": "Text", "whole": "Whole number", "digits": "Digits"}


@dataclass(frozen=True)
class Field:
    key: str  # its name in the JSON
    name: str  # what the advertiser reads
    kind: str  # one of KINDS
    digits: int | None  # a digits field's length
    required: bool

    @property
    def example(self) -> str | int:
        if self.kind == "whole":
            return 30
        return "1234567890"[: self.digits].ljust(self.digits, "0") if self.digits else "ABC"


def _plain(text: str) -> bool:
    """No control characters; a full-width space, usual in Japanese, is fine."""
    return text.replace("\u3000", " ").isprintable()


async def of_owner(conn: AsyncConnection, org_id: UUID) -> list[Field]:
    """The owner's fields, in order; none while its integration is off."""
    cur = await conn.execute("select coupon_fields from integrations where org_id = %s", (org_id,))
    row = await cur.fetchone()
    return [Field(**f) for f in row[0]] if row else []


async def _locked(conn: AsyncConnection, integration_id: UUID) -> list[Field]:
    cur = await conn.execute(
        "select coupon_fields from integrations where id = %s for update", (integration_id,)
    )
    row = await cur.fetchone()
    return [Field(**f) for f in row[0]] if row else []


async def _save(conn: AsyncConnection, integration_id: UUID, fields: list[Field]) -> None:
    await conn.execute(
        "update integrations set coupon_fields = %s where id = %s",
        (Jsonb([asdict(f) for f in fields]), integration_id),
    )


async def add(conn: AsyncConnection, integration_id: UUID, f: Field) -> None:
    fields = await _locked(conn, integration_id)
    if not f.name.strip() or len(f.name) > 40 or not _plain(f.name):
        raise IntegrationError("Give the field a name of 1 to 40 characters.")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", f.key):
        raise IntegrationError(
            "A key is 1 to 32 small letters, digits and _, starting with a letter."
        )
    if f.kind not in KINDS:
        raise IntegrationError("Choose a format.")
    if f.kind == "digits" and not (f.digits and 1 <= f.digits <= MAX_DIGITS):
        raise IntegrationError("Say how many digits: 1 to 32.")
    if any(x.key == f.key for x in fields):
        raise IntegrationError("That key is already used.")
    if len(fields) >= MAX_FIELDS:
        raise IntegrationError("At most 10 fields.")
    await _save(conn, integration_id, [*fields, f])


async def remove(conn: AsyncConnection, integration_id: UUID, key: str) -> None:
    fields = await _locked(conn, integration_id)
    await _save(conn, integration_id, [f for f in fields if f.key != key])


def fit(fields: list[Field], given: Mapping[str, str]) -> list[dict[str, Any]]:
    """What the advertiser typed, as each field wants it, or BookingError naming the field.
    A blank optional one is left out, as is anything the owner doesn't ask for."""
    out: list[dict[str, Any]] = []
    for f in fields:
        text = given.get(f.key, "").strip()
        if not text:
            if f.required:
                raise BookingError("{name}: this owner needs it for a coupon.", name=f.name)
            continue
        value: str | int = text
        if f.kind == "text":
            if len(text) > MAX_TEXT or not _plain(text):
                raise BookingError("{name}: at most {n} characters.", name=f.name, n=MAX_TEXT)
        else:
            ok = re.fullmatch("[0-9０-９]+", text)  # full-width too, as typed in Japanese
            digits = unicodedata.normalize("NFKC", text)
            if f.kind == "digits":
                if not ok or len(digits) != f.digits:
                    raise BookingError("{name}: enter {n} digits.", name=f.name, n=f.digits)
                value = digits
            else:
                if not ok or len(digits) > 13 or int(digits) > MAX_WHOLE:
                    raise BookingError("{name}: enter a whole number.", name=f.name)
                value = int(digits)
        out.append({"key": f.key, "name": f.name, "value": value})
    return out
