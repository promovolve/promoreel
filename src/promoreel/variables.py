"""Text variables: `{name}` in a creative's strings, filled per booking from AdParameters' `vars`.
Ported from Cuelay's src/creative/variables.ts."""

import json
import re
from typing import Any, cast

from promoreel.media import as_obj

NAME = re.compile(r"[^\W\d]\w*")  # letters of any script (お知らせ), digits and _, as Cuelay's
REF = re.compile(r"\{(" + NAME.pattern + r")\}")


def _strings(content: dict[str, Any]) -> list[str]:
    """The strings a viewer reads in one layer's content."""
    out: list[Any] = []
    match content.get("kind"):
        case "text" | "marquee":
            out = [content.get("text")]
        case "card":
            choices = content.get("choices")
            out = [content.get("question"), content.get("skip"), content.get("thanks")]
            out += cast(list[Any], choices) if isinstance(choices, list) else []
        case _:
            pass
    return [s for s in out if isinstance(s, str)]


def used(creative: Any) -> list[str]:
    """The variable names the creative's strings use: unique, sorted."""
    layers = as_obj(creative).get("layers")
    names: set[str] = set()
    for layer in cast(list[Any], layers) if isinstance(layers, list) else []:
        for s in _strings(as_obj(as_obj(layer).get("content"))):
            names.update(REF.findall(s))
    return sorted(names)


def defaults(ad_parameters: str) -> dict[str, str]:
    """The string values of AdParameters' `vars`; `{}` when it's unreadable."""
    try:
        v = as_obj(as_obj(json.loads(ad_parameters)).get("vars"))
    except ValueError:
        return {}
    return {k: x for k, x in v.items() if isinstance(x, str)}
