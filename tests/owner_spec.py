"""The owner API's published spec (static/owner-api.json), and a check of real replies on it."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator, FormatChecker

import promoreel

FILE = Path(promoreel.__file__).parent / "static" / "owner-api.json"
SPEC: dict[str, Any] = json.loads(FILE.read_text())
BASE: str = SPEC["servers"][0]["url"]


def _closed(node: Any) -> Any:
    """The schema refusing fields it doesn't name: a reply's new field must reach the spec."""
    if isinstance(node, list):
        return [_closed(n) for n in node]  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {k: _closed(v) for k, v in node.items()}  # pyright: ignore[reportUnknownVariableType]
    if out.get("type") == "object" and "properties" in out:
        out.setdefault("additionalProperties", False)
    return out


FORMATS = FormatChecker()


@FORMATS.checks("date-time", ValueError)
def _has_an_offset(value: object) -> bool:
    return not isinstance(value, str) or datetime.fromisoformat(value).tzinfo is not None


COMPONENTS = _closed(SPEC["components"])


def valid(schema: dict[str, Any], body: object) -> None:
    whole = {**_closed(schema), "components": COMPONENTS}
    Draft202012Validator(whole, format_checker=FORMATS).validate(body)  # pyright: ignore[reportUnknownMemberType]


async def check(r: httpx.Response) -> None:
    """An httpx response hook: every /owner reply is one the spec names."""
    path = r.request.url.path
    if not path.startswith("/owner/"):
        return
    await r.aread()
    assert r.headers["content-type"] == "application/json", path
    assert r.headers["cache-control"] == "no-store", path
    for template, item in SPEC["paths"].items():
        pattern = BASE + re.sub(r"\{\w+\}", "[^/]+", template)
        op = item.get(r.request.method.lower())
        if op and re.fullmatch(pattern, path):
            break
    else:  # an address or a method the API doesn't have
        assert r.status_code in (404, 405)
        return valid({"$ref": "#/components/schemas/Error"}, r.json())
    said = op["responses"][str(r.status_code)]
    if "$ref" in said:
        said = SPEC["components"]["responses"][said["$ref"].rsplit("/", 1)[1]]
    valid(said["content"]["application/json"]["schema"], r.json())
    for name in said.get("headers", {}):
        assert name in r.headers
    if r.status_code >= 400:  # the status's description names its codes
        assert f"{r.json()['code']}:" in said["description"]
