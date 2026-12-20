"""A Cuelay export on disk, as Cuelay's exporter writes it (src/export/overlay-html.ts)."""

import json
from pathlib import Path
from typing import Any

MP4 = "https://cdn.example/clip.mp4"


def vast(
    mp4: str | None = MP4,
    click: str = "https://advertiser.example/",
    params: str = '{"skipOffset":5}',
) -> str:
    media = f'<MediaFile type="video/mp4"><![CDATA[{mp4}]]></MediaFile>' if mp4 else ""
    return (
        '<?xml version="1.0"?><VAST version="4.2"><Ad><InLine><Creatives><Creative><Linear>'
        f"<AdParameters><![CDATA[{params}]]></AdParameters>"
        f"<VideoClicks><ClickThrough><![CDATA[{click}]]></ClickThrough></VideoClicks>"
        f"<MediaFiles>{media}</MediaFiles></Linear></Creative></Creatives></InLine></Ad></VAST>"
    )


def creative(**over: Any) -> dict[str, Any]:
    c: dict[str, Any] = {
        "version": 1,
        "frame": {"width": 640, "height": 360},
        "fonts": [{"family": "Brand", "src": "assets/font-brand-0a1b2c3d.ttf"}],
        "layers": [
            {
                "id": "logo",
                "content": {"kind": "image", "src": "assets/logo.png", "fit": "contain"},
            },
            {"id": "cdn", "content": {"kind": "image", "src": "https://cdn.example/x.png"}},
            {"id": "t", "content": {"kind": "text", "text": "Hello"}},
        ],
        "events": [],
    }
    c.update(over)
    return c


def make_export(
    root: Path,
    c: dict[str, Any] | None = None,
    assets: dict[str, bytes] | None = None,
    vast_xml: str | None = None,
    script: bool = True,
) -> tuple[Path, Path]:
    """Writes overlay.html, vast/t1.xml and the assets; returns (overlay.html, vast/t1.xml)."""
    c = creative() if c is None else c
    if assets is None:
        assets = {"assets/logo.png": b"PNG-logo", "assets/font-brand-0a1b2c3d.ttf": b"TTF-brand"}
    for name, data in assets.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    body = json.dumps(c).replace("<", "\\u003c")
    tag = f'<script type="application/json" id="cuelay-creative">{body}</script>' if script else ""
    overlay = root / "overlay.html"
    overlay.write_text(f"<!DOCTYPE html><html><body>{tag}<script>var x;</script></body></html>")
    (root / "vast").mkdir(exist_ok=True)
    tag_xml = root / "vast" / "t1.xml"
    tag_xml.write_text(vast() if vast_xml is None else vast_xml)
    return overlay, tag_xml
