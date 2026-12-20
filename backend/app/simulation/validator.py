"""Authoritative validator for user-submitted simulation Parameter_Settings.

Pure functions, no I/O. The configuration schema (``SimulationParameterDef``) only
enforces a non-strict ordering on shipped defaults; this module applies the strict
run-time rule of Requirement 10.1:

    min <= critical_low < warning_low < target < warning_high < critical_high <= max

Every violation carries a machine-readable ``code`` plus ``params`` so the dashboard
can render a translated message. One violation is returned per violated rule.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any

from app.config.schema import SIM_PARAM_ORDER, SimulationParameterDef, SystemConfig

PARAMETERS: tuple[str, ...] = ("ph", "temperature", "oxygen", "flow")

# Fields a submission must provide for each parameter.
REQUIRED_FIELDS: tuple[str, ...] = ("initial", *SIM_PARAM_ORDER)
# Fields a submission may provide; checked when present.
OPTIONAL_FIELDS: tuple[str, ...] = ("significant_change",)

# Adjacent links of the ordering chain and whether each link is strict.
ORDER_LINKS: tuple[tuple[str, str, bool], ...] = (
    ("min", "critical_low", False),
    ("critical_low", "warning_low", True),
    ("warning_low", "target", True),
    ("target", "warning_high", True),
    ("warning_high", "critical_high", True),
    ("critical_high", "max", False),
)

# Violation codes (stable; used as translation keys by the dashboard).
CONFIG_NOT_AVAILABLE = "config_not_available"
PARAMETER_MISSING = "parameter_missing"
UNKNOWN_PARAMETER = "unknown_parameter"
PARAMETER_NOT_CONFIGURED = "parameter_not_configured"
INVALID_PARAMETER_SETTINGS = "invalid_parameter_settings"
VALUE_MISSING = "value_missing"
NOT_A_NUMBER = "not_a_number"
NOT_FINITE = "not_finite"
NOT_POSITIVE = "not_positive"
ORDER_VIOLATION = "order_violation"
INITIAL_OUT_OF_RANGE = "initial_out_of_range"
OUTSIDE_HARD_BOUNDS = "outside_hard_bounds"

CODES: tuple[str, ...] = (
    CONFIG_NOT_AVAILABLE,
    PARAMETER_MISSING,
    UNKNOWN_PARAMETER,
    PARAMETER_NOT_CONFIGURED,
    INVALID_PARAMETER_SETTINGS,
    VALUE_MISSING,
    NOT_A_NUMBER,
    NOT_FINITE,
    NOT_POSITIVE,
    ORDER_VIOLATION,
    INITIAL_OUT_OF_RANGE,
    OUTSIDE_HARD_BOUNDS,
)


@dataclass(frozen=True)
class Violation:
    """One violated rule. ``parameter``/``field`` are None when not applicable."""

    parameter: str | None
    field: str | None
    code: str
    params: dict[str, Any] = dc_field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "parameter": self.parameter,
            "field": self.field,
            "code": self.code,
            "params": dict(self.params),
        }


# ---- pure ordering predicate -----------------------------------------------------


def order_violations(values: Mapping[str, float]) -> list[tuple[str, str, bool]]:
    """Return the ordering links that fail for ``values``.

    Only links where both ends are present finite numbers are evaluated, so callers
    can report ordering problems alongside missing or non-finite values.
    """
    failed: list[tuple[str, str, bool]] = []
    for lo_name, hi_name, strict in ORDER_LINKS:
        lo, hi = values.get(lo_name), values.get(hi_name)
        if not (_is_finite_number(lo) and _is_finite_number(hi)):
            continue
        ok = lo < hi if strict else lo <= hi
        if not ok:
            failed.append((lo_name, hi_name, strict))
    return failed


def ordering_holds(values: Mapping[str, float]) -> bool:
    """True iff every chain value is a finite number and the strict ordering holds."""
    if not all(_is_finite_number(values.get(n)) for n in SIM_PARAM_ORDER):
        return False
    return not order_violations(values)


# ---- validator -------------------------------------------------------------------


def validate(settings: Mapping[str, Any], cfg: SystemConfig) -> list[Violation]:
    """Validate submitted Parameter_Settings against the active configuration.

    ``settings`` maps parameter key -> mapping of field -> value (or an object with
    ``model_dump()``). Extra fields inside a parameter (for example a read-only
    ``unit``) are ignored. Returns an empty list when the settings are valid.
    """
    settings_map = _as_mapping(settings)
    if settings_map is None:
        return [Violation(None, None, INVALID_PARAMETER_SETTINGS, {})]

    violations: list[Violation] = []
    configured = cfg.simulation_parameters
    if configured is None:
        violations.append(Violation(None, None, CONFIG_NOT_AVAILABLE, {}))

    for name in PARAMETERS:
        if name not in settings_map:
            violations.append(Violation(name, None, PARAMETER_MISSING, {}))
            continue
        definition = getattr(configured, name) if configured is not None else None
        violations.extend(_validate_parameter(name, settings_map[name], definition))

    for name in sorted(str(k) for k in settings_map if k not in PARAMETERS):
        violations.append(Violation(name, None, UNKNOWN_PARAMETER, {}))
    return violations


def _validate_parameter(
    name: str, raw: Any, definition: SimulationParameterDef | None
) -> list[Violation]:
    out: list[Violation] = []

    hard_min = definition.min if definition is not None else None
    hard_max = definition.max if definition is not None else None
    if definition is not None and (hard_min is None or hard_max is None):
        missing = [f for f, v in (("min", hard_min), ("max", hard_max)) if v is None]
        out.append(Violation(name, None, PARAMETER_NOT_CONFIGURED, {"missing_fields": missing}))

    values_map = _as_mapping(raw)
    if values_map is None:
        out.append(Violation(name, None, INVALID_PARAMETER_SETTINGS, {}))
        return out

    values: dict[str, float] = {}
    for f in (*REQUIRED_FIELDS, *OPTIONAL_FIELDS):
        if f not in values_map or values_map[f] is None:
            if f in REQUIRED_FIELDS:
                out.append(Violation(name, f, VALUE_MISSING, {}))
            continue
        v = values_map[f]
        if not _is_number(v):
            out.append(Violation(name, f, NOT_A_NUMBER, {"type": type(v).__name__}))
            continue
        if not math.isfinite(v):
            out.append(Violation(name, f, NOT_FINITE, {"value": str(float(v))}))
            continue
        values[f] = float(v)

    sig = values.get("significant_change")
    if sig is not None and sig <= 0:
        out.append(Violation(name, "significant_change", NOT_POSITIVE, {"value": sig}))

    for lo_name, hi_name, strict in order_violations(values):
        out.append(
            Violation(
                name,
                lo_name,
                ORDER_VIOLATION,
                {
                    "value": values[lo_name],
                    "other_field": hi_name,
                    "other_value": values[hi_name],
                    "relation": "<" if strict else "<=",
                },
            )
        )

    initial, lo, hi = values.get("initial"), values.get("min"), values.get("max")
    if initial is not None and lo is not None and hi is not None and not (lo <= initial <= hi):
        out.append(
            Violation(name, "initial", INITIAL_OUT_OF_RANGE, {"value": initial, "min": lo, "max": hi})
        )

    if hard_min is not None and hard_max is not None:
        for f in ("min", "max"):
            v = values.get(f)
            if v is not None and not (hard_min <= v <= hard_max):
                out.append(
                    Violation(
                        name,
                        f,
                        OUTSIDE_HARD_BOUNDS,
                        {"value": v, "hard_min": hard_min, "hard_max": hard_max},
                    )
                )
    return out


# ---- helpers ---------------------------------------------------------------------


def _as_mapping(obj: Any) -> Mapping[str, Any] | None:
    if isinstance(obj, Mapping):
        return obj
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        result = dump()
        return result if isinstance(result, Mapping) else None
    return None


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_finite_number(v: Any) -> bool:
    return _is_number(v) and math.isfinite(v)
