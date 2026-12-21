"""A screen's loop: the booked ads spread evenly, the owner's own content between them."""

from math import ceil, lcm
from typing import Any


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
