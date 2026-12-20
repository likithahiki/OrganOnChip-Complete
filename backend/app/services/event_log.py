"""Persistent, append-only Event_Log (Requirements 23.1, 23.2, 23.5).

Every row records the UTC time, the actor (``user`` with the user's id, or ``system``),
the simulation it belongs to (when any), one of ``EVENT_LOG_CATEGORIES``, a severity,
a translatable description key (``events.*`` in the frontend locale files) with its
parameters, the previous and new value and a result.

Two ways rows are written:

* ``EventRecorder.system`` / ``EventRecorder.audit`` call ``mirror_system`` /
  ``mirror_audit`` so every existing call site also produces an Event_Log row in the same
  database session. ``SYSTEM_MAP`` / ``AUDIT_MAP`` translate each known event type into a
  category and description key; unknown types fall back to a category chosen from the
  component (system events) or ``user_activity`` (audit events) with a generic key, so no
  event is dropped.
* ``log`` for events that the recorder does not see (sign-in history, preference changes).

Safety rules:

* Mirroring never breaks the caller: mapping errors are caught and logged, foreign keys
  (user, simulation) are checked before the row is added, parameters are made JSON-safe
  before the row is added, and database lookups run with autoflush disabled.
* Passwords, tokens, CSRF values, hashes and similar never reach ``params_json``:
  ``scrub`` replaces the value of any key whose name contains a known secret marker.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.database.base import Database
from app.database.models import EVENT_LOG_CATEGORIES, EventLog, Simulation, User, utcnow
from app.database.repositories import EventLogRepository, SimulationRepository, UserRepository

log = logging.getLogger("ooc.event_log")

SEVERITIES = ("info", "warning", "error", "critical")
_SEVERITY_ALIASES = {"debug": "info", "warn": "warning", "fatal": "critical"}

# A key whose lower-cased name contains any of these is never stored in params.
SECRET_KEY_MARKERS = ("password", "passwd", "pwd", "token", "csrf", "secret", "authorization", "cookie",
                      "api_key", "apikey", "hash", "credential", "session_digest")
REDACTED = "[redacted]"
MAX_STRING = 500
MAX_DEPTH = 6
MAX_ITEMS = 100

# Actors that are the system rather than a person.
_SYSTEM_ACTOR_PREFIXES = ("system", "bootstrap", "rule:", "engine")

# Categories whose rows are linked to the active simulation when the event names none.
_SIMULATION_SCOPED = frozenset({"sensor", "parameter_adjustment", "feedback_control", "safety", "ai_prediction"})


def _is_secret_key(key: Any) -> bool:
    k = str(key).lower()
    return any(marker in k for marker in SECRET_KEY_MARKERS)


def scrub(value: Any, _depth: int = 0) -> Any:
    """JSON-safe copy of ``value`` with secret-named keys redacted and long strings cut."""
    if _depth > MAX_DEPTH:
        return "…"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "…"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= MAX_ITEMS:
                break
            out[str(k)] = REDACTED if _is_secret_key(k) else scrub(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        return [scrub(v, _depth + 1) for v in list(value)[:MAX_ITEMS]]
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:  # pragma: no cover - defensive
            pass
    return scrub(str(value), _depth + 1)


def _as_text(value: Any) -> str | None:
    """Previous/new values are stored as text: strings as-is, everything else as JSON."""
    if value is None:
        return None
    if isinstance(value, str):
        return value[:MAX_STRING]
    try:
        return json.dumps(scrub(value), ensure_ascii=False, sort_keys=True)[:2000]
    except (TypeError, ValueError):
        return str(value)[:MAX_STRING]


def normalise_severity(severity: str | None) -> str:
    s = (severity or "info").lower()
    s = _SEVERITY_ALIASES.get(s, s)
    return s if s in SEVERITIES else "info"


# --------------------------------------------------------------------------- mapping
@dataclass
class Mapped:
    """Result of mapping one recorder event onto an Event_Log entry."""

    category: str
    key: str
    params: dict = field(default_factory=dict)
    severity: str | None = None  # None -> the recorder's severity (system) / "info" (audit)
    result: str | None = None
    previous: Any = None
    new: Any = None
    simulation_id: str | None = None


@dataclass(frozen=True)
class SystemRecord:
    component: str
    event_type: str
    message: str
    severity: str
    details: dict


@dataclass(frozen=True)
class AuditRecord:
    actor: str
    action: str
    target: str
    details: dict


def _rx(text: str, pattern: str, group: int = 1, default: str = "") -> str:
    m = re.search(pattern, text or "")
    return m.group(group) if m else default


def _short(value: Any) -> str:
    return str(value or "")[:8]


def _target_id(target: str) -> str:
    return target.split(":", 1)[1] if ":" in (target or "") else (target or "")


def _source_name(source: str) -> str:
    return source.split(":", 1)[1] if ":" in (source or "") else (source or "")


# Alert codes (services/alerts.py, analytics/anomaly.py, control_service.py).
_STALE_CODES = frozenset({"STALE_DATA"})
_MISSING_CODES = frozenset({"NO_DATA"})
_ANOMALY_CODES = frozenset({"SPIKE", "RAPID_CHANGE", "FLATLINE", "DATA_GAP", "SENSOR_DISAGREEMENT"})
_RANGE_CODES = frozenset({"WARNING_LOW", "WARNING_HIGH", "CRITICAL_LOW", "CRITICAL_HIGH"})
_SAFETY_ALERT_CODES = frozenset({"EMERGENCY_STOP", "SAFE_STATE_NOT_COMMANDED", "SAFE_STATE_NOT_CONFIRMED",
                                 "COMMAND_BLOCKED"})


def alert_category(code: str, source: str) -> str:
    if code in _SAFETY_ALERT_CODES:
        return "safety"
    if source.startswith(("measurement:", "device:", "sensor:")):
        return "sensor"
    if source.startswith(("actuator:", "rule:", "control")):
        return "feedback_control"
    return "system_error"


def _alert_opened(e: SystemRecord) -> Mapped:
    code, source = str(e.details.get("code", "")), str(e.details.get("source", ""))
    category = alert_category(code, source)
    name = _source_name(source)
    if code in _STALE_CODES:
        return Mapped(category, "events.sensor_stale", {"parameter": name, "code": code}, result="open")
    if code in _MISSING_CODES:
        return Mapped(category, "events.sensor_missing", {"parameter": name, "code": code}, result="open")
    if code in _ANOMALY_CODES:
        return Mapped(category, "events.sensor_anomaly", {"parameter": name, "code": code}, result="open")
    if code in _RANGE_CODES:
        return Mapped(category, "events.reading_out_of_range", {"parameter": name, "code": code}, result="open")
    return Mapped(category, "events.alert_raised", {"code": code, "source": source}, result="open")


def _alert_resolved(e: SystemRecord) -> Mapped:
    code, source = str(e.details.get("code", "")), str(e.details.get("source", ""))
    category = alert_category(code, source)
    if code in _STALE_CODES | _MISSING_CODES:
        return Mapped(category, "events.sensor_recovered", {"parameter": _source_name(source), "code": code},
                      result="resolved")
    return Mapped(category, "events.alert_cleared", {"code": code, "source": source}, result="resolved")


def _state_change(e: SystemRecord) -> Mapped:
    frm, to = str(e.details.get("from", "")), str(e.details.get("to", ""))
    category = "safety" if to in ("FAULT", "EMERGENCY_STOP") else "feedback_control"
    return Mapped(category, "events.control_state_changed", {"from": frm, "to": to}, previous=frm, new=to)


def _command_dispatched(e: SystemRecord) -> Mapped:
    d = e.details
    actuator = str(d.get("actuator_id", ""))
    if d.get("command_type") == "safe_state":
        return Mapped("safety", "events.safe_state_applied", {"actuator": actuator}, result="dispatched",
                      previous=d.get("previous_value"), new=d.get("value"))
    return Mapped("feedback_control", "events.correction_dispatched", {"actuator": actuator, "value": d.get("value")},
                  result="dispatched", previous=d.get("previous_value"), new=d.get("value"))


def _command_ack(e: SystemRecord) -> Mapped:
    d = e.details
    status = str(d.get("status", ""))
    return Mapped("feedback_control", "events.command_acknowledged",
                  {"command": _short(d.get("command_id")), "status": status},
                  result=status or None, new=d.get("applied_value"))


SYSTEM_MAP: dict[str, Callable[[SystemRecord], Mapped]] = {
    # backend lifecycle
    "startup": lambda e: Mapped("system_error", "events.backend_started", {}),
    "shutdown": lambda e: Mapped("system_error", "events.backend_stopped", {}),
    # authentication / bootstrap
    "operator_tokens_ignored": lambda e: Mapped("authentication", "events.operator_tokens_ignored", {}),
    "admin_bootstrap": lambda e: Mapped("authentication", "events.admin_bootstrap",
                                        {"username": str(e.details.get("username", ""))}, result="created"),
    "admin_bootstrap_failed": lambda e: Mapped("authentication", "events.admin_bootstrap_failed",
                                               {"message": e.message}, result="failed"),
    # sensors and devices
    "diagnostic": lambda e: Mapped("sensor", "events.ingestion_diagnostic", {"message": e.message}),
    "device_reboot": lambda e: Mapped("sensor", "events.device_rebooted",
                                      {"device": _rx(e.message, r"Device (\S+)")},
                                      previous=e.details.get("old"), new=e.details.get("new")),
    "device_connected": lambda e: Mapped("sensor", "events.device_connected",
                                         {"device": str(e.details.get("device_id") or _rx(e.message, r"Device (\S+)"))},
                                         result="connected"),
    "device_disconnected": lambda e: Mapped("sensor", "events.device_disconnected",
                                            {"device": _rx(e.message, r"Device (\S+)")}, result="disconnected"),
    "alert_opened": _alert_opened,
    "alert_resolved": _alert_resolved,
    # AI prediction / training
    "model_error": lambda e: Mapped("ai_prediction", "events.model_error", {"message": e.message}, result="failed"),
    "jobs_interrupted": lambda e: Mapped("ai_training", "events.training_interrupted",
                                         {"count": _rx(e.message, r"^(\d+)", default="0")}, result="interrupted"),
    "dataset_ready": lambda e: Mapped("ai_training", "events.dataset_ready",
                                      {"dataset": _rx(e.message, r"Dataset (\S+)")}, result="ready"),
    "dataset_failed": lambda e: Mapped("ai_training", "events.dataset_failed",
                                       {"dataset": _rx(e.message, r"Dataset (\S+)")}, result="failed"),
    "training_completed": lambda e: Mapped(
        "ai_training", "events.model_trained",
        {"model": (_rx(e.message, r"model '([^']+)'") + " v" + _rx(e.message, r"' v(\d+)")).strip()},
        result="completed"),
    "training_failed": lambda e: Mapped("ai_training", "events.training_failed",
                                        {"job": _rx(e.message, r"job (\S+)")}, result="failed"),
    # configuration
    "config_kept": lambda e: Mapped("system_error", "events.config_kept", {"version": _rx(e.message, r"version (\d+)")}),
    "config_loaded": lambda e: Mapped("system_error", "events.config_loaded",
                                      {"version": _rx(e.message, r"version (\d+)")}),
    # feedback control and safety
    "state_change": _state_change,
    "control_started": lambda e: Mapped("feedback_control", "events.control_started",
                                        {"mode": str(e.details.get("mode") or _rx(e.message, r"in (\S+) mode"))}),
    "verification_passed": lambda e: Mapped("feedback_control", "events.correction_verified",
                                            {"parameter": str(e.details.get("measurement_key", ""))},
                                            result="passed"),
    "command_expired": lambda e: Mapped("feedback_control", "events.command_expired",
                                        {"actuator": str(e.details.get("actuator_id", "")),
                                         "command_type": str(e.details.get("command_type", ""))},
                                        result="expired"),
    "proposal_blocked": lambda e: Mapped("safety", "events.proposal_blocked",
                                         {"violations": e.details.get("violations", [])}, result="blocked"),
    "proposal_created": lambda e: Mapped("feedback_control", "events.proposal_created",
                                         {"rule": str(e.details.get("rule_id", "")), "reason": e.message},
                                         result="proposed"),
    "command_dispatched": _command_dispatched,
    "late_ack": lambda e: Mapped("feedback_control", "events.late_ack",
                                 {"command": _short(e.details.get("command_id")) or _rx(e.message, r"for (\S+)")},
                                 result="ignored"),
    "command_ack": _command_ack,
    # simulation engine
    "engine_attached": lambda e: Mapped("simulation", "events.engine_attached",
                                        {"simulation": _rx(e.message, r"attached to (\S+)"),
                                         "device": str(e.details.get("device_id", ""))}),
    "engine_refused": lambda e: Mapped("simulation", "events.engine_refused",
                                       {"simulation": _rx(e.message, r"cannot run (\S+?):"),
                                        "code": str(e.details.get("code", ""))}, result="refused"),
}

# Default category for system events whose type is not in SYSTEM_MAP.
COMPONENT_CATEGORY: dict[str, str] = {
    "auth": "authentication",
    "simulation": "simulation",
    "ingestion": "sensor",
    "devices": "sensor",
    "analytics": "ai_prediction",
    "ml": "ai_training",
    "control": "feedback_control",
    "safety": "safety",
}


def map_system(e: SystemRecord) -> Mapped:
    fn = SYSTEM_MAP.get(e.event_type)
    if fn is not None:
        return fn(e)
    category = COMPONENT_CATEGORY.get(e.component, "system_error")
    key = "events.system_error" if normalise_severity(e.severity) in ("error", "critical") else "events.system_event"
    return Mapped(category, key, {"component": e.component, "event_type": e.event_type, "message": e.message})


def _sim_audit(key: str, result: str | None = None) -> Callable[[AuditRecord], Mapped]:
    def build(e: AuditRecord) -> Mapped:
        d = e.details
        status = d.get("status")
        return Mapped("simulation", key, {"simulation": str(d.get("display_id") or e.target)},
                      result=result or (str(status) if status else None),
                      new=status, simulation_id=d.get("simulation_id"))
    return build


def _user_update(e: AuditRecord) -> Mapped:
    prev = e.details.get("previous") if isinstance(e.details.get("previous"), dict) else {}
    new = e.details.get("new") if isinstance(e.details.get("new"), dict) else {}
    role_changed = prev.get("role") != new.get("role")
    key = "events.role_changed" if role_changed else "events.user_updated"
    return Mapped("authentication", key, {"user_id": _target_id(e.target), "role": str(new.get("role", ""))},
                  result="updated", previous=prev or None, new=new or None)


AUDIT_MAP: dict[str, Callable[[AuditRecord], Mapped]] = {
    # authentication and accounts
    "user_create": lambda e: Mapped("authentication", "events.user_created",
                                    {"user_id": _target_id(e.target), "username": str(e.details.get("username", "")),
                                     "role": str(e.details.get("role", ""))}, result="created"),
    "user_update": _user_update,
    "password_change": lambda e: Mapped("authentication", "events.password_changed",
                                        {"user_id": _target_id(e.target)}, result="changed"),
    "password_reset": lambda e: Mapped("authentication", "events.password_reset",
                                       {"user_id": _target_id(e.target)}, result="reset", severity="warning"),
    # simulations
    "simulation_start": _sim_audit("events.simulation_started", "running"),
    "simulation_pause": _sim_audit("events.simulation_paused", "paused"),
    "simulation_resume": _sim_audit("events.simulation_resumed", "running"),
    "simulation_stopped": _sim_audit("events.simulation_stopped"),
    "simulation_complete": _sim_audit("events.simulation_completed"),
    "simulation_interrupted": _sim_audit("events.simulation_interrupted"),
    "simulation_aborted_safety": _sim_audit("events.simulation_aborted"),
    "simulation_failed": _sim_audit("events.simulation_failed"),
    "sim_scenario": lambda e: Mapped("simulation", "events.scenario_changed", {"scenario": e.target},
                                     new=e.target),
    "preset_save": lambda e: Mapped("user_activity", "events.preset_saved", {"name": e.target}, result="saved"),
    # user activity
    "alert_acknowledge": lambda e: Mapped("user_activity", "events.alert_acknowledged",
                                          {"code": str(e.details.get("code", ""))}, result="acknowledged"),
    "alert_resolve": lambda e: Mapped("user_activity", "events.alert_resolved_by_user",
                                      {"code": str(e.details.get("code", ""))}, result="resolved"),
    # feedback control, adjustments, safety
    "proposal_approve": lambda e: Mapped("feedback_control", "events.proposal_approved",
                                         {"proposal": _short(_target_id(e.target))}, result="approved"),
    "proposal_reject": lambda e: Mapped("feedback_control", "events.proposal_rejected",
                                        {"proposal": _short(_target_id(e.target))}, result="rejected"),
    "manual_command": lambda e: Mapped("parameter_adjustment", "events.manual_command",
                                       {"actuator": _target_id(e.target), "value": e.details.get("value")},
                                       result="accepted", new=e.details.get("value")),
    "manual_command_blocked": lambda e: Mapped("safety", "events.manual_command_blocked",
                                               {"actuator": _target_id(e.target),
                                                "violations": e.details.get("violations", [])},
                                               result="rejected", severity="warning", new=e.details.get("value")),
    "emergency_stop": lambda e: Mapped("safety", "events.emergency_stop", {"reason": e.details.get("reason")},
                                       result="emergency_stop", severity="critical"),
    "emergency_stop_reset": lambda e: Mapped("safety", "events.emergency_stop_reset",
                                             {"reason": e.details.get("reason")}, result="reset", severity="warning"),
    "fault_reset": lambda e: Mapped("safety", "events.fault_reset", {"reason": e.details.get("reason")},
                                    result="reset", severity="warning"),
    "mode_change": lambda e: Mapped("feedback_control", "events.mode_changed",
                                    {"from": str(e.details.get("from", "")), "to": str(e.details.get("to", ""))},
                                    previous=e.details.get("from"), new=e.details.get("to")),
    # AI training
    "dataset_upload": lambda e: Mapped("ai_training", "events.dataset_uploaded",
                                       {"dataset": _short(_target_id(e.target)),
                                        "filename": str(e.details.get("filename", ""))}, result="uploaded"),
    "dataset_delete": lambda e: Mapped("ai_training", "events.dataset_deleted",
                                       {"dataset": _short(_target_id(e.target))}, result="deleted"),
    "training_start": lambda e: Mapped("ai_training", "events.training_started",
                                       {"job": _short(_target_id(e.target))}, result="queued"),
    "model_validation": lambda e: Mapped("ai_training", "events.model_validated",
                                         {"model": _short(_target_id(e.target))},
                                         result="validated" if e.details.get("validated") else "not_validated",
                                         new=e.details.get("validated")),
    "model_delete": lambda e: Mapped("ai_training", "events.model_deleted",
                                     {"model": _short(_target_id(e.target))}, result="deleted"),
}


def map_audit(e: AuditRecord) -> Mapped:
    fn = AUDIT_MAP.get(e.action)
    if fn is not None:
        return fn(e)
    if (e.target or "").startswith("config_version:"):
        return Mapped("user_activity", "events.config_changed",
                      {"version": _target_id(e.target), "action": e.action}, result="applied")
    return Mapped("user_activity", "events.user_action", {"action": e.action, "target": e.target})


# --------------------------------------------------------------------------- service
class EventLogService:
    """Writes Event_Log rows. All public methods swallow and log their own errors."""

    def __init__(self, db: Database):
        self.db = db
        self._table_ok = False

    # ---- public API -----------------------------------------------------------------
    def log(
        self,
        category: str,
        key: str,
        params: Mapping | None = None,
        *,
        actor_type: str = "system",
        user_id: str | None = None,
        simulation_id: str | None = None,
        severity: str = "info",
        prev: Any = None,
        new: Any = None,
        result: str | None = None,
        session: Session | None = None,
    ) -> bool:
        """Append one row; returns False (never raises) when it could not be written."""
        try:
            if session is not None:
                return self._write(session, category, key, params, actor_type, user_id, simulation_id,
                                   severity, prev, new, result)
            with self.db.session() as s:
                return self._write(s, category, key, params, actor_type, user_id, simulation_id,
                                   severity, prev, new, result)
        except Exception:
            log.warning("event log write failed for %s", key, exc_info=True)
            return False

    def log_user(self, user_id: str | None, category: str, key: str, params: Mapping | None = None,
                 **kw) -> bool:
        """Row attributed to a signed-in user (``actor_type='user'``)."""
        return self.log(category, key, params, actor_type="user", user_id=user_id, **kw)

    def mirror_system(self, session: Session, component: str, event_type: str, message: str,
                      severity: str, details: Mapping | None) -> bool:
        """Event_Log row matching an ``EventRecorder.system`` call (Requirement 23.5)."""
        try:
            e = SystemRecord(component, event_type, message or "", severity or "info", dict(details or {}))
            m = map_system(e)
            params = {**e.details, **m.params}
            if "message" not in params and e.message:
                params["message"] = e.message
            return self._write(session, m.category, m.key, params, "system", None,
                               m.simulation_id or e.details.get("simulation_id"),
                               m.severity or e.severity, m.previous, m.new, m.result)
        except Exception:
            log.warning("event log mirror failed for system event %s", event_type, exc_info=True)
            return False

    def mirror_audit(self, session: Session, actor: str, action: str, target: str,
                     details: Mapping | None) -> bool:
        """Event_Log row matching an ``EventRecorder.audit`` call (Requirement 23.5)."""
        try:
            e = AuditRecord(actor or "", action, target or "", dict(details or {}))
            m = map_audit(e)
            actor_type, user_id, actor_name = self._resolve_actor(session, e.actor)
            params = {**e.details, **m.params, "actor": actor_name}
            if "username" not in params and params.get("user_id"):
                name = self._username(session, str(params["user_id"]))
                if name:
                    params["username"] = name
            return self._write(session, m.category, m.key, params, actor_type, user_id,
                               m.simulation_id or e.details.get("simulation_id"),
                               m.severity or "info", m.previous, m.new, m.result)
        except Exception:
            log.warning("event log mirror failed for audit action %s", action, exc_info=True)
            return False

    # ---- internals --------------------------------------------------------------------
    def _table_available(self) -> bool:
        if not self._table_ok:
            try:
                self._table_ok = inspect(self.db.engine).has_table(EventLog.__tablename__)
            except Exception:
                return False
        return self._table_ok

    def _write(self, s: Session, category: str, key: str, params: Mapping | None, actor_type: str,
               user_id: str | None, simulation_id: Any, severity: str, prev: Any, new: Any,
               result: str | None) -> bool:
        if not self._table_available():
            return False
        if category not in EVENT_LOG_CATEGORIES:
            log.warning("unknown event log category %r for %s; using system_error", category, key)
            category = "system_error"
        clean = scrub(dict(params or {}))
        json.dumps(clean)  # guarantees the JSON column cannot fail at flush time
        with s.no_autoflush:
            if user_id is not None and s.get(User, user_id) is None:
                clean.setdefault("actor_ref", str(user_id))
                user_id = None
            if user_id is not None and "username" not in clean:
                clean["username"] = self._username(s, user_id) or ""
            sim_id = self._resolve_simulation(s, simulation_id, category)
            if sim_id is not None and "simulation" not in clean:
                clean["simulation"] = self._display_id(s, sim_id)
        row = EventLog(
            timestamp=utcnow(),
            actor_type="user" if actor_type == "user" else "system",
            user_id=user_id,
            simulation_id=sim_id,
            category=category,
            severity=normalise_severity(severity),
            description_key=str(key)[:120],
            params_json=clean or None,
            previous_value=_as_text(prev),
            new_value=_as_text(new),
            result=str(result)[:64] if result is not None else None,
        )
        EventLogRepository(s).add(row)
        return True

    @staticmethod
    def _username(s: Session, user_id: str) -> str | None:
        with s.no_autoflush:
            u = s.get(User, user_id)
            return u.username if u is not None else None

    @staticmethod
    def _display_id(s: Session, sim_id: str) -> str:
        sim = s.get(Simulation, sim_id)
        return sim.display_id if sim is not None else sim_id

    @staticmethod
    def _resolve_actor(s: Session, actor: str) -> tuple[str, str | None, str]:
        """(actor_type, user_id, display name) for a recorder actor (user id, username or system tag)."""
        name = (actor or "").strip()
        if not name or name.lower().startswith(_SYSTEM_ACTOR_PREFIXES):
            return "system", None, name or "system"
        with s.no_autoflush:
            users = UserRepository(s)
            u = users.get(name) or users.by_username(name)
        if u is not None:
            return "user", u.id, u.username
        return "user", None, name  # a named person without an account row (e.g. pre-auth actor)

    @staticmethod
    def _resolve_simulation(s: Session, simulation_id: Any, category: str) -> str | None:
        repo = SimulationRepository(s)
        if simulation_id:
            sid = str(simulation_id)
            sim = repo.get(sid) or repo.by_display_id(sid.upper())
            return sim.id if sim is not None else None
        if category in _SIMULATION_SCOPED:
            active = repo.active()
            return active.id if active is not None else None
        return None


__all__ = [
    "AUDIT_MAP",
    "COMPONENT_CATEGORY",
    "EventLogService",
    "Mapped",
    "REDACTED",
    "SYSTEM_MAP",
    "map_audit",
    "map_system",
    "scrub",
]
