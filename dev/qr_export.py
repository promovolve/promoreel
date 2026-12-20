"""Writes a Cuelay export with a QR code, for the milestones' phone tests: Cuelay's probe creative
plus one QR layer, a "Coupon sent" layer shown on a member's scan, and the probe's VAST with a
ClickThrough the QR leads to.

    uv run python dev/qr_export.py ~/cuelay/probe/overlay.html ~/cuelay/probe/sample.xml OUT_DIR
"""

import json
import re
import sys
from pathlib import Path

overlay, vast, out = (Path(a).expanduser() for a in sys.argv[1:4])
page = overlay.read_text(encoding="utf-8")
found = re.search(
    r'(<script type="application/json" id="cuelay-creative">)(.*?)(</script>)', page, re.S
)
assert found, f"{overlay}: no cuelay-creative script"
creative = json.loads(found.group(2))
cta = next(layer for layer in creative["layers"] if layer["id"] == "cta")
side = 120
creative["layers"].append(
    {
        **{k: cta[k] for k in ("timing", "enter", "exit") if k in cta},
        "id": "qr",
        "name": "QR",
        "box": {
            "x": creative["frame"]["width"] - side - 16,
            "y": 16,
            "width": side,
            "height": side,
            "h": "end",
            "v": "start",
        },
        "style": {"fill": "#ffffff", "radius": 8},
        "content": {"kind": "qr", "color": "#000000", "background": "#ffffff"},
    }
)
# The member scan's reply (milestone 3): shown for 5 s when a logged-in scan reaches the screen.
creative["events"].append({"id": "scan", "type": "scanned", "duration": 5, "qr": "qr"})
creative["layers"].append(
    {
        **{k: cta[k] for k in ("enter", "exit", "style") if k in cta},
        "id": "coupon",
        "name": "Coupon sent",
        "timing": {"event": "scan"},
        "box": {"x": 200, "y": 150, "width": 240, "height": 60, "h": "center", "v": "center"},
        "content": {**cta["content"], "text": "Coupon sent ✓"},
    }
)
body = json.dumps(creative, ensure_ascii=False).replace("<", "\\u003c")
(out / "vast").mkdir(parents=True, exist_ok=True)
(out / "overlay.html").write_text(
    page[: found.start(2)] + body + page[found.end(2) :], encoding="utf-8"
)
xml = re.sub(
    r"<ClickThrough>.*?</ClickThrough>",
    "<ClickThrough><![CDATA[https://example.com/]]></ClickThrough>",
    vast.read_text(encoding="utf-8"),
    flags=re.S,
)
(out / "vast" / "t1.xml").write_text(xml, encoding="utf-8")
print(out / "overlay.html", out / "vast" / "t1.xml")
