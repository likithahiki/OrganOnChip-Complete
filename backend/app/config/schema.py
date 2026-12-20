"""Schema for the system configuration YAML.

Every hardware detail and operating parameter is team-supplied. Fields default to
"TBD" / None / disabled so that nothing is assumed. Limits and targets require a
written ``basis`` so their provenance is always recorded.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TBD = "TBD"
NOT_CONFIGURED = "NOT CONFIGURED"

IdStr = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.\-]+$")]
Mode = Literal["simulation", "monitoring", "manual", "supervised_auto"]
DataSource = Literal["live", "simulated", "replay"]
SafeStatePolicy = Literal["set_value", "hold"]
OxygenKind = Literal["dissolved_oxygen", "concentration", "supply_rate"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UnitConversion(StrictModel):
    """Explicit conversion: value_in_measurement_unit = value * scale + offset."""

    from_unit: str = Field(min_length=1, max_length=32)
    scale: float
    offset: float = 0.0
    basis: str = Field(min_length=3, description="Reference for this conversion rule")


class AnomalySettings(StrictModel):
    """Statistical alert settings. These are engineering settings until validated."""

    zscore_threshold: float | None = Field(4.0, gt=0)
    max_rate_per_minute: float | None = Field(None, gt=0)
    flatline_seconds: float | None = Field(None, gt=0)
    max_sensor_disagreement: float | None = Field(None, gt=0)
    min_completeness: float = Field(0.5, ge=0, le=1)
    basis: str = "ENGINEERING SETTING - not validated"


class MeasurementDef(StrictModel):
    measurement_key: IdStr
    display_name: str = Field(min_length=1, max_length=80)
    unit: str = Field(min_length=1, max_length=32)
    precision: int = Field(2, ge=0, le=8)
    stale_after_seconds: float = Field(30, gt=0)
    valid_min: float | None = None
    valid_max: float | None = None
    warning_low: float | None = None
    warning_high: float | None = None
    critical_low: float | None = None
    critical_high: float | None = None
    limits_basis: str = NOT_CONFIGURED
    unit_conversions: list[UnitConversion] = Field(default_factory=list)
    anomaly: AnomalySettings = Field(default_factory=AnomalySettings)

    @property
    def has_limits(self) -> bool:
        return any(
            v is not None
            for v in (
                self.valid_min,
                self.valid_max,
                self.warning_low,
                self.warning_high,
                self.critical_low,
                self.critical_high,
            )
        )

    @model_validator(mode="after")
    def _check_limits(self) -> "MeasurementDef":
        pairs = [
            ("valid_min", "valid_max"),
            ("warning_low", "warning_high"),
            ("critical_low", "critical_high"),
        ]
        for lo_name, hi_name in pairs:
            lo, hi = getattr(self, lo_name), getattr(self, hi_name)
            if lo is not None and hi is not None and lo >= hi:
                raise ValueError(f"{lo_name} must be lower than {hi_name}")
        if self.has_limits and self.limits_basis.strip() in ("", NOT_CONFIGURED):
            raise ValueError(
                f"measurement '{self.measurement_key}': limits were supplied without a "
                "limits_basis. Record the authoritative source of every limit."
            )
        return self


class DeviceDef(StrictModel):
    device_id: IdStr
    display_name: str = ""
    board: str = TBD
    firmware_version: str = TBD
    connection_type: Literal["serial", "wifi_http", "simulated", "TBD"] = "TBD"
    serial_port: str | None = None
    network_endpoint: str | None = None
    heartbeat_interval_s: float = Field(5, gt=0)
    simulated: bool = False


class SensorDef(StrictModel):
    sensor_id: IdStr
    device_id: IdStr
    display_name: str = Field(min_length=1, max_length=80)
    measurement_key: IdStr
    unit: str = Field(min_length=1, max_length=32)
    model: str = TBD
    interface: str = TBD
    address: str = TBD
    sampling_interval_s: float = Field(1, gt=0)
    calibration_reference: str = TBD
    enabled: bool = False
    source: DataSource = "live"


class ActuatorDef(StrictModel):
    actuator_id: IdStr
    device_id: IdStr
    display_name: str = Field(min_length=1, max_length=80)
    type: str = TBD
    model: str = TBD
    interface: str = TBD
    command_units: str = TBD
    safe_state: float | None = None
    safe_state_verified: bool = False
    initial_value: float | None = None
    allowed_min: float | None = None
    allowed_max: float | None = None
    max_change_per_command: float | None = Field(None, gt=0)
    timeout_s: float = Field(10, gt=0)
    enabled: bool = False
    hardware_verified: bool = False
    limits_basis: str = NOT_CONFIGURED
    # What to do with this actuator when the system enters a safe state:
    # ``set_value`` drives it to ``safe_state``; ``hold`` keeps the last applied value.
    safe_state_policy: SafeStatePolicy = "set_value"

    @model_validator(mode="after")
    def _check(self) -> "ActuatorDef":
        if (
            self.allowed_min is not None
            and self.allowed_max is not None
            and self.allowed_min >= self.allowed_max
        ):
            raise ValueError(f"actuator '{self.actuator_id}': allowed_min must be < allowed_max")
        for name in ("safe_state", "initial_value"):
            value = getattr(self, name)
            if value is None or self.allowed_min is None or self.allowed_max is None:
                continue
            if not (self.allowed_min <= value <= self.allowed_max):
                raise ValueError(
                    f"actuator '{self.actuator_id}': {name} must be within the allowed range"
                )
        return self


class MeasurementTarget(StrictModel):
    target: float
    tolerance: float = Field(gt=0)
    basis: str = Field(min_length=3, description="Who supplied/approved this target and why")


class ExperimentProfile(StrictModel):
    profile_id: IdStr = "profile-not-configured"
    name: str = NOT_CONFIGURED
    version: str = "0"
    owner: str = TBD
    approved_by: str | None = None
    demo_only: bool = False
    targets: dict[str, MeasurementTarget] = Field(default_factory=dict)
    allowed_modes: list[Mode] = Field(default_factory=lambda: ["simulation", "monitoring"])


class ControlRule(StrictModel):
    rule_id: IdStr
    measurement_key: IdStr
    actuator_id: IdStr
    # How the measurement responds when the actuator setting increases.
    response: Literal["increase_raises", "increase_lowers"]
    actuator_change_per_unit_error: float = Field(gt=0)
    use_prediction: bool = False
    observation_window_s: float = Field(15, gt=0)
    min_points: int = Field(5, ge=1)
    min_interval_s: float = Field(60, ge=0)
    verify_window_s: float = Field(20, gt=0)
    min_improvement_fraction: float = Field(0.2, ge=0, le=1)
    min_data_quality: float = Field(0.6, ge=0, le=1)
    enabled: bool = True
    basis: str = "ENGINEERING SETTING - not validated"


class ControlSettings(StrictModel):
    automatic_control_enabled: bool = False
    require_operator_approval: bool = True
    loop_interval_s: float = Field(5, gt=0)
    proposal_expiry_s: float = Field(300, gt=0)
    command_expiry_s: float = Field(30, gt=0)


class AnalyticsSettings(StrictModel):
    window_seconds: float = Field(300, gt=0)
    interval_s: float = Field(10, gt=0)
    prediction_horizon_s: float = Field(60, gt=0)
    min_points: int = Field(5, ge=2)
    store_predictions: bool = True


class SimMeasurement(StrictModel):
    baseline: float
    noise_std: float = Field(0, ge=0)
    drift_per_minute: float = 0.0
    spike_magnitude: float = 0.0
    lower_bound: float | None = None
    upper_bound: float | None = None


class SimEffect(StrictModel):
    """Simulated plant: measurement offset = gain * (actuator - actuator_initial)."""

    actuator_id: IdStr
    measurement_key: IdStr
    gain: float
    time_constant_s: float = Field(5, gt=0)


class SimulationSettings(StrictModel):
    seed: int = 42
    device_id: IdStr
    publish_interval_s: float = Field(1, gt=0)
    measurements: dict[str, SimMeasurement]
    effects: list[SimEffect] = Field(default_factory=list)
    disclaimer: str = "SIMULATED DATA - NOT A BIOLOGICAL MEASUREMENT"


# Ordering chain checked for every simulation parameter (non-strict here; the
# simulation-config validator applies the strict run-time rules).
SIM_PARAM_ORDER: tuple[str, ...] = (
    "min",
    "critical_low",
    "warning_low",
    "target",
    "warning_high",
    "critical_high",
    "max",
)
SIM_PARAM_NUMERIC: tuple[str, ...] = ("initial", *SIM_PARAM_ORDER, "significant_change")


class SimulationParameterDef(StrictModel):
    """Default settings for one simulation parameter.

    Numeric fields may be null in a template (``system.example.yaml``); any supplied
    number requires a ``basis`` other than NOT CONFIGURED.
    """

    measurement_key: IdStr | None = None
    unit: str = Field(TBD, min_length=1, max_length=32)
    initial: float | None = None
    target: float | None = None
    min: float | None = None
    max: float | None = None
    warning_low: float | None = None
    warning_high: float | None = None
    critical_low: float | None = None
    critical_high: float | None = None
    significant_change: float | None = Field(None, gt=0)
    validated: bool = False
    basis: str = NOT_CONFIGURED
    # Only meaningful for the ``oxygen`` parameter: what the simulator actually models.
    oxygen_kind: OxygenKind | None = None
    # Actuator that controls this parameter, if the configuration has one.
    actuator_id: IdStr | None = None

    @property
    def has_values(self) -> bool:
        return any(getattr(self, n) is not None for n in SIM_PARAM_NUMERIC)

    @model_validator(mode="after")
    def _check(self) -> "SimulationParameterDef":
        present = [(n, getattr(self, n)) for n in SIM_PARAM_ORDER if getattr(self, n) is not None]
        for (lo_name, lo), (hi_name, hi) in zip(present, present[1:]):
            if lo > hi:
                raise ValueError(f"{lo_name} ({lo}) must not exceed {hi_name} ({hi})")
        if self.initial is not None:
            if self.min is not None and self.initial < self.min:
                raise ValueError(f"initial ({self.initial}) must not be below min ({self.min})")
            if self.max is not None and self.initial > self.max:
                raise ValueError(f"initial ({self.initial}) must not exceed max ({self.max})")
        if self.has_values and self.basis.strip() in ("", NOT_CONFIGURED):
            raise ValueError(
                "values were supplied without a basis. Record the source of every value."
            )
        return self


class SimulationParameters(StrictModel):
    """The four mandatory simulation parameters."""

    ph: SimulationParameterDef
    temperature: SimulationParameterDef
    oxygen: SimulationParameterDef
    flow: SimulationParameterDef

    def items(self) -> list[tuple[str, SimulationParameterDef]]:
        return [(n, getattr(self, n)) for n in ("ph", "temperature", "oxygen", "flow")]

    @model_validator(mode="after")
    def _check(self) -> "SimulationParameters":
        for name, p in self.items():
            if name != "oxygen" and p.oxygen_kind is not None:
                raise ValueError(f"{name}: oxygen_kind applies only to the oxygen parameter")
        return self


class SystemConfig(StrictModel):
    schema_version: Literal[1] = 1
    config_name: str = Field(min_length=1, max_length=120)
    description: str = ""
    operating_mode: Mode = "simulation"
    devices: list[DeviceDef]
    measurements: list[MeasurementDef]
    sensors: list[SensorDef]
    actuators: list[ActuatorDef] = Field(default_factory=list)
    experiment_profile: ExperimentProfile = Field(default_factory=ExperimentProfile)
    # Optional alternative profiles an operator can switch to (e.g. one per tissue model).
    # Their targets are team-supplied like any other target; none are built in.
    profile_presets: list[ExperimentProfile] = Field(default_factory=list)
    control: ControlSettings = Field(default_factory=ControlSettings)
    control_rules: list[ControlRule] = Field(default_factory=list)
    analytics: AnalyticsSettings = Field(default_factory=AnalyticsSettings)
    simulation: SimulationSettings | None = None
    simulation_parameters: SimulationParameters | None = None

    # ---- lookups -----------------------------------------------------------------
    def device(self, device_id: str) -> DeviceDef | None:
        return next((d for d in self.devices if d.device_id == device_id), None)

    def measurement(self, key: str) -> MeasurementDef | None:
        return next((m for m in self.measurements if m.measurement_key == key), None)

    def sensor(self, sensor_id: str) -> SensorDef | None:
        return next((s for s in self.sensors if s.sensor_id == sensor_id), None)

    def actuator(self, actuator_id: str) -> ActuatorDef | None:
        return next((a for a in self.actuators if a.actuator_id == actuator_id), None)

    def preset(self, profile_id: str) -> ExperimentProfile | None:
        return next((p for p in self.profile_presets if p.profile_id == profile_id), None)

    def sensors_for(self, measurement_key: str) -> list[SensorDef]:
        return [s for s in self.sensors if s.measurement_key == measurement_key and s.enabled]

    # ---- cross-reference validation ---------------------------------------------
    @model_validator(mode="after")
    def _cross_check(self) -> "SystemConfig":
        errors: list[str] = []

        def unique(kind: str, ids: list[str]) -> None:
            seen: set[str] = set()
            for i in ids:
                if i in seen:
                    errors.append(f"duplicate {kind} id '{i}'")
                seen.add(i)

        unique("device", [d.device_id for d in self.devices])
        unique("measurement", [m.measurement_key for m in self.measurements])
        unique("sensor", [s.sensor_id for s in self.sensors])
        unique("actuator", [a.actuator_id for a in self.actuators])
        unique("control rule", [r.rule_id for r in self.control_rules])

        device_ids = {d.device_id for d in self.devices}
        measurements = {m.measurement_key: m for m in self.measurements}
        actuator_ids = {a.actuator_id for a in self.actuators}

        for s in self.sensors:
            if s.device_id not in device_ids:
                errors.append(f"sensor '{s.sensor_id}' references unknown device '{s.device_id}'")
            m = measurements.get(s.measurement_key)
            if m is None:
                errors.append(
                    f"sensor '{s.sensor_id}' references unknown measurement '{s.measurement_key}'"
                )
            elif s.unit != m.unit and s.unit not in {c.from_unit for c in m.unit_conversions}:
                errors.append(
                    f"sensor '{s.sensor_id}' unit '{s.unit}' differs from measurement unit "
                    f"'{m.unit}' and no conversion rule is configured"
                )
        for a in self.actuators:
            if a.device_id not in device_ids:
                errors.append(
                    f"actuator '{a.actuator_id}' references unknown device '{a.device_id}'"
                )
        for r in self.control_rules:
            if r.measurement_key not in measurements:
                errors.append(f"rule '{r.rule_id}' references unknown measurement")
            if r.actuator_id not in actuator_ids:
                errors.append(f"rule '{r.rule_id}' references unknown actuator")
        for key in self.experiment_profile.targets:
            if key not in measurements:
                errors.append(f"experiment target references unknown measurement '{key}'")
        unique("profile preset", [p.profile_id for p in self.profile_presets])
        for preset in self.profile_presets:
            for key in preset.targets:
                if key not in measurements:
                    errors.append(f"preset '{preset.profile_id}' target references unknown measurement '{key}'")
        if self.operating_mode not in self.experiment_profile.allowed_modes:
            errors.append(
                f"operating_mode '{self.operating_mode}' is not in the profile's allowed_modes"
            )
        if self.simulation is not None:
            sim_device = self.device(self.simulation.device_id)
            if sim_device is None:
                errors.append("simulation.device_id references an unknown device")
            elif not sim_device.simulated:
                errors.append("simulation.device_id must reference a device with simulated: true")
            for key in self.simulation.measurements:
                if key not in measurements:
                    errors.append(f"simulation references unknown measurement '{key}'")
            for e in self.simulation.effects:
                if e.actuator_id not in actuator_ids or e.measurement_key not in measurements:
                    errors.append(f"simulation effect {e.actuator_id}->{e.measurement_key} is invalid")
        if self.simulation_parameters is not None:
            for name, p in self.simulation_parameters.items():
                if p.measurement_key is not None:
                    m = measurements.get(p.measurement_key)
                    if m is None:
                        errors.append(
                            f"simulation_parameters.{name} references unknown measurement "
                            f"'{p.measurement_key}'"
                        )
                    elif p.unit != TBD and p.unit != m.unit:
                        errors.append(
                            f"simulation_parameters.{name} unit '{p.unit}' differs from "
                            f"measurement unit '{m.unit}'"
                        )
                if p.actuator_id is not None and p.actuator_id not in actuator_ids:
                    errors.append(
                        f"simulation_parameters.{name} references unknown actuator '{p.actuator_id}'"
                    )
        if errors:
            raise ValueError("; ".join(errors))
        return self


def collect_warnings(cfg: SystemConfig) -> list[str]:
    """Non-fatal issues an operator should see before relying on the configuration."""
    warnings: list[str] = []
    if cfg.experiment_profile.demo_only:
        warnings.append(
            "Experiment profile is DEMO ONLY. Targets and limits are placeholders, "
            "not biological values."
        )
    for d in cfg.devices:
        if not d.simulated and TBD in (d.board, d.connection_type):
            warnings.append(f"device '{d.device_id}': board/connection type is TBD")
    for m in cfg.measurements:
        if m.unit == TBD:
            warnings.append(f"measurement '{m.measurement_key}': unit is TBD")
        if not m.has_limits:
            warnings.append(f"measurement '{m.measurement_key}': no validated limits (NOT CONFIGURED)")
    for s in cfg.sensors:
        if s.source == "live" and (s.model == TBD or s.calibration_reference == TBD):
            warnings.append(f"sensor '{s.sensor_id}': model or calibration reference is TBD")
    for a in cfg.actuators:
        device = cfg.device(a.device_id)
        if device is not None and device.simulated:
            continue
        if not a.hardware_verified:
            warnings.append(f"actuator '{a.actuator_id}': hardware NOT verified (commands blocked)")
        if a.safe_state is None or not a.safe_state_verified:
            warnings.append(f"actuator '{a.actuator_id}': safe state not configured/verified")
    if cfg.control_rules and not cfg.experiment_profile.targets:
        warnings.append("control rules exist but no experiment targets are configured")
    return warnings


def live_control_blockers(cfg: SystemConfig) -> list[str]:
    """Reasons that automatic control of physical (non-simulated) actuators is not allowed."""
    blockers: list[str] = []
    if not cfg.control.automatic_control_enabled:
        blockers.append("control.automatic_control_enabled is false")
    if cfg.experiment_profile.demo_only:
        blockers.append("experiment profile is demo_only")
    if not cfg.experiment_profile.approved_by:
        blockers.append("experiment profile has no approved_by")
    for rule in cfg.control_rules:
        if rule.enabled and rule.measurement_key not in cfg.experiment_profile.targets:
            blockers.append(f"rule '{rule.rule_id}' has no approved target")
    for a in cfg.actuators:
        device = cfg.device(a.device_id)
        if device is not None and device.simulated:
            continue
        blockers.extend(physical_actuator_blockers(a))
    return blockers


def physical_actuator_blockers(a: ActuatorDef) -> list[str]:
    reasons: list[str] = []
    if not a.enabled:
        reasons.append(f"actuator '{a.actuator_id}' is disabled")
    if not a.hardware_verified:
        reasons.append(f"actuator '{a.actuator_id}' hardware is not verified")
    if a.safe_state is None or not a.safe_state_verified:
        reasons.append(f"actuator '{a.actuator_id}' safe state is not verified")
    if a.allowed_min is None or a.allowed_max is None or a.max_change_per_command is None:
        reasons.append(f"actuator '{a.actuator_id}' limits are NOT CONFIGURED")
    return reasons
