"""Configurable statistical and rule-based anomaly conditions.

Thresholds come from the configuration and are labelled with their basis
(engineering setting vs. validated limit). Nothing here encodes a biological value.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.analytics.descriptive import WindowStats
from app.config.schema import MeasurementDef


@dataclass
class Condition:
    code: str
    severity: str
    message: str
    details: dict = field(default_factory=dict)


def detect_conditions(
    m: MeasurementDef,
    stats: WindowStats,
    t: np.ndarray,
    v: np.ndarray,
    per_sensor_latest: dict[str, float],
    min_points: int,
) -> list[Condition]:
    out: list[Condition] = []
    unit = m.unit
    a = m.anomaly

    if stats.count == 0:
        out.append(Condition("NO_DATA", "info", f"No valid {m.display_name} readings in the analysis window"))
        return out

    if stats.latest_age_s is not None and stats.latest_age_s > m.stale_after_seconds:
        out.append(Condition("STALE_DATA", "warning",
                             f"{m.display_name} last valid reading is {stats.latest_age_s:.0f}s old "
                             f"(stale after {m.stale_after_seconds:.0f}s)",
                             {"age_s": stats.latest_age_s}))

    latest = stats.latest
    if latest is not None:
        basis = {"basis": m.limits_basis}
        if m.critical_low is not None and latest < m.critical_low:
            out.append(Condition("CRITICAL_LOW", "critical",
                                 f"{m.display_name} {latest:.{m.precision}f} {unit} below critical {m.critical_low}",
                                 basis))
        elif m.warning_low is not None and latest < m.warning_low:
            out.append(Condition("WARNING_LOW", "warning",
                                 f"{m.display_name} {latest:.{m.precision}f} {unit} below warning {m.warning_low}",
                                 basis))
        if m.critical_high is not None and latest > m.critical_high:
            out.append(Condition("CRITICAL_HIGH", "critical",
                                 f"{m.display_name} {latest:.{m.precision}f} {unit} above critical {m.critical_high}",
                                 basis))
        elif m.warning_high is not None and latest > m.warning_high:
            out.append(Condition("WARNING_HIGH", "warning",
                                 f"{m.display_name} {latest:.{m.precision}f} {unit} above warning {m.warning_high}",
                                 basis))

    if a.zscore_threshold is not None and len(v) >= max(min_points, 5):
        ref = v[:-1]
        sd = float(np.std(ref, ddof=1)) if len(ref) > 1 else 0.0
        if sd > 0:
            z = abs(float(v[-1]) - float(np.mean(ref))) / sd
            if z > a.zscore_threshold:
                out.append(Condition("SPIKE", "warning",
                                     f"{m.display_name} sudden change: z-score {z:.1f} > {a.zscore_threshold}",
                                     {"zscore": z, "basis": a.basis}))

    # Rate of change is only meaningful over a long enough span; over a few seconds it measures noise.
    if (a.max_rate_per_minute is not None and stats.slope_per_min is not None and len(v) >= min_points
            and float(np.ptp(t)) >= 60.0):
        if abs(stats.slope_per_min) > a.max_rate_per_minute:
            out.append(Condition("RAPID_CHANGE", "warning",
                                 f"{m.display_name} changing {stats.slope_per_min:+.2f} {unit}/min "
                                 f"(limit {a.max_rate_per_minute})",
                                 {"slope_per_min": stats.slope_per_min, "basis": a.basis}))

    if a.flatline_seconds is not None and len(v) >= min_points:
        cutoff = t[-1] - a.flatline_seconds
        recent = v[t >= cutoff]
        if len(recent) >= min_points and float(np.ptp(recent)) == 0.0 and t[-1] - t[0] >= a.flatline_seconds:
            out.append(Condition("FLATLINE", "warning",
                                 f"{m.display_name} has not changed for {a.flatline_seconds:.0f}s (stuck sensor?)",
                                 {"basis": a.basis}))

    if stats.completeness < a.min_completeness:
        out.append(Condition("DATA_GAP", "warning",
                             f"{m.display_name} data completeness {stats.completeness:.0%} "
                             f"(minimum {a.min_completeness:.0%})",
                             {"completeness": stats.completeness}))

    if a.max_sensor_disagreement is not None and len(per_sensor_latest) >= 2:
        spread = max(per_sensor_latest.values()) - min(per_sensor_latest.values())
        if spread > a.max_sensor_disagreement:
            out.append(Condition("SENSOR_DISAGREEMENT", "warning",
                                 f"{m.display_name} sensors disagree by {spread:.{m.precision}f} {unit}",
                                 {"per_sensor": per_sensor_latest, "basis": a.basis}))
    return out
