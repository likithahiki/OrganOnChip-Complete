"""Backend-hosted simulation engine (Requirements 11.6, 12.1-12.7).

The engine drives the *existing* simulator plant model
(``simulator.sensor_simulator.simulator.Plant``, reused unchanged) for the one
``running`` simulation and feeds the backend through the same paths a device uses:

* readings go through ``IngestionService.ingest`` with ``source="simulated"`` and the
  simulation's id, so validation, idempotency and storage are unchanged;
* actuator commands are drained with ``ControlService.poll_commands`` and answered with
  ``ControlService.acknowledge``, the interface the external simulator and the firmware
  use over HTTP, so an applied command really changes the plant (cause and effect).

Design choices
--------------
Importing ``simulator``
    ``simulator/`` is a top-level package at the repository root, next to ``backend/``.
    The launcher runs it with ``cwd=<repo root>`` (``python -m simulator...``), and the
    backend runs with ``cwd=backend``. The engine first tries a normal import; if the
    package is not importable it appends the repository root (``parents[3]`` of this
    file, i.e. the directory that contains ``backend/`` and ``simulator/``) to
    ``sys.path``. The same layout holds in the Docker image (``/app/backend`` and
    ``/app/simulator``; ``deployment/Dockerfile.backend`` copies ``simulator/``).

Device identity
    The engine sends as the configured ``simulation.device_id`` (``esp32-sim-01`` in the
    demo profile). Actuators are bound to that device in the configuration and
    ``ControlService`` addresses commands by ``actuator.device_id``, so a different device
    id would never receive commands. Requirement 12.8 / design.md make the external
    simulator absent by default instead (launcher change, task 8.2). Engine messages use
    their own ``boot_id`` (``engine-<simulation id>``) and a per-simulation sequence, so
    their idempotency keys can never collide with the external process
    (``boot_id`` is random hex there) or with an earlier simulation.

Determinism
    ``tick(now)`` takes the time explicitly (``clock`` is injectable), steps the plant at
    the configured ``simulation.publish_interval_s`` and never sleeps. Each parameter
    has its own random generator seeded from ``simulation.seed`` and the parameter name,
    so a fault that suppresses one parameter's readings cannot shift the noise of the
    others (Requirement 12.7).

Plant start values
    The plant baseline of each parameter's measurement is replaced by the simulation's
    ``initial`` value and configured drift is zeroed, so with no actuator change the
    readings start at (and, without noise, stay at) the initial values (Requirement 12.2).
"""

from __future__ import annotations

import logging
import random
import sys
import threading
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config.schema import SystemConfig
from app.database.models import utcnow
from app.ingestion.schemas import CommandAckIn, ReadingIn, TelemetryIn
from app.simulation.validator import PARAMETERS

log = logging.getLogger("ooc.simulation.engine")

REPO_ROOT = Path(__file__).resolve().parents[3]
_SIM_MODULES = ("simulator", "simulator.sensor_simulator", "simulator.sensor_simulator.simulator")


def _import_plant():
    try:
        from simulator.sensor_simulator.simulator import Plant as _Plant
    except ModuleNotFoundError as exc:
        if exc.name not in _SIM_MODULES or not (REPO_ROOT / "simulator").is_dir():
            raise
        if str(REPO_ROOT) not in sys.path:
            sys.path.append(str(REPO_ROOT))
        from simulator.sensor_simulator.simulator import Plant as _Plant
    return _Plant


Plant = _import_plant()

ENGINE_FIRMWARE = "sim-engine-1"

# Fault-injection scenarios (Requirement 12.7) and what they target.
PARAMETER_FAULTS = ("sensor_stops", "stale_readings", "parameter_drift")
ACTUATOR_FAULTS = ("actuator_no_response", "ineffective_correction")
FAULT_SCENARIOS = (*PARAMETER_FAULTS, *ACTUATOR_FAULTS)


