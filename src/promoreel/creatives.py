"""A creative ingested from a Cuelay export: the creative JSON from overlay.html, with its fonts
and images stored by hash, and the video, click-through and AdParameters from one VAST tag.
The export is the operator's own files; the element still checks the creative (parseCreative)."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from promoreel.answers import CARD
from promoreel.i18n import TemplateError
from promoreel.media import Media, as_obj, map_srcs

# Cuelay's own rule for export assets (src/export/export.ts), plus .ttf for its subset fonts.
HTTP = ("http://", "https://")
ASSET = re.compile(r"assets/[\w.-]+\.(png|jpe?g|webp|svg|woff2|ttf)", re.IGNORECASE)


class IngestError(TemplateError):
    """An ad that can't be stored: an English template and its values (see TemplateError)."""


@dataclass(frozen=True)
class Creative:
    sha256: str
    video_url: str
    click_through: str | None
    ad_parameters: str
    creative: dict[str, Any]


class _CreativeScript(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.inside = False
        self.text: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.inside = tag == "script" and ("id", "cuelay-creative") in attrs

    def handle_data(self, data: str) -> None:
        if self.inside:
            self.text = (self.text or "") + data

    def handle_endtag(self, tag: str) -> None:
        self.inside = False


def _read_creative(overlay_html: str, name: str) -> dict[str, Any]:
    p = _CreativeScript()
    p.feed(overlay_html)
    try:
        c = json.loads(p.text or "")
    except json.JSONDecodeError:
        raise IngestError(f"{name}: no cuelay-creative JSON in it") from None
    if not isinstance(c, dict):
        raise IngestError(f"{name}: the creative is not an object")
    check_creative(c, name)  # pyright: ignore[reportUnknownArgumentType]
    return c  # pyright: ignore[reportUnknownVariableType]


def check_creative(c: dict[str, Any], name: str) -> None:
    layers = c.get("layers")
    for n, layer in enumerate(cast(list[Any], layers) if isinstance(layers, list) else []):
        lid = as_obj(layer).get("id")
        if as_obj(as_obj(layer).get("content")).get("kind") == "card" and not (
            isinstance(lid, str) and CARD.fullmatch(lid)
        ):
            raise IngestError(
                "{name}: layers[{n}].id {lid}: a question card's id must be letters, "
                "digits, - or _ (64 at most), or the answer link can't count its answers",
                name=name,
                n=n,
                lid=repr(lid),
            )


def _read_vast(vast_xml: str, name: str) -> tuple[str, str | None, str]:
    try:
        root = ET.fromstring(vast_xml)
    except ET.ParseError as e:
        raise IngestError(f"{name}: not XML ({e})") from None
    mp4 = next((m for m in root.iter("MediaFile") if m.get("type") == "video/mp4"), None)
    video = (mp4.text or "").strip() if mp4 is not None else ""
    if not video:
        raise IngestError(f"{name}: no video/mp4 MediaFile")
    # The element refuses anything else, so a booking with one would never play.
    if not video.startswith(HTTP):
        raise IngestError(f"{name}: the MediaFile is not an http(s) URL: {video!r}")
    el = root.find(".//ClickThrough")
    click = (el.text or "").strip() or None if el is not None else None
    if click and not click.startswith(HTTP):
        raise IngestError(f"{name}: the ClickThrough is not an http(s) URL: {click!r}")
    params = root.find(".//AdParameters")
    return video, click, (params.text or "").strip() if params is not None else ""


def _store(src: Any, where: str, base: Path, media: Media) -> Any:
    if isinstance(src, str) and src.startswith(HTTP):
        return src
    if not isinstance(src, str) or not ASSET.fullmatch(src):
        raise IngestError(f"{where}: must be an http(s) URL or assets/<name>, not {src!r}")
    try:
        data = (base / src).read_bytes()
    except OSError:
        raise IngestError(f"{where}: {src} is not in the export") from None
    return media.put(data, src.rsplit(".", 1)[1])


_COLS = "sha256, video_url, click_through, ad_parameters, creative"


async def ingest(
    conn: AsyncConnection, media: Media, overlay_html: Path, vast_xml: Path
) -> Creative:
    base = overlay_html.parent
    return await ingest_parts(
        conn,
        overlay_html.read_text(encoding="utf-8"),
        vast_xml.read_text(encoding="utf-8"),
        lambda src, where: _store(src, where, base, media),
        (str(overlay_html), str(vast_xml)),
    )


async def ingest_parts(
    conn: AsyncConnection,
    overlay_html: str,
    vast_xml: str,
    put: Callable[[Any, str], Any],
    names: tuple[str, str],
) -> Creative:
    """The checks and the insert, from texts; put(src, where) gives a file source's stored path
    or raises IngestError. `names` are what the errors call the overlay and the VAST."""
    # ponytail: the video stays at the VAST's MediaFile URL, for screens too; re-host it with
    # ffmpeg later, with money and settlement, when a screen mustn't depend on an advertiser's host
    video, click, params = _read_vast(vast_xml, names[1])  # first: a bad tag stores no files
    creative = map_srcs(_read_creative(overlay_html, names[0]), put)
    return await store(conn, video, click, params, creative)


async def store(
    conn: AsyncConnection, video: str, click: str | None, params: str, creative: dict[str, Any]
) -> Creative:
    """The hash and the insert (the same creative is stored once)."""
    record = {"video": video, "click": click, "params": params, "creative": creative}
    sha = hashlib.sha256(
        json.dumps(record, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    await conn.execute(
        f"insert into creatives ({_COLS}) values (%s, %s, %s, %s, %s) "
        "on conflict (sha256) do nothing",
        (sha, video, click, params, Jsonb(creative)),
    )
    return Creative(sha, video, click, params, creative)


async def get_creative(conn: AsyncConnection, sha256: str) -> Creative | None:
    cur = await conn.execute(f"select {_COLS} from creatives where sha256 = %s", (sha256,))
    row = await cur.fetchone()
    return Creative(*row) if row else None
