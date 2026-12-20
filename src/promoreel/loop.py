"""A screen's loop: the booked ads in their positions, the owner's own content in the rest."""

from math import ceil, lcm
from typing import Any


def build_loop(
    booked: list[dict[str, Any]], own: list[dict[str, Any]], positions: int, cap: int = 300
) -> list[dict[str, Any]]:
    """Each loop is the booked list, then the next free-many own items round-robin. The player
    resumes by position, so bookings repeat once per loop; no bookings: own items once. A booking
    with `turns` plays the next of them each loop, over enough loops for every set to come round
    evenly."""
    if not booked:
        return own[:cap]
    free = max(positions - len(booked), 0) if own else 0
    rot = lcm(*(len(b.get("turns", [b])) for b in booked))
    loops = rot * ceil(ceil(len(own) / free) / rot) if free else rot
    loops = min(loops, max(1, cap // (len(booked) + free)))  # only what the cap keeps
    out = [
        e
        for k in range(loops)
        for e in [b["turns"][k % len(b["turns"])] if "turns" in b else b for b in booked]
        + [own[(k * free + j) % len(own)] for j in range(free)]
    ]
    return out[: cap - cap % (len(booked) + free)]  # end on a whole loop