class SimulationEngineError(Exception):
    """Domain error with a stable code (mirrors SimulationServiceError's shape)."""

    def __init__(self, status: int, code: str, message: str, params: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.params = params or {}


def simulation_device_problem(cfg: SystemConfig) -> SimulationEngineError | None:
    """Why the configured simulation device cannot be driven by the engine, or None (Req 12.6)."""
    if cfg.simulation is None:
        return SimulationEngineError(422, "simulation_not_configured",
                                     "The configuration has no simulation section.")
    device_id = cfg.simulation.device_id
    device = cfg.device(device_id)
    if device is None:
        return SimulationEngineError(422, "simulation_device_unknown",
                                     "The configured simulation device does not exist.",
                                     {"device_id": device_id})
    if not device.simulated:
        return SimulationEngineError(422, "simulation_device_not_simulated",
                                     "The configured simulation device is not marked simulated.",
                                     {"device_id": device_id})
    return None


@dataclass
class Fault:
    scenario: str
    target: str                       # parameter name or actuator id
    drift_per_minute: float | None = None


@dataclass
class _Run:
    simulation_id: str
    display_id: str
    device_id: str
    boot_id: str
    interval_s: float
    plant: Any
    keys: dict[str, str]              # parameter -> measurement_key
    sensors: dict[str, Any]           # parameter -> SensorDef
    rngs: dict[str, random.Random]
    actuators: dict[str, dict]
    seq: int = 0
    last_step_at: datetime | None = None
    fault: Fault | None = None
    stale: dict[str, tuple[float, datetime]] = field(default_factory=dict)
    last_values: dict[str, float | None] = field(default_factory=dict)


@dataclass
class TickResult:
    status: str                       # idle | paused | waiting | sent | no_readings | refused | completed
    simulation_id: str | None = None
    readings: int = 0
    commands: int = 0


class SimulationEngine:
    """Steps the plant for the active ``running`` simulation; call ``tick`` from a loop."""

    def __init__(self, config_provider: Callable[[], SystemConfig], simulations, ingestion, control,
                 events=None, *, clock: Callable[[], datetime] = utcnow, noise: bool = True):
        self._config = config_provider
        self.simulations = simulations
        self.ingestion = ingestion
        self.control = control
        self.events = events
        self._clock = clock
        self.noise = noise
        self._run: _Run | None = None
        self._refused: str | None = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ public
    def current_simulation_id(self) -> str | None:
        run = self._run
        return run.simulation_id if run is not None else None

    def set_fault(self, scenario: str | None, target: str | None = None, *,
                  drift_per_minute: float | None = None) -> dict | None:
        """Apply (or clear with ``None``) a fault scenario to the running simulation only."""
        with self._lock:
            run = self._require_run()
            if scenario is None:
                run.fault = None
                run.stale.clear()
                return None
            if scenario not in FAULT_SCENARIOS:
                raise SimulationEngineError(422, "unknown_fault_scenario", "Unknown fault scenario.",
                                            {"scenario": scenario, "allowed": list(FAULT_SCENARIOS)})
            if scenario in PARAMETER_FAULTS:
                if target not in run.keys:
                    raise SimulationEngineError(422, "invalid_fault_target", "Unknown parameter.",
                                                {"target": target, "allowed": list(run.keys)})
                resolved = target
            else:
                resolved = self._resolve_actuator(target)
            run.fault = Fault(scenario, resolved, drift_per_minute)
            run.stale.clear()
            self._configure_drift(run)
            return {"scenario": scenario, "target": resolved}

    def tick(self, now: datetime | None = None) -> TickResult:
        """One engine iteration: drain commands, step the plant, submit one message."""
        now = now or self._clock()
        with self._lock:
            sim = self.simulations.active()
            if sim is None:
                self._run = None
                return TickResult("idle")
            if self._run is None or self._run.simulation_id != sim["id"]:
                if self._refused == sim["id"]:
                    return TickResult("refused", sim["id"])
                try:
                    self._run = self._build(sim)
                except SimulationEngineError as exc:
                    self._refuse(sim, exc)
                    return TickResult("refused", sim["id"])
            run = self._run
            if sim["status"] != "running":
                # Paused: no stepping, no readings, no command handling (Req 12.5). Forget the
                # last step time so resuming does not apply the paused interval as one step.
                run.last_step_at = None
                return TickResult("paused", run.simulation_id)

            commands = self._drain_commands(run)
            # Hold the lifecycle lock while re-checking the status and submitting, so a stop,
            # pause or completion cannot interleave and no reading is stored after the end.
            lock = getattr(self.simulations, "lifecycle_lock", None) or nullcontext()
            with lock:
                current = self.simulations.active()
                if current is None or current["id"] != run.simulation_id:
                    self._run = None
                    return TickResult("idle", commands=commands)
                if current["status"] != "running":
                    run.last_step_at = None
                    return TickResult("paused", run.simulation_id, commands=commands)
                complete = getattr(self.simulations, "complete_if_due", None)
                if complete is not None and complete(current, now):   # Requirement 11.7
                    self._run = None
                    return TickResult("completed", run.simulation_id, commands=commands)
                if run.last_step_at is not None:
                    elapsed = (now - run.last_step_at).total_seconds()
                    if elapsed < run.interval_s:
                        return TickResult("waiting", run.simulation_id, commands=commands)
                    dt = min(elapsed, 10 * run.interval_s)
                    run.plant.step(dt, drift_on=run.fault is not None and run.fault.scenario == "parameter_drift")
                run.last_step_at = now
                count = self._submit(run, now)
                return TickResult("sent" if count else "no_readings", run.simulation_id, count, commands)

    # ------------------------------------------------------------------ build
    def _build(self, sim: dict) -> _Run:
        cfg = self._config()
        problem = simulation_device_problem(cfg)
        if problem is not None:
            raise problem
        if cfg.simulation_parameters is None:
            raise SimulationEngineError(422, "simulation_parameters_not_configured",
                                        "The configuration has no simulation_parameters block.")
        device_id = cfg.simulation.device_id
        measurements = {k: m.model_dump() for k, m in cfg.simulation.measurements.items()}
        keys: dict[str, str] = {}
        sensors: dict[str, Any] = {}
        rngs: dict[str, random.Random] = {}
        definitions = dict(cfg.simulation_parameters.items())
        for name in PARAMETERS:
            settings = sim["parameters"].get(name)
            key = definitions[name].measurement_key
            if settings is None or key is None:
                raise SimulationEngineError(422, "parameter_not_mapped",
                                            "A simulation parameter has no measurement.", {"parameter": name})
            sensor = next((s for s in cfg.sensors if s.device_id == device_id and s.enabled
                           and s.measurement_key == key), None)
            if sensor is None:
                raise SimulationEngineError(422, "parameter_sensor_missing",
                                            "No enabled sensor on the simulation device for this parameter.",
                                            {"parameter": name, "measurement_key": key, "device_id": device_id})
            m = measurements.setdefault(key, {"baseline": 0.0})
            m["baseline"] = float(settings["initial"])   # start at the simulation's initial value
            m["drift_per_minute"] = 0.0                     # drift only via the parameter_drift fault
            if not self.noise:
                m["noise_std"] = 0.0
            keys[name], sensors[name] = key, sensor
            rngs[name] = random.Random(f"{cfg.simulation.seed}:{name}")
        actuators = {a.actuator_id: a.model_dump() for a in cfg.actuators if a.device_id == device_id}
        plant = Plant({"measurements": measurements,
                       "effects": [e.model_dump() for e in cfg.simulation.effects]}, actuators)
        run = _Run(simulation_id=sim["id"], display_id=sim["display_id"], device_id=device_id,
                   boot_id=f"engine-{sim['id']}"[:64], interval_s=float(cfg.simulation.publish_interval_s),
                   plant=plant, keys=keys, sensors=sensors, rngs=rngs, actuators=actuators)
        self._refused = None
        if self.events is not None:
            self.events.system("simulation", "engine_attached",
                               f"Simulation engine attached to {run.display_id} (device {device_id})",
                               details={"simulation_id": run.simulation_id, "device_id": device_id})
        return run

    def _refuse(self, sim: dict, exc: SimulationEngineError) -> None:
        self._refused = sim["id"]
        log.warning("simulation engine refused %s: %s", sim.get("display_id"), exc.code)
        if self.events is not None:
            self.events.system("simulation", "engine_refused",
                               f"Simulation engine cannot run {sim.get('display_id')}: {exc.message}",
                               severity="warning",
                               details={"simulation_id": sim["id"], "code": exc.code, **exc.params})

    # ------------------------------------------------------------------ faults
    def _require_run(self) -> _Run:
        if self._run is None:
            sim = self.simulations.active()
            if sim is None or sim["status"] not in ("running", "paused"):
                raise SimulationEngineError(409, "no_active_simulation", "No simulation is active.")
            self._run = self._build(sim)
        return self._run

    def _resolve_actuator(self, target: str | None) -> str:
        run = self._run
        if target in run.actuators:
            return target
        if target in run.keys:
            actuator_id = getattr(self._config().simulation_parameters, target).actuator_id
            if actuator_id in run.actuators:
                return actuator_id
        raise SimulationEngineError(422, "invalid_fault_target", "Unknown actuator for this fault.",
                                    {"target": target, "allowed": sorted(run.actuators)})

    def _configure_drift(self, run: _Run) -> None:
        cfg_measurements = self._config().simulation.measurements
        for name, key in run.keys.items():
            rate = 0.0
            f = run.fault
            if f is not None and f.scenario == "parameter_drift" and f.target == name:
                configured = cfg_measurements.get(key)
                rate = f.drift_per_minute if f.drift_per_minute is not None else (
                    configured.drift_per_minute if configured is not None else 0.0)
            run.plant.sim["measurements"][key]["drift_per_minute"] = float(rate)

    # ------------------------------------------------------------------ readings
    def _submit(self, run: _Run, now: datetime) -> int:
        f = run.fault
        noise = 1.0 if self.noise else 0.0
        readings: list[ReadingIn] = []
        for name in PARAMETERS:
            key, sensor = run.keys[name], run.sensors[name]
            # Draw every parameter's value each step so a fault on one never shifts another's noise.
            value = run.plant.value(key, run.rngs[name], noise, False)
            targeted = f is not None and f.target == name
            if targeted and f.scenario == "sensor_stops":
                continue                                   # the sensor stops reporting
            device_ts = None
            if targeted and f.scenario == "stale_readings":
                # Frozen value and timestamp: the reading ages and becomes stale.
                value, device_ts = run.stale.setdefault(name, (value, now))
            run.last_values[name] = value
            readings.append(ReadingIn(sensor_id=sensor.sensor_id, measurement_key=key, value=value,
                                      unit=sensor.unit, quality="ok", device_timestamp=device_ts))
        if not readings:
            return 0
        run.seq += 1
        payload = TelemetryIn(device_id=run.device_id, firmware_version=ENGINE_FIRMWARE, boot_id=run.boot_id,
                              sequence_number=run.seq, device_timestamp=now, timestamp_status="synced",
                              operating_mode="simulation", source="simulated", readings=readings)
        result = self.ingestion.ingest(payload, received_at=now, simulation_id=run.simulation_id)
        return result.stored + result.stored_invalid

    # ------------------------------------------------------------------ commands
    def _drain_commands(self, run: _Run) -> int:
        from app.services.control_service import ControlError

        f = run.fault
        handled = 0
        for c in self.control.poll_commands(run.device_id):
            actuator_id = c["actuator_id"]
            if f is not None and f.scenario == "actuator_no_response" and f.target == actuator_id:
                continue                                   # never acknowledged; the command expires
            a = run.actuators.get(actuator_id)
            value = c.get("value")
            if a is None:
                ack = CommandAckIn(status="rejected", detail="unknown actuator")
            elif value is None or (a.get("allowed_min") is not None and value < a["allowed_min"]) \
                    or (a.get("allowed_max") is not None and value > a["allowed_max"]):
                ack = CommandAckIn(status="rejected", detail="value outside device range")
            else:
                ineffective = f is not None and f.scenario == "ineffective_correction" and f.target == actuator_id
                if not ineffective:
                    run.plant.actuator_values[actuator_id] = float(value)
                ack = CommandAckIn(status="applied", applied_value=float(value),
                                   detail=f"SIMULATED actuator {c.get('command_type', 'set')} (hosted engine)")
            try:
                self.control.acknowledge(run.device_id, c["command_id"], ack)
                handled += 1
            except ControlError as exc:
                log.warning("engine ack for %s refused: %s", c["command_id"][:8], exc)
        return handled
