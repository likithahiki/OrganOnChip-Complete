"""Pure history downsampling for the Live Monitor charts (Requirement 13.4, Property 22).

Algorithm: bucketed min/max.

* A series with at most ``max_points`` points is returned unchanged (as a new list).
* Otherwise the first and last points are always kept. The interior points are split into
  ``(max_points - 2) // 2`` contiguous, near-equal buckets in time order, and each bucket
  contributes its minimum and maximum point (one point when they coincide), emitted in their
  original order. Spikes and dips therefore survive downsampling, which matters for a chart
  whose purpose is to show threshold crossings.
* The result never has more than ``max_points`` points and keeps the input order.

No I/O here; the function works on any sequence of points given a value accessor.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TypeVar

P = TypeVar("P")

MAX_POINTS = 2000


def _default_value(point) -> float:
    return point[1]


def downsample(points: Sequence[P], max_points: int = MAX_POINTS,
               value: Callable[[P], float] = _default_value) -> list[P]:
    """Return at most ``max_points`` points of ``points`` keeping the first and last.

    ``value`` extracts the numeric value used for the per-bucket min/max (default: ``p[1]``).
    Raises ``ValueError`` when ``max_points < 2`` (first and last could not both be kept).
    """
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    n = len(points)
    if n <= max_points:
        return list(points)
    buckets = (max_points - 2) // 2
    out: list[P] = [points[0]]
    interior = n - 2  # > max_points - 2 >= 2 * buckets, so every bucket is non-empty
    for b in range(buckets):
        lo = 1 + (b * interior) // buckets
        hi = 1 + ((b + 1) * interior) // buckets
        i_min = i_max = lo
        v_min = v_max = value(points[lo])
        for i in range(lo + 1, hi):
            v = value(points[i])
            if v < v_min:
                i_min, v_min = i, v
            if v > v_max:
                i_max, v_max = i, v
        for i in sorted({i_min, i_max}):
            out.append(points[i])
    out.append(points[-1])
    return out
