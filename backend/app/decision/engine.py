"""Rule-based decision engine.

Turns validated measurements (and, optionally, the forecast) into a *proposed*
actuator setting with a recorded reason, evidence, expected effect and
uncertainty. It never actuates; proposals still pass the safety interlocks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.config.schema import ActuatorDef, ControlRule, MeasurementDef, MeasurementTarget


@dataclass
class Decision:
    action: str                      # "propose" | "none"
    reason: str
    rule_id: str
    proposed_value: float | None = None
    current_value: float | None = None
    expected_effect: str = ""
    uncertainty: str = ""
    evidence: dict = field(default_factory=dict)
    alert: tuple[str, str, str] | None = None   # (code, severity, message)
    code: str = "NO_ACTION"                     # machine-readable outcome, e.g. WITHIN_TOLERANCE, PROPOSE


def evaluate_rule(
    rule: ControlRule,
    measurement: MeasurementDef,
    target: MeasurementTarget | None,
    actuator: ActuatorDef,
    current_value: float | None,
    stats: dict,
    prediction: dict | None,
    seconds_since_last_action: float | None,
) -> Decision:
    unit = measurement.unit
    p = measurement.precision

    def none(reason: str, alert: tuple[str, str, str] | None = None, code: str | None = None, **evidence) -> Decision:
        return Decision("none", reason, rule.rule_id, current_value=current_value, evidence=evidence, alert=alert,
                        code=code or (alert[0] if alert else "NO_ACTION"))

    if not rule.enabled:
        return none("rule disabled", code="RULE_DISABLED")
    if target is None:
        return none(f"no approved target configured for {measurement.measurement_key}", code="NO_TARGET")
    if current_value is None or not math.isfinite(current_value):
        return none(f"current setting of {actuator.actuator_id} is unknown",
                    ("ACTUATOR_STATE_UNKNOWN", "warning",
                     f"{actuator.display_name}: current setting unknown; no automatic action"))
    if actuator.allowed_min is None or actuator.allowed_max is None or actuator.max_change_per_command is None:
        return none(f"{actuator.actuator_id} limits are NOT CONFIGURED", code="LIMITS_NOT_CONFIGURED")

    count = stats.get("count", 0)
    age = stats.get("latest_age_s")
    if age is None or age > measurement.stale_after_seconds:
        return none("input data are stale or missing" + (f" (last reading {age:.0f}s ago)" if age else ""),
                    ("STALE_DATA_BLOCKED_CONTROL", "warning",
                     f"{measurement.display_name}: stale data, automatic control paused"))
    if count < rule.min_points:
        return none(f"insufficient fresh data ({count} of {rule.min_points} readings)",
                    ("INSUFFICIENT_DATA", "warning",
                     f"{measurement.display_name}: not enough fresh readings for a control decision"))
    quality = float(stats.get("completeness", 0.0))
    if quality < rule.min_data_quality:
        return none(f"data quality {quality:.2f} below {rule.min_data_quality}",
                    ("LOW_DATA_QUALITY", "warning",
                     f"{measurement.display_name}: data quality {quality:.0%}, no automatic action"))
    if stats.get("disagreement"):
        return none("sensors disagree",
                    ("SENSOR_DISAGREEMENT_BLOCKED_CONTROL", "warning",
                     f"{measurement.display_name}: sensors disagree, no automatic action"))

    observed = stats.get("mean")
    basis_value = observed
    basis_label = f"mean over {rule.observation_window_s:.0f}s"
    if rule.use_prediction:
        if not prediction or prediction.get("value") is None:
            return none("forecast unavailable", ("PREDICTION_UNAVAILABLE", "warning",
                                                 f"{measurement.display_name}: forecast unavailable"))
        if float(prediction.get("quality", 0.0)) < rule.min_data_quality:
            return none("forecast quality too low", ("LOW_PREDICTION_QUALITY", "warning",
                                                     f"{measurement.display_name}: forecast quality too low"))
        basis_value = float(prediction["value"])
        basis_label = f"forecast +{prediction.get('horizon_s', 0):.0f}s ({prediction.get('model_id')})"

    error = float(basis_value) - target.target
    evidence = {
        "target": target.target, "tolerance": target.tolerance, "target_basis": target.basis,
        "observed_mean": observed, "latest": stats.get("latest"), "points": count,
        "window_s": rule.observation_window_s, "data_quality": quality, "decision_basis": basis_label,
        "decision_value": basis_value, "error": error, "prediction": prediction,
        "rule_basis": rule.basis, "gain": rule.actuator_change_per_unit_error,
        "limits": {"min": actuator.allowed_min, "max": actuator.allowed_max,
                   "max_step": actuator.max_change_per_command, "basis": actuator.limits_basis},
    }
    if abs(error) <= target.tolerance:
        return none(f"{measurement.display_name} within tolerance ({error:+.{p}f} {unit})", code="WITHIN_TOLERANCE",
                    **evidence)
    if seconds_since_last_action is not None and seconds_since_last_action < rule.min_interval_s:
        return none(f"rate limited: last adjustment {seconds_since_last_action:.0f}s ago "
                    f"(minimum {rule.min_interval_s:.0f}s)", code="RATE_LIMITED", **evidence)

    # Direction that moves the measurement toward the target.
    direction = -math.copysign(1.0, error)
    if rule.response == "increase_lowers":
        direction = -direction
    step = min(abs(error) * rule.actuator_change_per_unit_error, actuator.max_change_per_command)
    proposed = min(actuator.allowed_max, max(actuator.allowed_min, current_value + direction * step))
    if abs(proposed - current_value) < 1e-9:
        return none(f"{actuator.actuator_id} already at its limit",
                    ("ACTUATOR_AT_LIMIT", "warning",
                     f"{actuator.display_name} at configured limit; {measurement.display_name} still "
                     f"{'above' if error > 0 else 'below'} target"), **evidence)

    evidence["step"] = proposed - current_value
    side = "above" if error > 0 else "below"
    reason = (
        f"{measurement.display_name} {basis_label} is {basis_value:.{p}f} {unit}, "
        f"{abs(error):.{p}f} {unit} {side} target {target.target:.{p}f} ± {target.tolerance} {unit}. "
        f"Proposing {actuator.display_name} {current_value:g} → {proposed:g} {actuator.command_units} "
        f"(max step {actuator.max_change_per_command:g})."
    )
    expected = (f"{measurement.display_name} should move toward {target.target:.{p}f} {unit} "
                f"within {rule.verify_window_s:.0f}s (≥{rule.min_improvement_fraction:.0%} error reduction).")
    uncertainty = (f"Rule '{rule.rule_id}' ({rule.basis}); data quality {quality:.0%}; "
                   f"{count} readings; target basis: {target.basis}.")
    return Decision("propose", reason, rule.rule_id, proposed_value=proposed, current_value=current_value,
                    expected_effect=expected, uncertainty=uncertainty, evidence=evidence, code="PROPOSE")


def verify_response(error_before: float, error_after: float | None, tolerance: float,
                    min_improvement_fraction: float) -> tuple[bool, str]:
    if error_after is None:
        return False, "no fresh readings after the command"
    if abs(error_after) <= tolerance:
        return True, f"within tolerance after command (error {error_after:+.3f})"
    if abs(error_before) <= 1e-12:
        return False, "error before command was zero"
    improvement = (abs(error_before) - abs(error_after)) / abs(error_before)
    if improvement >= min_improvement_fraction:
        return True, f"error reduced by {improvement:.0%}"
    return False, (f"unexpected response: error {error_before:+.3f} → {error_after:+.3f} "
                   f"({improvement:.0%} improvement, required {min_improvement_fraction:.0%})")
