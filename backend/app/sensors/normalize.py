"""Normalise a reading to its measurement unit and assign a quality status.

Conversions are applied only when an explicit rule exists in the configuration.
Readings outside a *validated* range become 'suspect' and are excluded from control.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.config.schema import MeasurementDef


@dataclass
class Normalized:
    value: float | None
    unit: str
    quality: str
    valid: bool
    detail: str | None = None


class UnitMismatch(Exception):
    pass


def normalize(value: float | None, unit: str, quality: str, m: MeasurementDef) -> Normalized:
    converted = value
    if unit != m.unit:
        rule = next((c for c in m.unit_conversions if c.from_unit == unit), None)
        if rule is None:
            raise UnitMismatch(
                f"unit '{unit}' does not match '{m.unit}' and no conversion rule is configured"
            )
        if value is not None:
            converted = value * rule.scale + rule.offset

    if quality != "ok":
        return Normalized(converted, m.unit, quality, False, f"device reported quality '{quality}'")
    if converted is None or not math.isfinite(converted):
        return Normalized(None, m.unit, "invalid", False, "missing or non-finite value")
    if m.valid_min is not None and converted < m.valid_min:
        return Normalized(converted, m.unit, "suspect", False, f"below validated minimum {m.valid_min}")
    if m.valid_max is not None and converted > m.valid_max:
        return Normalized(converted, m.unit, "suspect", False, f"above validated maximum {m.valid_max}")
    return Normalized(converted, m.unit, "ok", True)
