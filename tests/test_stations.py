"""dev/stations.py: the station names and positions the venue search finds places by."""

import json
import runpy
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
STATIONS = ROOT / "src/promoreel/static/stations.json"


def _part(name: str, group: str, *points: tuple[float, float]) -> dict[str, object]:
    return {
        "properties": {"N02_005": name, "N02_005g": group},
        "geometry": {"type": "LineString", "coordinates": points},
    }


def test_a_stations_platforms_become_one_point(tmp_path: Path) -> None:
    features = [
        _part("渋谷", "1", (139.70, 35.65), (139.70, 35.67)),
        _part("渋谷", "1", (139.71, 35.66), (139.69, 35.66)),
        _part("府中", "2", (139.48, 35.67), (139.48, 35.67)),
        _part("府中", "3", (133.23, 34.56), (133.23, 34.56)),
    ]
    path = tmp_path / "n02.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("N02/UTF-8/N02_Station.geojson", json.dumps({"features": features}))
    assert runpy.run_path(str(ROOT / "dev/stations.py"))["build"](path) == [
        ["府中", 34.56, 133.23], ["府中", 35.67, 139.48], ["渋谷", 35.66, 139.7],
    ]  # fmt: skip


def test_the_shipped_file_has_the_stations_people_type() -> None:
    names = {n for n, _, _ in json.loads(STATIONS.read_text())}
    assert {"渋谷", "柏", "流山おおたかの森", "横浜", "大宮"} <= names
    assert STATIONS.stat().st_size < 600_000
