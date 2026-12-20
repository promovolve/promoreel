"""Files the creatives point at (fonts, images), stored by sha256 and served at /media."""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable
from typing import Any, cast

from promoreel.assets import EXTS
from promoreel.r2 import R2

MEDIA = "/media/"
_STORED = re.compile(r"[0-9a-f]{64}\.(png|jpe?g|webp|svg|woff2|ttf|mp4)")


@dataclass(frozen=True)
class Media:
    root: Path
    base_url: (
        str  # where browsers reach this app, like "https://promoreel.example"; "" to only store
    )
    r2: R2 | None = None  # when on, files are also written to the bucket, and served from it

    def put(self, data: bytes, ext: str) -> str:
        """Stores `data` as assets/<sha256>.<ext> (once) and returns its path, /media/assets/...;
        the origin is added when served (`absolute`), so the app can move without its creatives."""
        ext = ext.lower()
        name = f"{hashlib.sha256(data).hexdigest()}.{ext}"
        return self._store(name, data, EXTS.get(ext, "application/octet-stream"))

    def put_licence(self, font: str, text: str) -> str:
        """Stores a font's licence as assets/<font>.OFL.txt (once); returns its path."""
        return self._store(f"{font}.OFL.txt", text.encode(), "text/plain; charset=utf-8")

    def _store(self, name: str, data: bytes, content_type: str) -> str:
        """assets/`name` on disk (once) and in the bucket, if on; its /media/ path."""
        path = self.root / "assets" / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            # Written aside and moved into place: a write cut short must not keep the name.
            tmp = path.with_name(f".{name}.{os.getpid()}.tmp")
            try:
                tmp.write_bytes(data)
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        # once in the bucket too: what is there (a font's licence) is never replaced
        if self.r2 and self.r2.head(f"assets/{name}") is None:
            self.r2.put(f"assets/{name}", data, content_type)
        return f"{MEDIA}assets/{name}"

    def put_file(self, tmp: Path, sha256: str, ext: str) -> str:
        """Moves `tmp` to assets/<sha256>.<ext>, or deletes it if that exists; returns its path."""
        name = f"{sha256}.{ext.lower()}"
        path = self.root / "assets" / name
        if path.exists():
            tmp.unlink(missing_ok=True)
        else:
            os.replace(tmp, path)
        return f"{MEDIA}assets/{name}"

    def delete(self, name: str) -> None:
        """Deletes assets/`name` and a font's licence beside it, on disk and in the bucket."""
        for n in (name, f"{name}.OFL.txt"):
            (self.root / "assets" / n).unlink(missing_ok=True)
            if self.r2:
                self.r2.delete(f"assets/{n}")

    def url(self, src: Any) -> Any:
        """A /media/ path as a URL at the R2 public URL or this origin; else as is."""
        if not (isinstance(src, str) and src.startswith(MEDIA)):
            return src
        if self.r2:
            return f"{self.r2.public_url}/{src[len(MEDIA) :]}"
        return f"{self.base_url.rstrip('/')}{src}"

    def stored(self, src: str) -> str | None:
        """`src` as the /media/assets/<name> path when it is one of this app's own stored files,
        by path, by its absolute address (with R2 on too: disk-era projects hold it) or, with R2
        on, by its R2 address; else None."""
        prefixes = [f"{MEDIA}assets/", f"{self.base_url.rstrip('/')}{MEDIA}assets/"]
        if self.r2:
            prefixes.append(f"{self.r2.public_url}/assets/")
        for prefix in prefixes:
            name = src[len(prefix) :]
            if src.startswith(prefix) and _STORED.fullmatch(name):
                return f"{MEDIA}assets/{name}"
        return None

    def absolute(self, creative: Any) -> dict[str, Any]:
        """A copy of a stored creative whose /media/ paths are URLs at this app's origin."""
        return map_srcs(creative, lambda src, _: self.url(src))


def map_srcs(creative: Any, f: Callable[[Any, str], Any]) -> dict[str, Any]:
    """A copy of `creative`, each file source (image layers', fonts') replaced by f(src, where)."""
    c = as_obj(json.loads(json.dumps(creative)))
    layers: list[Any] = c.get("layers") or []
    for n, layer in enumerate(layers):
        content = as_obj(as_obj(layer).get("content"))
        if content.get("kind") == "image":
            content["src"] = f(content.get("src"), f"layers[{n}].content.src")
    fonts: list[Any] = c.get("fonts") or []
    for n, font in enumerate(fonts):
        if isinstance(font, dict):
            as_obj(font)["src"] = f(as_obj(font).get("src"), f"fonts[{n}].src")
    return c


def as_obj(x: Any) -> dict[str, Any]:
    """`x` if it's a JSON object, else an empty one (so lookups find nothing)."""
    return cast(dict[str, Any], x) if isinstance(x, dict) else {}
