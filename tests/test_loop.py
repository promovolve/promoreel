from typing import Any

from promoreel.loop import build_loop

B, o = {"booking": "b"}, [{"n": i} for i in range(1, 13)]


def test_build_loop() -> None:
    loop = build_loop([B], o, 6)
    assert [e.get("booking") or e["n"] for e in loop] == [
        *("b", 1, 2, 3, 4, 5),
        *("b", 6, 7, 8, 9, 10),
        *("b", 11, 12, 1, 2, 3),
    ]
    assert build_loop([B], [], 6) == [B]
    assert build_loop([], [], 6) == []
    assert build_loop([], o[:2], 6) == [o[0], o[1]]  # no bookings: just the own items
    assert build_loop([B] * 7, o, 6)[:7] == [B] * 7  # more bookings than positions: no own
    assert len(build_loop([B], o * 30, 6)) == 300


def test_booked_ads_are_spread_through_the_loop() -> None:
    a, c, w = {"booking": "a"}, {"booking": "c"}, {"widget": "weather"}
    assert build_loop([a, c], [w], 10) == [a, w, w, w, w, c, w, w, w, w]
    assert build_loop([a, B, c], o[:5], 8) == [a, o[0], B, o[1], o[2], c, o[3], o[4]]
    assert build_loop([a, B, c], o[:1], 4) == [a, B, c, o[0]]


def test_a_truncated_list_ends_on_a_whole_loop():
    loop = build_loop([B], o * 30, 7)
    assert len(loop) % 7 == 0 and loop[-7]["booking"] == "b"


def turns(name: str, *ns: str) -> dict[str, Any]:
    return {"booking": name, "turns": [{"booking": name, "n": n} for n in ns]}


def test_a_set_takes_even_turns_loop_by_loop() -> None:
    r = turns("r", "x", "y")

    def show(loop: list[dict[str, Any]]) -> list[Any]:
        return [e["n"] for e in loop]

    assert show(build_loop([r], o[:4], 3)) == ["x", 1, 2, "y", 3, 4]
    assert show(build_loop([r], o[:6], 3)) == ["x", 1, 2, "y", 3, 4, "x", 5, 6, "y", 1, 2]
    assert show(build_loop([r], [], 3)) == ["x", "y"]
    b = {"booking": "b", "n": "b"}
    assert show(build_loop([r, b], o[:4], 4)) == ["x", 1, "b", 2, "y", 3, "b", 4]
    two = build_loop([r, turns("s", "p", "q", "w")], [], 2)
    assert show(two) == ["x", "p", "y", "q", "x", "w", "y", "p", "x", "q", "y", "w"]
    assert all("turns" not in e for e in two)


def test_only_the_loops_that_fit_are_built() -> None:
    class Counted(list[dict[str, Any]]):
        reads = 0

        def __getitem__(self, i: Any) -> Any:
            Counted.reads += 1
            return super().__getitem__(i)

    r, s = turns("r", *"abcdefg"), turns("s", *"hijklmnopqr")  # 7 and 11: 77 loops to come round
    r["turns"], s["turns"] = Counted(r["turns"]), Counted(s["turns"])
    loop = build_loop([r, s], [], 2, cap=20)
    assert [e["n"] for e in loop[:4]] == ["a", "h", "b", "i"] and len(loop) == 20
    assert Counted.reads == 20  # ten loops' worth, not 77
