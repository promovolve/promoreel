from pathlib import Path

import pytest

from promoreel.media import Media


def test_a_write_cut_short_is_not_kept_as_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = Media(tmp_path, "http://media.test")
    real = Path.write_bytes

    def cut_short(self: Path, data: bytes) -> int:
        real(self, data[:3])
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", cut_short)
    with pytest.raises(OSError):
        m.put(b"TTF-brand", "ttf")
    monkeypatch.undo()
    url = m.put(b"TTF-brand", "ttf")
    assert (tmp_path / "assets" / url.rsplit("/", 1)[1]).read_bytes() == b"TTF-brand"


def test_stored_accepts_own_addresses() -> None:
    from promoreel.media import Media
    from promoreel.r2 import R2

    n = "a" * 64
    o = "https://app.example"
    cdn = R2(object(), "b", "https://cdn.example")
    disk, r2 = Media(Path("."), o + "/"), Media(Path("."), o, r2=cdn)
    own = [f"/media/assets/{n}.mp4", f"{o}/media/assets/{n}.mp4"]
    for m in (disk, r2):
        for ext in ("png", "jpeg", "woff2", "mp4"):
            assert m.stored(f"/media/assets/{n}.{ext}") == f"/media/assets/{n}.{ext}"
        assert [m.stored(s) for s in own] == [f"/media/assets/{n}.mp4"] * 2
        for bad in (
            f"/media/assets/{'A' * 64}.mp4",
            f"/media/assets/{n}.MP4",
            f"/media/assets/{n}.mp4#x",
            f"/media/assets/{n}.mp4?x=1",
            f"/media/other/{n}.mp4",
            f"/media/assets/../{n}.mp4",
            f"{o}.evil/media/assets/{n}.mp4",
            f"http://app.example/media/assets/{n}.mp4",
        ):
            assert m.stored(bad) is None, bad
    assert r2.stored(f"https://cdn.example/assets/{n}.mp4") == f"/media/assets/{n}.mp4"
    assert disk.stored(f"https://cdn.example/assets/{n}.mp4") is None


def test_a_font_licence_on_r2_is_not_written_again(tmp_path: Path) -> None:
    from promoreel.r2 import R2
    from test_assets import Stub

    stub = Stub()
    key = "assets/" + "a" * 64 + ".ttf.OFL.txt"
    Media(
        tmp_path / "one", "http://media.test", r2=R2(stub, "bkt", "https://cdn.example")
    ).put_licence("a" * 64 + ".ttf", "SIL Open Font License: the real text")
    assert stub.objects[key][0] == b"SIL Open Font License: the real text"
    # another pod (its own disk) is handed other text for the same font
    Media(
        tmp_path / "two", "http://media.test", r2=R2(stub, "bkt", "https://cdn.example")
    ).put_licence("a" * 64 + ".ttf", "SIL Open Font License, but not the font's")
    assert stub.objects[key][0] == b"SIL Open Font License: the real text"
    assert [c[0] for c in stub.calls].count("put_object") == 1


def test_delete_removes_a_file_and_its_licence_on_disk_and_r2(tmp_path: Path) -> None:
    from promoreel.r2 import R2
    from test_assets import Stub

    stub = Stub()
    m = Media(tmp_path, "http://media.test", r2=R2(stub, "bkt", "https://cdn.example"))
    font = b"\x00\x01\x00\x00font"
    name = m.put(font, "ttf").rsplit("/", 1)[1]
    m.put_licence(name, "SIL Open Font License")
    other = m.put(b"\x89PNG\r\n\x1a\nkept", "png").rsplit("/", 1)[1]
    m.delete(name)
    m.delete(name)  # already gone: nothing to do
    assert [p.name for p in (tmp_path / "assets").iterdir()] == [other]
    assert list(stub.objects) == [f"assets/{other}"]
