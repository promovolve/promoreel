"""A screen's loop: the booked ads spread evenly, the owner's own content between them."""

from math import ceil, lcm
from typing import Any

LOOP_MAX = 20  # places


def loop_length(ads: int, every: int) -> int:
    """The places of a loop sold to `ads` advertisers, the owner's own after every `every` ads."""
    return ads + ceil(ads / every)


def most_ads(every: int) -> int:
    """The most advertisers whose loop stays within LOOP_MAX."""
    return max(a for a in range(1, LOOP_MAX) if loop_length(a, every) <= LOOP_MAX)


def build_loop(
    booked: list[dict[str, Any]], own: list[dict[str, Any]], positions: int, cap: int = 300
) -> list[dict[str, Any]]:
    """Each loop is the booked list, in order and evenly spaced from its start, with the next
    free-many own items round-robin in the positions between. The player resumes by position, so
    bookings repeat once per loop; no bookings: own items once. A booking with `turns` plays the
    next of them each loop, over enough loops for every set to come round evenly."""
    if not booked:
        return own[:cap]
    free = max(positions - len(booked), 0) if own else 0
    rot = lcm(*(len(b.get("turns", [b])) for b in booked))
    loops = rot * ceil(ceil(len(own) / free) / rot) if free else rot
    size = len(booked) + free
    loops = min(loops, max(1, cap // size))  # only what the cap keeps
    out: list[dict[str, Any]] = []
    for k in range(loops):
        row = [own[(k * free + j) % len(own)] for j in range(free)]
        for i, b in enumerate(booked):
            row.insert(
                i * size // len(booked), b["turns"][k % len(b["turns"])] if "turns" in b else b
            )
        out += row
    return out[: cap - cap % size]  # end on a whole loop


def places(booked: int, own: int, length: int) -> list[int | None]:
    """What fills each place of the first loop, for a drawing: its index in build_loop's list, or
    None where the owner's content would play and there is none."""
    if not booked:
        return list(range(own)) or [None] * length
    if own:
        return list(range(max(length, booked)))
    return [e["i"] for e in build_loop([{"i": i} for i in range(booked)], [{"i": None}], length)]
