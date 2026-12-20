"""Simulations as persisted records: creation from validated settings, the single-active
rule, sequential display identifiers and per-user presets.

* Display identifiers are ``SIM-`` plus at least four digits (``SIM-0001``), taken from
  the highest number already stored, so they are sequential, never reused and survive
  restarts (Requirement 11.1).
* At most one simulation is ``running`` or ``paused``; starting another raises a 409
  carrying the active simulation's identifiers (Requirements 11.2, 11.3).
* Settings are accepted only when ``app.simulation.validator.validate`` returns no
  violations (422 with the violation list otherwise).
* Every stored change records the acting user id (Requirement 2.10).

* Starting is refused (422 with a code) when the configured simulation device is missing
  or not marked simulated (Requirement 12.6).

Lifecycle (Requirements 11.4, 11.5, 11.7, 15.1-15.3)
-----------------------------------------------------
* Allowed transitions: ``running -> paused`` (pause), ``paused -> running`` (resume) and
  ``running | paused -> <end status>`` (stop / finalize). Anything else is a 409 with code
  ``invalid_transition``.
* ``finalize`` stores the end status, termination reason, end time and the latest stored
  reading of each parameter for that simulation (``final_values``).
* ``recover_on_startup`` marks simulations left ``running``/``paused`` by a previous
  process as ``interrupted`` with reason ``backend_restart``.
* Planned duration counts *running* time only: paused intervals are excluded. Pause
  accounting is kept in memory because a simulation can only stay active within one
  backend process (a restart always ends it as ``interrupted``).

The data-generating engine (``app.simulation.engine``) attaches to the running simulation
separately; it calls ``complete_if_due`` each tick and holds ``lifecycle_lock`` while it
submits readings, so no reading is stored after a simulation is finalized.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config.schema import SystemConfig
from app.database.base import Database
from app.database.models import (
    ActuatorEvent,
    ParameterAdjustment,
    Prediction,
    Preset,
    Simulation,
    SimulationParameter,
    Telemetry,
    utcnow,
)
from app.database.repositories import (
    EventLogRepository,
    PresetRepository,
    SimulationRepository,
    UserRepository,
)
from app.services.events import EventRecorder
from app.simulation import validator
from app.simulation.engine import simulation_device_problem
from app.simulation.series import MAX_POINTS, downsample
from app.simulation.validator import OPTIONAL_FIELDS, PARAMETERS, REQUIRED_FIELDS, Violation

ACTIVE_STATUSES = ("running", "paused")
END_STATUSES = ("completed", "stopped", "aborted_safety", "failed", "interrupted")
FEEDBACK_MODES = ("advisory", "automatic")
DISPLAY_PREFIX = "SIM-"
DISPLAY_DIGITS = 4
PRESET_NAME_MAX = 120

# API field name -> SimulationParameter column.
_COLUMNS: dict[str, str] = {
    "initial": "initial",
    "target": "target",
    "min": "min",
    "max": "max",
    "warning_low": "warn_low",
    "warning_high": "warn_high",
    "critical_low": "crit_low",
    "critical_high": "crit_high",
    "significant_change": "significant_change",
}


class SimulationServiceError(Exception):
    """Domain error carrying the HTTP status the API layer should use."""

    def __init__(self, status: int, code: str, message: str, params: dict | None = None,
                 errors: list[dict] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.params = params or {}
        self.errors = errors


def format_display_id(number: int) -> str:
    return f"{DISPLAY_PREFIX}{number:0{DISPLAY_DIGITS}d}"


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _series(label: str, points: list[tuple[datetime, float]], max_points: int) -> dict:
    """One labelled chart series, downsampled with first and last kept (Requirement 13.4)."""
    kept = downsample(points, max_points)
    return {"label": label, "total_points": len(points), "downsampled": len(kept) < len(points),
            "points": [{"t": t.isoformat(), "v": v} for t, v in kept]}


def _prediction_value(p: Prediction) -> float | None:
    """Predicted numeric value of a stored prediction (``output_json.value`` or ``.predicted``)."""
    out = p.output_json if isinstance(p.output_json, dict) else {}
    for k in ("value", "predicted", "prediction"):
        v = out.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return None


class SimulationService:
    def __init__(self, db: Database, config_provider: Callable[[], SystemConfig],
                 events: EventRecorder | None = None, *, clock: Callable[[], datetime] = utcnow):
        self.db = db
        self._config = config_provider
        self.events = events
        self._clock = clock
        # Serialises "check no active simulation, allocate id, insert", lifecycle transitions and
        # the engine's submit step within this process. Re-entrant so the engine can finalize
        # (planned duration) while holding it.
        self._lock = threading.RLock()
        # simulation id -> [paused seconds so far, paused-since or None] (running-time accounting).
        self._pauses: dict[str, list] = {}

    @property
    def lifecycle_lock(self) -> threading.RLock:
        return self._lock

    # ------------------------------------------------------------------ defaults
    def defaults(self) -> dict:
        """Configured defaults, units, hard limits and provenance for the New Simulation form."""
        cfg = self._config()
        params = cfg.simulation_parameters
        if params is None:
            return {"configured": False, "order": list(PARAMETERS), "parameters": {}}
        out: dict[str, dict] = {}
        for name, d in params.items():
            out[name] = {
                "measurement_key": d.measurement_key,
                "unit": d.unit,
                **{f: getattr(d, f) for f in (*REQUIRED_FIELDS, *OPTIONAL_FIELDS)},
                "limits": {"min": d.min, "max": d.max},
                "validated": d.validated,
                "basis": d.basis,
                "oxygen_kind": d.oxygen_kind,
                "actuator_id": d.actuator_id,
            }
        return {"configured": True, "order": list(PARAMETERS), "parameters": out}

    # ------------------------------------------------------------------ validation
    def validate(self, settings: Any) -> list[Violation]:
        return validator.validate(settings, self._config())

    def _validated(self, settings: Any) -> dict[str, dict[str, float | None]]:
        """Validate and return normalised settings, or raise a 422 with every violation."""
        violations = self.validate(settings)
        if violations:
            raise SimulationServiceError(422, "invalid_settings", "The simulation settings are invalid.",
                                         errors=[v.to_dict() for v in violations])
        return self._normalise(settings)

    def _normalise(self, settings: Any) -> dict[str, dict[str, float | None]]:
        raw = validator._as_mapping(settings) or {}
        cfg_params = self._config().simulation_parameters
        out: dict[str, dict[str, float | None]] = {}
        for name in PARAMETERS:
            values = validator._as_mapping(raw[name]) or {}
            entry: dict[str, float | None] = {f: float(values[f]) for f in REQUIRED_FIELDS}
            sig = values.get("significant_change")
            if sig is None and cfg_params is not None:
                sig = getattr(cfg_params, name).significant_change
            entry["significant_change"] = float(sig) if sig is not None else None
            out[name] = entry
        return out

    # ------------------------------------------------------------------ create
    def create(self, user_id: str, settings: Any, *, planned_duration_s: int | None = None,
               feedback_mode: str = "advisory") -> dict:
        """Create and return a ``running`` simulation owned by ``user_id``."""
        if feedback_mode not in FEEDBACK_MODES:
            raise SimulationServiceError(422, "invalid_feedback_mode", "Unknown feedback mode.",
                                         {"feedback_mode": feedback_mode, "allowed": list(FEEDBACK_MODES)})
        if planned_duration_s is not None and planned_duration_s <= 0:
            raise SimulationServiceError(422, "invalid_planned_duration", "Planned duration must be positive.",
                                         {"planned_duration_s": planned_duration_s})
        normalised = self._validated(settings)
        cfg = self._config()
        problem = simulation_device_problem(cfg)  # Requirement 12.6
        if problem is not None:
            raise SimulationServiceError(problem.status, problem.code, problem.message, problem.params)
        if feedback_mode == "automatic":
            self._check_automatic_allowed(cfg)
        definitions = dict(cfg.simulation_parameters.items())  # validated => configured

        with self._lock, self.db.session() as s:
            repo = SimulationRepository(s)
            active = repo.active()
            if active is not None:
                raise SimulationServiceError(
                    409, "simulation_active", "Another simulation is already running or paused.",
                    {"active_simulation_id": active.id, "active_display_id": active.display_id,
                     "active_status": active.status})
            display_id = format_display_id(repo.max_display_number() + 1)
            sim = Simulation(display_id=display_id, owner_id=user_id, status="running",
                             feedback_mode=feedback_mode, planned_duration_s=planned_duration_s,
                             started_at=self._clock())
            rows = []
            for name in PARAMETERS:
                d = definitions[name]
                row = SimulationParameter(parameter=name, unit=d.unit, validated=d.validated)
                for field, column in _COLUMNS.items():
                    setattr(row, column, normalised[name][field])
                rows.append(row)
            repo.add(sim, rows)
            s.flush()
            self._record(s, user_id, "simulation_start", display_id,
                         {"simulation_id": sim.id, "display_id": display_id, "user_id": user_id,
                          "feedback_mode": feedback_mode, "planned_duration_s": planned_duration_s,
                          "settings": normalised},
                         f"Simulation {display_id} started")
            return self._to_dict(s, sim, rows)

    def _check_automatic_allowed(self, cfg: SystemConfig) -> None:
        """Automatic feedback only when every linked actuator is on a simulated device (Req 21.8)."""
        offending = []
        for name, d in cfg.simulation_parameters.items():
            if d.actuator_id is None:
                continue
            act = cfg.actuator(d.actuator_id)
            device = cfg.device(act.device_id) if act else None
            if device is None or not device.simulated:
                offending.append(d.actuator_id)
        if offending:
            raise SimulationServiceError(422, "automatic_requires_simulated_actuators",
                                         "Automatic feedback is allowed only with simulated actuators.",
                                         {"actuators": sorted(set(offending))})

    # ------------------------------------------------------------------ lifecycle
    def pause(self, sim_id: str, actor: str) -> dict:
        """``running -> paused`` (Requirement 15.1)."""
        with self._lock, self.db.session() as s:
            sim = self._transition(s, sim_id, "paused", ("running",))
            self._pauses.setdefault(sim.id, [0.0, None])[1] = self._clock()
            self._record(s, actor, "simulation_pause", sim.display_id,
                         {"simulation_id": sim.id, "display_id": sim.display_id},
                         f"Simulation {sim.display_id} paused")
            return self._to_dict(s, sim)

    def resume(self, sim_id: str, actor: str) -> dict:
        """``paused -> running`` (Requirement 15.2)."""
        with self._lock, self.db.session() as s:
            sim = self._transition(s, sim_id, "running", ("paused",))
            acc = self._pauses.setdefault(sim.id, [0.0, None])
            if acc[1] is not None:
                acc[0] += max(0.0, (self._clock() - acc[1]).total_seconds())
                acc[1] = None
            self._record(s, actor, "simulation_resume", sim.display_id,
                         {"simulation_id": sim.id, "display_id": sim.display_id},
                         f"Simulation {sim.display_id} resumed")
            return self._to_dict(s, sim)

    def stop(self, sim_id: str, actor: str, reason: str | None = None) -> dict:
        """``running | paused -> stopped`` with reason ``user_stop`` (Requirement 15.3)."""
        return self.finalize(sim_id, "stopped", "user_stop", actor=actor, note=reason)

    def finalize(self, sim_id: str, status: str, reason: str, *, actor: str = "system",
                 note: str | None = None, final_values: dict[str, float | None] | None = None,
                 now: datetime | None = None) -> dict:
        """End an active simulation with ``status`` and store end time, reason and final values.

        ``final_values`` defaults to the latest stored reading of each parameter that is linked
        to this simulation (``None`` for a parameter with no reading) (Requirement 11.4).
        """
        if status not in END_STATUSES:
            raise SimulationServiceError(422, "invalid_end_status", "Unknown end status.",
                                         {"status": status, "allowed": list(END_STATUSES)})
        with self._lock, self.db.session() as s:
            sim = self._transition(s, sim_id, status, ACTIVE_STATUSES)
            self._end(s, sim, status, reason, now or self._clock(), final_values)
            details = {"simulation_id": sim.id, "display_id": sim.display_id, "owner_id": sim.owner_id,
                       "status": status,
                       "termination_reason": reason, "final_values": sim.final_values_json}
            if note:
                details["note"] = note[:500]
            action = "simulation_complete" if status == "completed" else f"simulation_{status}"
            self._record(s, actor, action, sim.display_id, details,
                         f"Simulation {sim.display_id} ended: {status} ({reason})")
            return self._to_dict(s, sim)

    def running_seconds(self, sim: dict, now: datetime | None = None) -> float:
        """Elapsed running time of an active simulation (paused intervals excluded)."""
        now = now or self._clock()
        started = datetime.fromisoformat(sim["started_at"])
        paused, since = self._pauses.get(sim["id"], [0.0, None])
        if since is not None:
            paused += max(0.0, (now - since).total_seconds())
        return max(0.0, (now - started).total_seconds() - paused)

    def complete_if_due(self, sim: dict, now: datetime | None = None) -> bool:
        """Finalize a running simulation as ``completed`` once its planned duration is reached
        (Requirement 11.7). Returns True when it was completed by this call."""
        planned = sim.get("planned_duration_s")
        if not planned or sim.get("status") != "running":
            return False
        now = now or self._clock()
        if self.running_seconds(sim, now) < planned:
            return False
        try:
            self.finalize(sim["id"], "completed", "planned_duration_reached", now=now)
        except SimulationServiceError as exc:
            if exc.code == "invalid_transition":
                return False  # ended concurrently (stop / emergency stop)
            raise
        return True

    def recover_on_startup(self) -> int:
        """Mark simulations left active by a previous process ``interrupted`` (Requirement 11.5)."""
        count = 0
        with self._lock, self.db.session() as s:
            stmt = select(Simulation).where(Simulation.status.in_(ACTIVE_STATUSES))
            for sim in s.execute(stmt).scalars().all():
                self._end(s, sim, "interrupted", "backend_restart", self._clock(), None)
                self._record(s, "system", "simulation_interrupted", sim.display_id,
                             {"simulation_id": sim.id, "display_id": sim.display_id, "status": "interrupted",
                              "termination_reason": "backend_restart", "final_values": sim.final_values_json},
                             f"Simulation {sim.display_id} interrupted by a backend restart")
                count += 1
        return count

    def _transition(self, s: Session, sim_id: str, to: str, allowed_from: tuple[str, ...]) -> Simulation:
        repo = SimulationRepository(s)
        sim = repo.get(sim_id) or repo.by_display_id(sim_id.upper())
        if sim is None:
            raise SimulationServiceError(404, "simulation_not_found", "Simulation not found.",
                                         {"simulation_id": sim_id})
        if sim.status not in allowed_from:
            raise SimulationServiceError(
                409, "invalid_transition", f"Cannot change a {sim.status} simulation to {to}.",
                {"simulation_id": sim.id, "display_id": sim.display_id, "from": sim.status, "to": to,
                 "allowed_from": list(allowed_from)})
        sim.status = to
        return sim

    def _end(self, s: Session, sim: Simulation, status: str, reason: str, now: datetime,
             final_values: dict[str, float | None] | None) -> None:
        sim.status = status
        sim.termination_reason = reason
        sim.ended_at = now
        sim.final_values_json = final_values if final_values is not None else self._final_values(s, sim.id)
        self._pauses.pop(sim.id, None)
        s.flush()

    def _final_values(self, s: Session, sim_id: str) -> dict[str, float | None]:
        params = self._config().simulation_parameters
        out: dict[str, float | None] = {}
        for name in PARAMETERS:
            key = getattr(params, name).measurement_key if params is not None else None
            value = None
            if key is not None:
                stmt = (select(Telemetry.value)
                        .where(Telemetry.simulation_id == sim_id, Telemetry.measurement_key == key,
                               Telemetry.valid.is_(True), Telemetry.value.is_not(None))
                        .order_by(Telemetry.ts.desc(), Telemetry.id.desc()).limit(1))
                value = s.execute(stmt).scalar()
            out[name] = float(value) if value is not None else None
        return out

    # ------------------------------------------------------------------ read
    def active(self) -> dict | None:
        with self.db.session() as s:
            sim = SimulationRepository(s).active()
            return self._to_dict(s, sim) if sim else None

    def get(self, sim_id: str) -> dict:
        """Look up by internal id or display id (``SIM-0001``); 404 when unknown."""
        with self.db.session() as s:
            repo = SimulationRepository(s)
            sim = repo.get(sim_id) or repo.by_display_id(sim_id.upper())
            if sim is None:
                raise SimulationServiceError(404, "simulation_not_found", "Simulation not found.",
                                             {"simulation_id": sim_id})
            return self._to_dict(s, sim)

    def series(self, sim_id: str, *, since: datetime | None = None, max_points: int = MAX_POINTS) -> dict:
        """Per-parameter chart history for one simulation (Requirements 13.3-13.5).

        For each of the four parameters: readings linked by ``simulation_id`` split into the
        ``simulated`` and ``sensor`` series by their stored source, ``predicted`` points from
        linked predictions (point time = ``created_at + horizon_s``), the ``target`` with its
        reference band (the NORMAL zone, warning low .. warning high), warning and critical
        thresholds, hard limits, the initial value and adjustment markers (user/AI/auto
        adjustments and actuator commands linked to the simulation). Each series is downsampled
        independently to at most ``max_points`` (capped at 2000) with first and last kept.
        ``since`` keeps only points and markers at or after that time.
        """
        max_points = max(2, min(int(max_points), MAX_POINTS))
        params_cfg = self._config().simulation_parameters
        with self.db.session() as s:
            repo = SimulationRepository(s)
            sim = repo.get(sim_id) or repo.by_display_id(sim_id.upper())
            if sim is None:
                raise SimulationServiceError(404, "simulation_not_found", "Simulation not found.",
                                             {"simulation_id": sim_id})
            rows = {r.parameter: r for r in repo.parameters(sim.id)}

            def measurement_key(name: str) -> str:
                d = getattr(params_cfg, name, None) if params_cfg is not None else None
                return d.measurement_key if d is not None else name

            def actuator_id(name: str) -> str | None:
                d = getattr(params_cfg, name, None) if params_cfg is not None else None
                return d.actuator_id if d is not None else None

            # Readings
            stmt = (select(Telemetry.measurement_key, Telemetry.ts, Telemetry.value, Telemetry.source)
                    .where(Telemetry.simulation_id == sim.id, Telemetry.valid.is_(True),
                           Telemetry.value.is_not(None)))
            if since is not None:
                stmt = stmt.where(Telemetry.ts >= since)
            readings: dict[str, dict[str, list]] = {}
            for key, ts, value, source in s.execute(stmt.order_by(Telemetry.ts, Telemetry.id)):
                label = "simulated" if source == "simulated" else "sensor"
                readings.setdefault(key, {}).setdefault(label, []).append((ts, float(value)))

            # Predictions (forecasting fills these later; empty otherwise)
            predicted: dict[str, list] = {}
            pstmt = (select(Prediction).where(Prediction.simulation_id == sim.id)
                     .order_by(Prediction.created_at, Prediction.id))
            for p in s.execute(pstmt).scalars():
                v = _prediction_value(p)
                if p.parameter is None or v is None:
                    continue
                t = p.created_at + timedelta(seconds=p.horizon_s or 0.0)
                if since is not None and t < since:
                    continue
                predicted.setdefault(p.parameter, []).append((t, v))

            # Adjustment markers
            astmt = select(ParameterAdjustment).where(ParameterAdjustment.simulation_id == sim.id)
            estmt = select(ActuatorEvent).where(ActuatorEvent.simulation_id == sim.id)
            if since is not None:
                astmt = astmt.where(ParameterAdjustment.created_at >= since)
                estmt = estmt.where(ActuatorEvent.created_at >= since)
            adjustments = list(s.execute(astmt.order_by(ParameterAdjustment.created_at,
                                                        ParameterAdjustment.id)).scalars())
            commands = list(s.execute(estmt.order_by(ActuatorEvent.created_at)).scalars())

            out_params: dict[str, dict] = {}
            for name in PARAMETERS:
                key = measurement_key(name)
                act = actuator_id(name)
                r = rows.get(name)
                by_label = readings.get(key, {})
                pred = predicted.get(name) or predicted.get(key) or []
                series = {label: _series(label, by_label.get(label, []), max_points)
                          for label in ("simulated", "sensor")}
                series["predicted"] = _series("predicted", pred, max_points)
                markers = [
                    {"t": _iso(a.created_at), "kind": "adjustment", "id": a.id, "origin": a.origin,
                     "actor_id": a.actor_id, "previous_value": a.previous_value,
                     "requested_value": a.requested_value, "applied_value": a.applied_value,
                     "outcome": a.outcome, "reason": a.reason}
                    for a in adjustments if a.parameter in (name, key)
                ]
                markers += [
                    {"t": _iso(c.created_at), "kind": "actuator_command", "id": c.id,
                     "actuator_id": c.actuator_id, "command_type": c.command_type,
                     "previous_value": c.previous_value, "requested_value": c.value,
                     "applied_value": c.applied_value, "result": c.result, "requested_by": c.requested_by}
                    for c in commands if act is not None and c.actuator_id == act
                ]
                markers.sort(key=lambda m: m["t"] or "")
                out_params[name] = {
                    "measurement_key": key,
                    "unit": r.unit if r is not None else None,
                    "initial": r.initial if r is not None else None,
                    "target": None if r is None else {
                        "label": "target", "value": r.target,
                        "band": {"low": r.warn_low, "high": r.warn_high}},
                    "thresholds": None if r is None else {
                        "warning_low": r.warn_low, "warning_high": r.warn_high,
                        "critical_low": r.crit_low, "critical_high": r.crit_high},
                    "limits": None if r is None else {"min": r.min, "max": r.max},
                    "series": series,
                    "adjustments": markers,
                }
            return {
                "simulation": {"id": sim.id, "display_id": sim.display_id, "status": sim.status,
                               "started_at": _iso(sim.started_at), "ended_at": _iso(sim.ended_at)},
                "since": _iso(since),
                "max_points": max_points,
                "parameters": out_params,
            }

    def list(self, *, owner_id: str | None = None, status: str | None = None,
             display_id_like: str | None = None, limit: int = 100,
             before: datetime | None = None) -> list[dict]:
        with self.db.session() as s:
            sims = SimulationRepository(s).list(owner_id, status, display_id_like, limit, before)
            names = self._usernames(s, {x.owner_id for x in sims})
            counts = EventLogRepository(s).counts_by_simulation([x.id for x in sims])
            return [{**self._summary(x, names), "event_count": counts.get(x.id, 0)} for x in sims]

    # ------------------------------------------------------------------ presets
    def save_preset(self, user_id: str, name: str, settings: Any) -> dict:
        clean = (name or "").strip()
        if not 1 <= len(clean) <= PRESET_NAME_MAX:
            raise SimulationServiceError(422, "invalid_preset_name",
                                         f"Preset name must be 1 to {PRESET_NAME_MAX} characters.",
                                         {"max_length": PRESET_NAME_MAX})
        normalised = self._validated(settings)
        with self._lock, self.db.session() as s:
            repo = PresetRepository(s)
            if repo.by_name_for_user(user_id, clean) is not None:
                raise SimulationServiceError(409, "preset_name_exists", "You already have a preset with this name.",
                                             {"name": clean})
            preset = Preset(name=clean, settings_json=normalised, created_by=user_id, created_at=utcnow())
            repo.add(preset)
            s.flush()
            self._record(s, user_id, "preset_save", clean, {"preset_id": preset.id, "user_id": user_id},
                         f"Simulation preset '{clean}' saved")
            return self._preset_dict(preset)

    def list_presets(self, user_id: str) -> list[dict]:
        with self.db.session() as s:
            return [self._preset_dict(p) for p in PresetRepository(s).list_for_user(user_id)]

    def get_preset(self, user_id: str, preset_id: str) -> dict:
        with self.db.session() as s:
            p = PresetRepository(s).get(preset_id)
            if p is None or p.created_by != user_id:
                raise SimulationServiceError(404, "preset_not_found", "Preset not found.", {"preset_id": preset_id})
            return self._preset_dict(p)

    # ------------------------------------------------------------------ helpers
    def _record(self, s: Session, user_id: str, action: str, target: str, details: dict, message: str) -> None:
        if self.events is None:
            return
        self.events.audit(user_id, action, target, details, session=s)
        # The audit call above already writes this action's Event_Log row (one row per action).
        self.events.system("simulation", action, message, details={"user_id": user_id, **{
            k: v for k, v in details.items() if k != "settings"}}, session=s, mirror=False)

    @staticmethod
    def _usernames(s: Session, ids: set[str]) -> dict[str, str]:
        users = UserRepository(s)
        out = {}
        for uid in ids:
            u = users.get(uid)
            if u is not None:
                out[uid] = u.username
        return out

    @staticmethod
    def _summary(sim: Simulation, names: Mapping[str, str]) -> dict:
        return {
            "id": sim.id,
            "display_id": sim.display_id,
            "owner_id": sim.owner_id,
            "owner_username": names.get(sim.owner_id),
            "status": sim.status,
            "feedback_mode": sim.feedback_mode,
            "planned_duration_s": sim.planned_duration_s,
            "started_at": _iso(sim.started_at),
            "ended_at": _iso(sim.ended_at),
            "termination_reason": sim.termination_reason,
            "final_values": sim.final_values_json,
        }

    def _to_dict(self, s: Session, sim: Simulation, rows: list[SimulationParameter] | None = None) -> dict:
        rows = rows if rows is not None else list(SimulationRepository(s).parameters(sim.id))
        out = self._summary(sim, self._usernames(s, {sim.owner_id}))
        params = {}
        for r in rows:
            params[r.parameter] = {"unit": r.unit, "validated": r.validated,
                                   **{field: getattr(r, column) for field, column in _COLUMNS.items()}}
        out["parameters"] = {name: params[name] for name in PARAMETERS if name in params}
        return out

    @staticmethod
    def _preset_dict(p: Preset) -> dict:
        return {"id": p.id, "name": p.name, "settings": p.settings_json, "created_by": p.created_by,
                "created_at": _iso(p.created_at)}
