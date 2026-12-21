from typing import Any

from promoreel.loop import LOOP_MAX, build_loop, loop_length, most_ads, places
from promoreel.playlist import ITEMS_MAX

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


def test_the_owners_share_of_a_loop() -> None:
    assert [most_ads(k) for k in (1, 2, 3, 4)] == [10, 13, 15, 16]
    assert [loop_length(8, k) for k in (4, 2, 1)] == [10, 12, 16] and loop_length(16, 4) == 20


def test_sold_out_never_plays_more_ads_in_a_row_than_the_owner_chose() -> None:
    for k in (1, 2, 3, 4):
        for a in range(1, most_ads(k) + 1):
            n = loop_length(a, k)
            loop = build_loop([B] * a, o[:1], n)
            assert n <= LOOP_MAX and len(loop) == n and loop.count(B) == a
            row = "".join("a" if e is B else " " for e in loop * 2)  # going round included
            assert max(map(len, row.split())) <= k, (a, k)


def test_a_full_playlist_all_plays_however_much_is_sold() -> None:
    own = [{"n": i} for i in range(ITEMS_MAX)]
    for k in (1, 2, 3, 4):
        for a in range(1, most_ads(k) + 1):
            for sold in range(1, a + 1):
                loop = build_loop([B] * sold, own, loop_length(a, k))
                assert len({e["n"] for e in loop if e is not B}) == ITEMS_MAX, (k, a, sold)


def test_places_say_what_fills_the_first_loop() -> None:
    assert places(2, 3, 5) == [0, 1, 2, 3, 4]  # the list's own first loop
    assert places(2, 0, 5) == [0, None, 1, None, None]  # an empty playlist: where it would play
    assert places(0, 3, 5) == [0, 1, 2]  # nothing booked: the playlist alone
    assert places(0, 0, 3) == [None] * 3 and places(0, 0, 0) == []
    assert places(4, 0, 3) == places(4, 2, 3) == [0, 1, 2, 3]  # over-booked: every ad
