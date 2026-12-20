"""Window statistics for one measurement."""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np


@dataclass
class WindowStats:
    count: int
    mean: float | None
    minimum: float | None
    maximum: float | None
    std: float | None
    latest: float | None
    latest_age_s: float | None
    slope_per_min: float | None
    completeness: float
    missing_ratio: float
    trend: str
    window_s: float

    def as_dict(self) -> dict:
        return asdict(self)


def compute_window_stats(
    t: np.ndarray,
    v: np.ndarray,
    now: float,
    window_s: float,
    expected_interval_s: float | None,
    n_sensors: int = 1,
) -> WindowStats:
    """t: epoch seconds (ascending), v: values. Only valid readings should be passed."""
    n = int(len(v))
    if n == 0:
        return WindowStats(0, None, None, None, None, None, None, None, 0.0, 1.0, "no_data", window_s)

    # Completeness is measured over the span the data could cover: from the first reading in the
    # window to now. A system that started 10 s ago is not "90% missing"; long absences are
    # reported separately by STALE_DATA / NO_DATA.
    span = window_s
    if n and expected_interval_s:
        span = min(window_s, max(expected_interval_s, now - float(t[0]) + expected_interval_s))
    if expected_interval_s and expected_interval_s > 0:
        expected = max(1.0, (span / expected_interval_s) * max(1, n_sensors))
        completeness = float(min(1.0, n / expected))
    else:
        completeness = 1.0

    slope = None
    trend = "insufficient_data"
    std = float(np.std(v, ddof=1)) if n > 1 else 0.0
    if n >= 3 and float(np.ptp(t)) > 0:
        slope_per_s = float(np.polyfit(t - t[0], v, 1)[0])
        slope = slope_per_s * 60.0
        change = abs(slope_per_s * float(np.ptp(t)))
        noise = std if std > 0 else 1e-12
        if change < noise:
            trend = "stable"
        else:
            trend = "rising" if slope_per_s > 0 else "falling"

    return WindowStats(
        count=n,
        mean=float(np.mean(v)),
        minimum=float(np.min(v)),
        maximum=float(np.max(v)),
        std=std,
        latest=float(v[-1]),
        latest_age_s=float(max(0.0, now - t[-1])),
        slope_per_min=slope,
        completeness=completeness,
        missing_ratio=float(1.0 - completeness),
        trend=trend,
        window_s=window_s,
    )
