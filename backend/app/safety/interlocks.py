"""Command interlocks.

`check_command` returns a list of violations; an empty list means the command may
be dispatched. Manual override goes through the same checks, so it cannot bypass
hard limits. Emergency-stop safe-state commands use `check_safe_state_command`.
"""

from __future__ import annotations

import math

from app.config.schema import ActuatorDef, SystemConfig, physical_actuator_blockers


def check_command(
    cfg: SystemConfig,
    mode: str,
    actuator: ActuatorDef | None,
    value: float,
    current_value: float | None,
    estop_active: bool,
    fault_active: bool,
    actuator_busy: bool,
    automatic: bool,
) -> list[str]:
    v: list[str] = []
    if estop_active:
        v.append("emergency stop is active")
    if fault_active:
        v.append("control is in FAULT; reset the fault first")
    if mode == "monitoring":
        v.append("monitoring-only mode does not send actuator commands")
    if automatic and mode == "manual":
        v.append("manual mode does not allow automatic commands")
    if actuator is None:
        v.append("unknown actuator")
        return v
    device = cfg.device(actuator.device_id)
    simulated = bool(device and device.simulated)
    if mode == "simulation" and not simulated:
        v.append(f"{actuator.actuator_id} is a physical actuator; blocked in simulation mode")
    if not actuator.enabled:
        v.append(f"{actuator.actuator_id} is disabled in configuration")
    if not simulated:
        v.extend(b for b in physical_actuator_blockers(actuator) if "disabled" not in b)
        if automatic and not cfg.control.automatic_control_enabled:
            v.append("automatic control of physical actuators is disabled")
        if automatic and cfg.experiment_profile.demo_only:
            v.append("demo-only profile cannot drive physical actuators")
    if not math.isfinite(value):
        v.append("command value is not a finite number")
        return v
    if actuator.allowed_min is None or actuator.allowed_max is None:
        v.append(f"{actuator.actuator_id} allowed range is NOT CONFIGURED")
    elif not (actuator.allowed_min <= value <= actuator.allowed_max):
        v.append(f"value {value:g} outside allowed range [{actuator.allowed_min:g}, {actuator.allowed_max:g}]")
    if actuator.max_change_per_command is None:
        v.append(f"{actuator.actuator_id} max_change_per_command is NOT CONFIGURED")
    elif current_value is None:
        v.append(f"{actuator.actuator_id} current setting unknown; cannot verify max change")
    elif abs(value - current_value) > actuator.max_change_per_command + 1e-9:
        v.append(f"change {value - current_value:+g} exceeds max {actuator.max_change_per_command:g} per command")
    if actuator_busy:
        v.append(f"{actuator.actuator_id} already has a command in flight")
    return v


def check_safe_state_command(cfg: SystemConfig, actuator: ActuatorDef) -> list[str]:
    v: list[str] = []
    if actuator.safe_state is None:
        v.append(f"{actuator.actuator_id} safe state is NOT CONFIGURED")
    device = cfg.device(actuator.device_id)
    if not (device and device.simulated) and not actuator.safe_state_verified:
        v.append(f"{actuator.actuator_id} safe state is not physically verified")
    return v
