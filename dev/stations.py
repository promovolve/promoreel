"""Rebuilds src/promoreel/static/stations.json, the stations the venue search knows:
[name, latitude, longitude] each. About once a year: python dev/stations.py N02-25_GML.zip

Source: 「国土数値情報（鉄道データ）」（国土交通省）, 2025 edition (as of 2025-12-31), CC BY 4.0,
https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2025.html, edited by this script: each
station's platforms become one point. The search's map carries the credit (design/src/map)."""

import json
import sys
import zipfile
from pathlib import Path
from typing import Any

OUT = Path(__file__).parent.parent / "src/promoreel/static/stations.json"


def build(path: Path) -> list[list[Any]]:
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith("_Station.geojson"))
        features = json.loads(z.read(name).decode("utf-8-sig"))["features"]
    points: dict[tuple[str, str], list[list[float]]] = {}
    for f in features:
        p = f["properties"]  # the group: same-name stations within 300 m of each other
        points.setdefault((p["N02_005"], p["N02_005g"]), []).extend(f["geometry"]["coordinates"])

    def mean(at: list[list[float]], i: int) -> float:
        return round(sum(p[i] for p in at) / len(at), 5)

    return sorted([name, mean(at, 1), mean(at, 0)] for (name, _), at in points.items())


if __name__ == "__main__":
    rows = ",\n".join(
        json.dumps(s, ensure_ascii=False, separators=(",", ":")) for s in build(Path(sys.argv[1]))
    )
    OUT.write_text(f"[{rows}]\n")
