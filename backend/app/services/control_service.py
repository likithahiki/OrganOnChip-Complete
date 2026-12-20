"""Closed-loop control orchestration.

sense -> validate -> process -> predict -> decide -> (approve) -> actuate -> verify -> record

All state changes go through the state machine and are persisted, audited and
visible in the event log. Only one command is in flight at a time.
"""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timedelta

from app.actuators.drivers import DeviceCommandQueueDriver, command_payload
from app.config.schema import SystemConfig, live_control_blockers
from app.database.base import Database
from app.database.models import ActuatorEvent, ControlProposal, utcnow
from app.database.repositories import ControlRepository
from app.decision.engine import evaluate_rule, verify_response
from app.decision.state_machine import (
    IDLE_STATES,
    ControlState,
    check_transition,
    idle_state_for_mode,
)
from app.ingestion.schemas import CommandAckIn
from app.safety.interlocks import check_command, check_safe_state_command
from app.services.alerts import AlertService
from app.services.analytics_service import AnalyticsService
from app.services.events import EventRecorder
from app.services.runtime import RuntimeStore

S = ControlState
RULE_ALERT_CODES = (
    "ACTUATOR_STATE_UNKNOWN", "INSUFFICIENT_DATA", "STALE_DATA_BLOCKED_CONTROL", "LOW_DATA_QUALITY",
    "SENSOR_DISAGREEMENT_BLOCKED_CONTROL", "PREDICTION_UNAVAILABLE", "LOW_PREDICTION_QUALITY",
    "ACTUATOR_AT_LIMIT", "COMMAND_BLOCKED",
)
DEFAULT_STATE = {
    "mode": None, "state": S.INITIALIZING.value, "active_proposal_id": None, "active_command_id": None,
    "verify": None, "fault": None, "estop": None, "last_action_at": {}, "actuator_values": {},
    "last_decisions": {}, "history": [],
}


class ControlError(Exception):
    def __init__(self, status_code: int, message: str, details: list[str] | None = None):
        self.status_code = status_code
        self.message = message
        self.details = details or []
        super().__init__(message)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class ControlService:
    def __init__(self, db: Database, config_provider, runtime: RuntimeStore, analytics: AnalyticsService,
                 alerts: AlertService, events: EventRecorder):
        self.db = db
        self._config = config_provider
        self.runtime = runtime
        self.analytics = analytics
        self.alerts = alerts
        self.events = events
        self.driver = DeviceCommandQueueDriver()
        self._lock = threading.RLock()
        # In-memory feedback trace (what each loop cycle sent to the decision engine and what changed).
        # The permanent record stays in the database (proposals, actuator events, audit log).
        self._trace: deque[dict] = deque(maxlen=400)
        self._trace_seq = 0

    # ---- feedback trace ----------------------------------------------------------------
    def _trace_add(self, kind: str, text: str, at: datetime, **fields) -> dict:
        self._trace_seq += 1
        entry = {"id": self._trace_seq, "kind": kind, "at": _iso(at), "last_at": _iso(at), "count": 1,
                 "text": text, **fields}
        self._trace.append(entry)
        return entry

    def _trace_feedback(self, rule, m, target, actuator, current, stats: dict, prediction: dict | None,
                        since: float | None, d, now: datetime) -> dict:
        mean = stats.get("mean")
        error = (mean - target.target) if (target is not None and mean is not None) else None
        pred = prediction or {}
        inputs = {
            "measurement_key": m.measurement_key, "display_name": m.display_name, "unit": m.unit,
            "precision": m.precision, "mean": mean, "latest": stats.get("latest"), "points": stats.get("count"),
            "window_s": rule.observation_window_s, "completeness": stats.get("completeness"),
            "latest_age_s": stats.get("latest_age_s"), "slope_per_min": stats.get("slope_per_min"),
            "target": target.target if target else None, "tolerance": target.tolerance if target else None,
            "error": error, "forecast": pred.get("value"), "forecast_horizon_s": pred.get("horizon_s"),
            "forecast_model": pred.get("model_id"), "forecast_quality": pred.get("quality"),
            "forecast_used": rule.use_prediction, "actuator_id": actuator.actuator_id,
            "actuator_name": actuator.display_name, "actuator_value": current,
            "actuator_units": actuator.command_units, "seconds_since_last_action": since,
        }
        output = {"action": d.action, "code": d.code, "reason": d.reason, "proposed_value": d.proposed_value,
                  "step": (d.proposed_value - current) if (d.proposed_value is not None and current is not None) else None}
        text = d.reason
        # Collapse repeated identical "no action" outcomes into one row (the loop runs every few seconds).
        if d.action != "propose":
            for e in reversed(self._trace):
                if e["kind"] == "feedback" and e.get("rule_id") != rule.rule_id:
                    continue
                if e["kind"] == "feedback" and e["output"]["code"] == d.code:
                    e.update(last_at=_iso(now), count=e["count"] + 1, inputs=inputs, output=output, text=text)
                    return e
                break
        return self._trace_add("feedback", text, now, rule_id=rule.rule_id, inputs=inputs, output=output)

    def trace(self, limit: int = 100) -> list[dict]:
        with self._lock:
            items = list(self._trace)[-limit:]
        return [dict(e) for e in reversed(items)]

    @property
    def config(self) -> SystemConfig:
        return self._config()

    # ---- persistence helpers -------------------------------------------------------
    def _load(self) -> dict:
        st = self.runtime.get("control", DEFAULT_STATE)
        for k, v in DEFAULT_STATE.items():
            st.setdefault(k, v if not isinstance(v, (dict, list)) else type(v)())
        return st

    def _save(self, st: dict) -> None:
        st["history"] = st["history"][-50:]
        self.runtime.put("control", st)

    def _transition(self, st: dict, new: ControlState, reason: str, session=None) -> None:
        current = S(st["state"])
        if current == new:
            return
        check_transition(current, new)
        st["state"] = new.value
        st["history"].append({"from": current.value, "to": new.value, "reason": reason, "at": _iso(utcnow())})
        self.events.system("control", "state_change", f"{current.value} → {new.value}: {reason}",
                           severity="warning" if new in (S.FAULT, S.EMERGENCY_STOP) else "info",
                           details={"from": current.value, "to": new.value}, session=session)

    def _idle(self, st: dict) -> ControlState:
        return idle_state_for_mode(st["mode"])

    def _fault(self, st: dict, reason: str, session, command_id: str | None = None) -> None:
        st["fault"] = {"reason": reason, "at": _iso(utcnow()), "command_id": command_id}
        st["active_command_id"] = None
        st["verify"] = None
        self._transition(st, S.FAULT, reason, session)
        self.alerts.raise_alert("CONTROL_FAULT", "control", "critical",
                                f"Automatic control stopped: {reason}", {"command_id": command_id},
                                session=session)

    # ---- lifecycle ------------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            cfg = self.config
            st = self._load()
            if st["mode"] not in cfg.experiment_profile.allowed_modes:
                st["mode"] = cfg.operating_mode
            for a in cfg.actuators:
                st["actuator_values"].setdefault(a.actuator_id, a.initial_value)
            with self.db.session() as s:
                repo = ControlRepository(s)
                state = S(st["state"])
                if st.get("estop"):
                    st["state"] = S.EMERGENCY_STOP.value
                elif state == S.FAULT:
                    pass
                elif state in (S.ACTUATING, S.VERIFYING) or repo.in_flight():
                    n = repo.cancel_in_flight_commands("backend restarted while command was in flight")
                    st["state"] = S.MONITORING.value if st["mode"] != "simulation" else S.SIMULATION.value
                    self._fault(st, f"backend restarted during actuation ({n} command(s) cancelled); "
                                    "verify actuator state before resetting", s)
                else:
                    repo.cancel_open_proposals("backend restarted", "system")
                    st["active_proposal_id"] = None
                    st["state"] = self._idle(st).value
                    self.events.system("control", "control_started",
                                       f"Control service started in {st['mode']} mode",
                                       details={"mode": st["mode"]}, session=s)
            self._save(st)

    def on_config_change(self, old: SystemConfig | None, new: SystemConfig) -> None:
        with self._lock:
            st = self._load()
            for a in new.actuators:
                st["actuator_values"].setdefault(a.actuator_id, a.initial_value)
            targets_changed = old is not None and (
                old.experiment_profile.model_dump() != new.experiment_profile.model_dump()
                or [r.model_dump() for r in old.control_rules] != [r.model_dump() for r in new.control_rules])
            if targets_changed and S(st["state"]) in (S.PROPOSAL_PENDING, S.AWAITING_APPROVAL):
                with self.db.session() as s:
                    n = ControlRepository(s).cancel_open_proposals(
                        "experiment profile or control rules changed", "system")
                    st["active_proposal_id"] = None
                    self._transition(st, self._idle(st), f"profile/rules changed; {n} open proposal(s) cancelled", s)
            if st["mode"] not in new.experiment_profile.allowed_modes:
                with self.db.session() as s:
                    ControlRepository(s).cancel_open_proposals("configuration changed", "system")
                    st["active_proposal_id"] = None
                    st["mode"] = "monitoring" if "monitoring" in new.experiment_profile.allowed_modes \
                        else new.operating_mode
                    if S(st["state"]) in IDLE_STATES or S(st["state"]) in (S.PROPOSAL_PENDING, S.AWAITING_APPROVAL):
                        self._transition(st, self._idle(st), "configuration changed", s)
            self._save(st)

    # ---- periodic loop ----------------------------------------------------------------
    def tick(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        with self._lock:
            st = self._load()
            state = S(st["state"])
            st["cycle_count"] = int(st.get("cycle_count") or 0) + 1
            st["last_cycle_at"] = _iso(now)
            with self.db.session() as s:
                self._expire_commands(st, s, now)
                if st.get("estop") or state in (S.FAULT, S.EMERGENCY_STOP, S.INITIALIZING):
                    pass
                elif state == S.ACTUATING:
                    self._process_active_command(st, s, now)
                elif state == S.VERIFYING:
                    self._process_verification(st, s, now)
                elif state == S.AWAITING_APPROVAL:
                    self._process_pending_approval(st, s, now)
                elif state in IDLE_STATES and st["mode"] in ("simulation", "supervised_auto") \
                        and not self._proposals_suspended():
                    self._evaluate_rules(st, s, now)
            self._save(st)

    def _process_pending_approval(self, st: dict, s, now: datetime) -> None:
        p = ControlRepository(s).proposal(st["active_proposal_id"]) if st["active_proposal_id"] else None
        if p is None or p.status != "awaiting_approval":
            st["active_proposal_id"] = None
            self._transition(st, self._idle(st), "no proposal awaiting approval", s)
            return
        if p.expires_at and now > p.expires_at:
            p.status = "expired"
            p.decided_at = now
            p.decided_by = "system"
            st["active_proposal_id"] = None
            if p.rule_id:
                st["last_action_at"][p.rule_id] = _iso(now)
            self._trace_add("expired", "Proposal expired without an operator decision; no change made", now,
                            rule_id=p.rule_id, proposal_id=p.id)
            self._transition(st, self._idle(st), f"proposal {p.id[:8]} expired without approval", s)

    def _process_active_command(self, st: dict, s, now: datetime) -> None:
        repo = ControlRepository(s)
        cmd = repo.command(st["active_command_id"]) if st["active_command_id"] else None
        if cmd is None:
            self._fault(st, "active command record missing", s)
            return
        actuator = self.config.actuator(cmd.actuator_id)
        if cmd.result == "acknowledged":
            st["actuator_values"][cmd.actuator_id] = cmd.applied_value if cmd.applied_value is not None else cmd.value
            v = st.get("verify")
            if v and v.get("command_id") == cmd.id:
                v["ack_at"] = _iso(cmd.acknowledged_at)
                v["due_at"] = _iso(cmd.acknowledged_at + timedelta(seconds=v["verify_window_s"]))
                self._transition(st, S.VERIFYING, f"command {cmd.id[:8]} acknowledged; verifying response", s)
            else:
                cmd.result = "completed"
                st["active_command_id"] = None
                self._transition(st, self._idle(st), f"manual command {cmd.id[:8]} acknowledged", s)
        elif cmd.result == "rejected":
            self._mark_proposal(repo, cmd.proposal_id, "failed")
            self._trace_add("fault", f"Device rejected the command ({cmd.ack_detail or 'no detail'}); loop stopped",
                            now, proposal_id=cmd.proposal_id, command_id=cmd.id)
            self._fault(st, f"device rejected command {cmd.id[:8]}: {cmd.ack_detail or 'no detail'}", s, cmd.id)
        elif cmd.result in ("pending", "sent"):
            timeout = actuator.timeout_s if actuator else 10.0
            if now > cmd.created_at + timedelta(seconds=timeout) or now > cmd.expires_at:
                cmd.result = "timeout"
                cmd.fault = f"no acknowledgement within {timeout:.0f}s"
                self._mark_proposal(repo, cmd.proposal_id, "failed")
                self.alerts.raise_alert("ACTUATOR_TIMEOUT", f"actuator:{cmd.actuator_id}", "critical",
                                        f"{cmd.actuator_id} did not acknowledge command within {timeout:.0f}s",
                                        {"command_id": cmd.id}, session=s)
                self._trace_add("fault", f"No acknowledgement from {cmd.device_id} within {timeout:.0f}s; "
                                "automatic control stopped (FAULT)", now, proposal_id=cmd.proposal_id, command_id=cmd.id)
                self._fault(st, f"actuator {cmd.actuator_id} timeout (no acknowledgement)", s, cmd.id)
        else:
            st["active_command_id"] = None
            self._transition(st, self._idle(st), f"command {cmd.id[:8]} ended with '{cmd.result}'", s)

    def _process_verification(self, st: dict, s, now: datetime) -> None:
        v = st.get("verify")
        if not v:
            self._transition(st, self._idle(st), "no verification context", s)
            return
        due = _parse(v["due_at"])
        if due is None or now < due:
            return
        repo = ControlRepository(s)
        cmd = repo.command(v["command_id"])
        settle = max(5.0, v["verify_window_s"] / 2)
        w = self.analytics.window(v["measurement_key"], settle, now)
        mean = w["stats"].mean
        age = w["stats"].latest_age_s
        m = self.config.measurement(v["measurement_key"])
        stale = age is None or (m is not None and age > m.stale_after_seconds)
        error_after = None if (mean is None or stale) else mean - v["target"]
        ok, message = verify_response(v["error_before"], error_after, v["tolerance"], v["min_improvement_fraction"])
        verification = {"error_before": v["error_before"], "error_after": error_after, "observed_mean": mean,
                        "window_s": settle, "points": w["stats"].count, "passed": ok, "message": message,
                        "evaluated_at": _iso(now)}
        if cmd is not None:
            cmd.verification = verification
            cmd.result = "verified" if ok else "verification_failed"
        self._mark_proposal(repo, v.get("proposal_id"), "verified" if ok else "verification_failed")
        unit = m.unit if m else ""
        before = v["error_before"]
        self._trace_add(
            "verification",
            (f"Feedback after {settle:.0f} s: {m.display_name if m else v['measurement_key']} mean "
             f"{'—' if mean is None else f'{mean:.2f}'} {unit}, error "
             f"{'?' if before is None else f'{before:+.2f}'} → {'—' if error_after is None else f'{error_after:+.2f}'} {unit}: "
             + ("response verified" if ok else f"unexpected response ({message}); loop stopped")),
            now, rule_id=v.get("rule_id"), proposal_id=v.get("proposal_id"), command_id=v["command_id"],
            passed=ok, error_before=before, error_after=error_after, observed_mean=mean, unit=unit, message=message)
        st["verify"] = None
        st["active_command_id"] = None
        st["active_proposal_id"] = None
        if ok:
            self.events.system("control", "verification_passed", f"Response verified: {message}",
                               details={**verification, "measurement_key": v["measurement_key"],
                                        "command_id": v["command_id"]}, session=s)
            self._transition(st, self._idle(st), f"verification passed ({message})", s)
        else:
            self.alerts.raise_alert("UNEXPECTED_RESPONSE", f"rule:{v.get('rule_id')}", "critical",
                                    f"Unexpected response after command: {message}", verification, session=s)
            self._fault(st, f"verification failed: {message}", s, v["command_id"])

    @staticmethod
    def _busy(repo: ControlRepository, actuator_id: str) -> bool:
        return any(c.actuator_id == actuator_id for c in repo.in_flight())

    def _expire_commands(self, st: dict, s, now: datetime) -> None:
        """Expire undelivered commands that are not the active command (e.g. safe-state commands)."""
        for cmd in ControlRepository(s).in_flight():
            if cmd.id != st.get("active_command_id") and now > cmd.expires_at:
                cmd.result = "expired"
                cmd.fault = "not acknowledged before expiry"
                self.events.system("control", "command_expired",
                                   f"{cmd.command_type} command {cmd.id[:8]} for {cmd.actuator_id} expired "
                                   "without acknowledgement", severity="warning",
                                   details={"command_id": cmd.id, "actuator_id": cmd.actuator_id,
                                            "command_type": cmd.command_type}, session=s)
                if cmd.command_type == "safe_state":
                    self.alerts.raise_alert("SAFE_STATE_NOT_CONFIRMED", f"actuator:{cmd.actuator_id}", "critical",
                                            f"{cmd.actuator_id} did not confirm its safe state. Check the "
                                            "hardware and use the physical emergency stop.",
                                            {"command_id": cmd.id}, session=s)

    @staticmethod
    def _mark_proposal(repo: ControlRepository, pid: str | None, status: str) -> None:
        if not pid:
            return
        p = repo.proposal(pid)
        if p is not None:
            p.status = status

    def _rule_inputs(self, rule, now: datetime) -> tuple[dict, dict | None]:
        cfg = self.config
        m = cfg.measurement(rule.measurement_key)
        w = self.analytics.window(rule.measurement_key, rule.observation_window_s, now)
        stats = w["stats"].as_dict()
        if stats["count"] == 0:   # age of the most recent valid reading outside the observation window
            stats["latest_age_s"] = self.analytics.window(rule.measurement_key, cfg.analytics.window_seconds,
                                                          now)["stats"].latest_age_s
        per_sensor = w["per_sensor_latest"]
        if m and m.anomaly.max_sensor_disagreement and len(per_sensor) >= 2:
            spread = max(per_sensor.values()) - min(per_sensor.values())
            stats["disagreement"] = spread > m.anomaly.max_sensor_disagreement
        if rule.use_prediction:
            long_w = self.analytics.window(rule.measurement_key, cfg.analytics.window_seconds, now)
            prediction = self.analytics.predict(rule.measurement_key, long_w)
        else:
            prediction = (self.analytics.snapshot.get("measurements", {})
                          .get(rule.measurement_key, {}).get("prediction"))
        return stats, prediction

    def _evaluate_rules(self, st: dict, s, now: datetime) -> None:
        cfg = self.config
        repo = ControlRepository(s)
        for rule in cfg.control_rules:
            if not rule.enabled:
                continue
            m = cfg.measurement(rule.measurement_key)
            actuator = cfg.actuator(rule.actuator_id)
            if m is None or actuator is None:
                continue
            stats, prediction = self._rule_inputs(rule, now)
            last = _parse(st["last_action_at"].get(rule.rule_id))
            since = (now - last).total_seconds() if last else None
            current = st["actuator_values"].get(rule.actuator_id)
            target = cfg.experiment_profile.targets.get(rule.measurement_key)
            d = evaluate_rule(rule, m, target, actuator, current, stats, prediction, since)
            st["last_decisions"][rule.rule_id] = {"action": d.action, "reason": d.reason, "at": _iso(now), "code": d.code}
            fb = self._trace_feedback(rule, m, target, actuator, current, stats, prediction, since, d, now)

            source = f"rule:{rule.rule_id}"
            raised = d.alert[0] if d.alert else None
            for code in RULE_ALERT_CODES:
                if code != raised:
                    self.alerts.resolve(code, source, session=s)
            if d.alert:
                code, severity, msg = d.alert
                self.alerts.raise_alert(code, source, severity, msg, session=s)
            if d.action != "propose":
                continue

            violations = check_command(cfg, st["mode"], actuator, d.proposed_value, current,
                                       estop_active=False, fault_active=False,
                                       actuator_busy=self._busy(repo, actuator.actuator_id), automatic=True)
            proposal = ControlProposal(
                rule_id=rule.rule_id, measurement_key=rule.measurement_key, actuator_id=actuator.actuator_id,
                current_value=current, proposed_value=d.proposed_value,
                proposed_action={"type": "set", "actuator_id": actuator.actuator_id, "value": d.proposed_value,
                                 "units": actuator.command_units},
                reason=d.reason, expected_effect=d.expected_effect, uncertainty=d.uncertainty,
                evidence={**d.evidence, "violations": violations},
                rule_or_model_version=f"rule:{rule.rule_id}; config:{self._config_version()}",
                mode=st["mode"], status="pending", created_at=now,
                expires_at=now + timedelta(seconds=cfg.control.proposal_expiry_s),
                simulation_id=self._simulation_id())
            s.add(proposal)
            s.flush()
            fb["proposal_id"] = proposal.id
            if violations:
                self._trace_add("blocked", "Proposal blocked by safety interlocks: " + "; ".join(violations), now,
                                rule_id=rule.rule_id, proposal_id=proposal.id, violations=violations)
                proposal.status = "blocked"
                st["last_action_at"][rule.rule_id] = _iso(now)
                self.alerts.raise_alert("COMMAND_BLOCKED", source, "warning",
                                        f"Proposal blocked by interlocks: {'; '.join(violations)}",
                                        {"proposal_id": proposal.id}, session=s)
                self.events.system("control", "proposal_blocked", f"Proposal {proposal.id[:8]} blocked",
                                   severity="warning", details={"violations": violations}, session=s)
                continue
            st["active_proposal_id"] = proposal.id
            self._transition(st, S.PROPOSAL_PENDING, f"rule {rule.rule_id} proposed an adjustment", s)
            self.events.system("control", "proposal_created", d.reason,
                               details={"proposal_id": proposal.id, "rule_id": rule.rule_id}, session=s)
            if cfg.control.require_operator_approval:
                proposal.status = "awaiting_approval"
                self._transition(st, S.AWAITING_APPROVAL, "operator approval required", s)
                self._trace_add("awaiting_approval", "Proposal waiting for operator approval", now,
                                rule_id=rule.rule_id, proposal_id=proposal.id)
            else:
                proposal.status = "approved"
                proposal.decided_by = "system:auto"
                proposal.decided_at = now
                self._trace_add("approval", "Auto-approved (operator approval switched off for this profile)", now,
                                rule_id=rule.rule_id, proposal_id=proposal.id, actor="system:auto")
                self._dispatch(st, s, actuator, d.proposed_value, proposal, "system:auto", "system:auto", now)
            break  # one action at a time

    def _config_version(self) -> str:
        return str(getattr(self, "_config_version_provider", lambda: "?")())

    def _proposals_suspended(self) -> bool:
        """True while the active simulation is paused: no new proposals (Requirement 15.1)."""
        provider = getattr(self, "_proposals_suspended_provider", None)
        return bool(provider()) if provider is not None else False

    def _simulation_id(self) -> str | None:
        """Simulation the hosted engine is running, so proposals/commands link to it (Req 11.6)."""
        provider = getattr(self, "_simulation_id_provider", None)
        return provider() if provider is not None else None

    def _dispatch(self, st: dict, s, actuator, value: float, proposal: ControlProposal | None,
                  requested_by: str, approved_by: str | None, now: datetime, command_type: str = "set") -> ActuatorEvent:
        cfg = self.config
        device = cfg.device(actuator.device_id)
        cmd = ActuatorEvent(
            actuator_id=actuator.actuator_id, device_id=actuator.device_id,
            proposal_id=proposal.id if proposal else None, command_type=command_type, value=value,
            previous_value=st["actuator_values"].get(actuator.actuator_id), units=actuator.command_units,
            requested_by=requested_by, approved_by=approved_by, simulated=bool(device and device.simulated),
            created_at=now, expires_at=now + timedelta(seconds=cfg.control.command_expiry_s), result="pending",
            simulation_id=self._simulation_id())
        self.driver.dispatch(s, cmd)
        s.flush()
        if command_type == "set":
            st["active_command_id"] = cmd.id
            if proposal is not None:
                proposal.status = "dispatched"
                rule = next((r for r in cfg.control_rules if r.rule_id == proposal.rule_id), None)
                target = cfg.experiment_profile.targets.get(proposal.measurement_key or "")
                if rule and target:
                    st["verify"] = {
                        "proposal_id": proposal.id, "command_id": cmd.id, "rule_id": rule.rule_id,
                        "measurement_key": rule.measurement_key, "target": target.target,
                        "tolerance": target.tolerance, "error_before": proposal.evidence.get("error"),
                        "verify_window_s": rule.verify_window_s,
                        "min_improvement_fraction": rule.min_improvement_fraction, "due_at": None,
                    }
                    st["last_action_at"][rule.rule_id] = _iso(now)
            self._transition(st, S.ACTUATING, f"command {cmd.id[:8]} sent to {actuator.actuator_id}", s)
        prev = cmd.previous_value
        self._trace_add(
            "command",
            f"{'Safe-state command' if command_type == 'safe_state' else 'Command'} sent to {actuator.device_id}: "
            f"{actuator.display_name} {'?' if prev is None else f'{prev:g}'} → {value:g} {actuator.command_units}"
            f"{' (SIMULATED actuator)' if cmd.simulated else ''}",
            now, rule_id=proposal.rule_id if proposal else None, proposal_id=proposal.id if proposal else None,
            command_id=cmd.id, actuator_id=actuator.actuator_id, previous_value=prev, value=value,
            units=actuator.command_units, requested_by=requested_by, approved_by=approved_by,
            command_type=command_type, simulated=cmd.simulated)
        self.events.system("control", "command_dispatched",
                           f"{command_type} {actuator.actuator_id} = {value:g} {actuator.command_units} "
                           f"({'SIMULATED' if cmd.simulated else 'PHYSICAL'}) by {requested_by}",
                           details={**command_payload(cmd), "previous_value": prev,
                                    "requested_by": requested_by}, session=s)
        return cmd

    # ---- operator actions -----------------------------------------------------------
    def approve(self, proposal_id: str, actor: str, note: str | None = None) -> dict:
        now = utcnow()
        with self._lock:
            st = self._load()
            cfg = self.config
            with self.db.session() as s:
                repo = ControlRepository(s)
                p = repo.proposal(proposal_id)
                if p is None:
                    raise ControlError(404, "proposal not found")
                if p.status != "awaiting_approval" or st["active_proposal_id"] != p.id:
                    raise ControlError(409, f"proposal is '{p.status}', not awaiting approval")
                if p.expires_at and now > p.expires_at:
                    raise ControlError(409, "proposal has expired")
                actuator = cfg.actuator(p.actuator_id)
                m = cfg.measurement(p.measurement_key) if p.measurement_key else None
                rule = next((r for r in cfg.control_rules if r.rule_id == p.rule_id), None)
                if rule and m:
                    w = self.analytics.window(rule.measurement_key, rule.observation_window_s, now)
                    age = w["stats"].latest_age_s
                    if age is None or age > m.stale_after_seconds:
                        raise ControlError(409, "input data became stale; approval refused")
                current = st["actuator_values"].get(p.actuator_id)
                violations = check_command(cfg, st["mode"], actuator, p.proposed_value, current,
                                           estop_active=bool(st.get("estop")),
                                           fault_active=S(st["state"]) == S.FAULT,
                                           actuator_busy=self._busy(repo, p.actuator_id), automatic=True)
                if violations:
                    raise ControlError(409, "approval blocked by safety interlocks", violations)
                p.status = "approved"
                p.decided_by = actor
                p.decided_at = now
                p.decision_note = note
                self.events.audit(actor, "proposal_approve", f"proposal:{p.id}", {"note": note}, session=s)
                self._trace_add("approval", f"Approved by {actor}" + (f": {note}" if note else ""), now,
                                rule_id=p.rule_id, proposal_id=p.id, actor=actor)
                cmd = self._dispatch(st, s, actuator, p.proposed_value, p, f"rule:{p.rule_id}", actor, now)
                cmd_id = cmd.id
            self._save(st)
        return {"proposal_id": proposal_id, "command_id": cmd_id}

    def reject(self, proposal_id: str, actor: str, note: str | None = None) -> None:
        now = utcnow()
        with self._lock:
            st = self._load()
            with self.db.session() as s:
                p = ControlRepository(s).proposal(proposal_id)
                if p is None:
                    raise ControlError(404, "proposal not found")
                if p.status != "awaiting_approval":
                    raise ControlError(409, f"proposal is '{p.status}'")
                p.status = "rejected"
                p.decided_by = actor
                p.decided_at = now
                p.decision_note = note
                if p.rule_id:
                    st["last_action_at"][p.rule_id] = _iso(now)
                if st["active_proposal_id"] == p.id:
                    st["active_proposal_id"] = None
                    self._transition(st, self._idle(st), f"proposal rejected by {actor}", s)
                self.events.audit(actor, "proposal_reject", f"proposal:{p.id}", {"note": note}, session=s)
                self._trace_add("rejected", f"Rejected by {actor}; no change made" + (f" ({note})" if note else ""),
                                now, rule_id=p.rule_id, proposal_id=p.id, actor=actor)
            self._save(st)

    def manual_command(self, actuator_id: str, value: float, actor: str, note: str | None = None) -> dict:
        now = utcnow()
        with self._lock:
            st = self._load()
            cfg = self.config
            if st["mode"] == "monitoring":
                raise ControlError(409, "monitoring-only mode does not send actuator commands")
            if S(st["state"]) not in IDLE_STATES:
                raise ControlError(409, f"control is busy ({st['state']}); wait or use emergency stop")
            actuator = cfg.actuator(actuator_id)
            with self.db.session() as s:
                repo = ControlRepository(s)
                current = st["actuator_values"].get(actuator_id)
                violations = check_command(cfg, st["mode"], actuator, value, current,
                                           estop_active=bool(st.get("estop")), fault_active=False,
                                           actuator_busy=self._busy(repo, actuator_id), automatic=False)
                if violations:
                    self.events.audit(actor, "manual_command_blocked", f"actuator:{actuator_id}",
                                      {"value": value, "violations": violations}, session=s)
                    raise ControlError(409, "manual command blocked by safety interlocks", violations)
                self.events.audit(actor, "manual_command", f"actuator:{actuator_id}",
                                  {"value": value, "note": note}, session=s)
                cmd = self._dispatch(st, s, actuator, value, None, actor, actor, now)
                cmd_id = cmd.id
            self._save(st)
        return {"command_id": cmd_id}

    def acknowledge(self, device_id: str, command_id: str, ack: CommandAckIn) -> dict:
        now = utcnow()
        with self._lock:
            st = self._load()
            with self.db.session() as s:
                repo = ControlRepository(s)
                cmd = repo.command(command_id)
                if cmd is None or cmd.device_id != device_id:
                    raise ControlError(404, "command not found for this device")
                if cmd.result not in ("pending", "sent"):
                    self.events.system("control", "late_ack",
                                       f"Acknowledgement for {command_id[:8]} ignored (command is {cmd.result})",
                                       severity="warning", details=ack.model_dump(), session=s)
                    raise ControlError(409, f"command is already '{cmd.result}'")
                if now > cmd.expires_at:
                    cmd.result = "expired"
                    raise ControlError(409, "command expired before acknowledgement")
                cmd.acknowledged_at = now
                cmd.ack_status = ack.status
                cmd.applied_value = ack.applied_value
                cmd.ack_detail = ack.detail
                cmd.result = "acknowledged" if ack.status == "applied" else "rejected"
                if ack.status == "applied":
                    st["actuator_values"][cmd.actuator_id] = ack.applied_value if ack.applied_value is not None \
                        else cmd.value
                applied = ack.applied_value if ack.applied_value is not None else cmd.value
                self._trace_add(
                    "ack",
                    (f"{device_id} applied {cmd.actuator_id} = {applied:g} {cmd.units}" if ack.status == "applied"
                     else f"{device_id} rejected the command: {ack.detail or 'no detail'}")
                    + (" · waiting for the next readings to verify the response"
                       if ack.status == "applied" and cmd.command_type == "set" and cmd.proposal_id else ""),
                    now, proposal_id=cmd.proposal_id, command_id=cmd.id, status=ack.status, applied_value=applied,
                    units=cmd.units, detail=ack.detail)
                self.events.system("control", "command_ack",
                                   f"{cmd.actuator_id} {ack.status} command {command_id[:8]}"
                                   f"{' (' + ack.detail + ')' if ack.detail else ''}",
                                   severity="info" if ack.status == "applied" else "warning",
                                   details={"command_id": command_id, **ack.model_dump()}, session=s)
                if cmd.command_type == "safe_state":
                    pass
                elif st["active_command_id"] == cmd.id and S(st["state"]) == S.ACTUATING:
                    self._process_active_command(st, s, now)
            self._save(st)
        return {"command_id": command_id, "result": cmd.result}

    def poll_commands(self, device_id: str) -> list[dict]:
        now = utcnow()
        out: list[dict] = []
        with self._lock:
            with self.db.session() as s:
                for cmd in ControlRepository(s).pending_for_device(device_id):
                    if now > cmd.expires_at:
                        cmd.result = "expired"
                        continue
                    if cmd.sent_at is None:
                        cmd.sent_at = now
                    cmd.result = "sent"
                    out.append(command_payload(cmd))
        return out

    def emergency_stop(self, actor: str, reason: str) -> dict:
        now = utcnow()
        with self._lock:
            st = self._load()
            cfg = self.config
            safe_cmds: list[str] = []
            not_commanded: list[str] = []
            with self.db.session() as s:
                repo = ControlRepository(s)
                n_prop = repo.cancel_open_proposals(f"emergency stop: {reason}", actor)
                n_cmd = repo.cancel_in_flight_commands(f"emergency stop: {reason}")
                for a in cfg.actuators:
                    problems = check_safe_state_command(cfg, a)
                    if problems:
                        not_commanded.append(f"{a.actuator_id}: {'; '.join(problems)}")
                        continue
                    cmd = self._dispatch(st, s, a, float(a.safe_state), None, actor, actor, now,
                                         command_type="safe_state")
                    safe_cmds.append(cmd.id)
                st["estop"] = {"active": True, "reason": reason, "by": actor, "at": _iso(now)}
                st["active_command_id"] = None
                st["active_proposal_id"] = None
                st["verify"] = None
                self._transition(st, S.EMERGENCY_STOP, f"emergency stop by {actor}: {reason}", s)
                self._trace_add("estop", f"EMERGENCY STOP by {actor} ({reason}); {n_prop} proposal(s) and {n_cmd} "
                                f"command(s) cancelled; loop blocked", now, actor=actor)
                self.alerts.raise_alert("EMERGENCY_STOP", "control", "critical",
                                        f"Emergency stop by {actor}: {reason}",
                                        {"safe_state_commands": safe_cmds, "not_commanded": not_commanded}, session=s)
                if not_commanded:
                    self.alerts.raise_alert("SAFE_STATE_NOT_COMMANDED", "control", "critical",
                                            "Some actuators could not be sent to a safe state: "
                                            + " | ".join(not_commanded), session=s)
                self.events.audit(actor, "emergency_stop", "control",
                                  {"reason": reason, "cancelled_proposals": n_prop, "cancelled_commands": n_cmd,
                                   "safe_state_commands": safe_cmds, "not_commanded": not_commanded}, session=s)
            self._save(st)
        return {"safe_state_commands": safe_cmds, "not_commanded": not_commanded,
                "note": "Software emergency stop is not a substitute for a verified hardware safety mechanism."}

    def reset_emergency_stop(self, actor: str, reason: str) -> None:
        with self._lock:
            st = self._load()
            if not st.get("estop"):
                raise ControlError(409, "emergency stop is not active")
            with self.db.session() as s:
                st["estop"] = None
                st["fault"] = None
                self._transition(st, self._idle(st), f"emergency stop reset by {actor}: {reason}", s)
                self.alerts.resolve("EMERGENCY_STOP", "control", by=actor, session=s)
                self.alerts.resolve("SAFE_STATE_NOT_COMMANDED", "control", by=actor, session=s)
                for a in self.config.actuators:
                    self.alerts.resolve("SAFE_STATE_NOT_CONFIRMED", f"actuator:{a.actuator_id}", by=actor, session=s)
                self.events.audit(actor, "emergency_stop_reset", "control", {"reason": reason}, session=s)
                self._trace_add("reset", f"Emergency stop reset by {actor} ({reason}); loop resumes", utcnow(),
                                actor=actor)
            self._save(st)

    def reset_fault(self, actor: str, reason: str) -> None:
        with self._lock:
            st = self._load()
            if S(st["state"]) != S.FAULT:
                raise ControlError(409, "control is not in FAULT")
            with self.db.session() as s:
                st["fault"] = None
                self._transition(st, self._idle(st), f"fault reset by {actor}: {reason}", s)
                self.alerts.resolve("CONTROL_FAULT", "control", by=actor, session=s)
                self.events.audit(actor, "fault_reset", "control", {"reason": reason}, session=s)
                self._trace_add("reset", f"Fault reset by {actor} ({reason}); loop resumes", utcnow(), actor=actor)
            self._save(st)

    def set_mode(self, mode: str, actor: str) -> dict:
        cfg = self.config
        with self._lock:
            st = self._load()
            if mode not in cfg.experiment_profile.allowed_modes:
                raise ControlError(409, f"mode '{mode}' is not allowed by the experiment profile",
                                   [f"allowed: {', '.join(cfg.experiment_profile.allowed_modes)}"])
            if mode == "supervised_auto":
                physical = [a for a in cfg.actuators
                            if a.enabled and not (cfg.device(a.device_id) and cfg.device(a.device_id).simulated)]
                blockers = live_control_blockers(cfg)
                if physical and blockers:
                    raise ControlError(409, "supervised automatic control of physical actuators is blocked",
                                       blockers)
            if S(st["state"]) in (S.ACTUATING, S.VERIFYING):
                raise ControlError(409, "a command is in progress; wait for it to finish or use emergency stop")
            old = st["mode"]
            with self.db.session() as s:
                ControlRepository(s).cancel_open_proposals(f"mode changed to {mode}", actor)
                st["active_proposal_id"] = None
                st["mode"] = mode
                if S(st["state"]) not in (S.FAULT, S.EMERGENCY_STOP):
                    self._transition(st, self._idle(st), f"mode {old} → {mode} by {actor}", s)
                self.events.audit(actor, "mode_change", "control", {"from": old, "to": mode}, session=s)
            self._save(st)
        return {"mode": mode}

    # ---- views --------------------------------------------------------------------------
    def status(self) -> dict:
        cfg = self.config
        with self._lock:
            st = self._load()
        with self.db.session() as s:
            repo = ControlRepository(s)
            proposal = repo.proposal(st["active_proposal_id"]) if st["active_proposal_id"] else None
            command = repo.command(st["active_command_id"]) if st["active_command_id"] else None
            in_flight = {c.actuator_id for c in repo.in_flight()}
            proposal_view = proposal_to_dict(proposal) if proposal else None
            command_view = command_to_dict(command) if command else None
        actuators = []
        for a in cfg.actuators:
            device = cfg.device(a.device_id)
            simulated = bool(device and device.simulated)
            actuators.append({
                "actuator_id": a.actuator_id, "display_name": a.display_name, "device_id": a.device_id,
                "type": a.type, "model": a.model, "command_units": a.command_units,
                "current_value": st["actuator_values"].get(a.actuator_id), "simulated": simulated,
                "enabled": a.enabled, "hardware_verified": a.hardware_verified,
                "safe_state": a.safe_state, "safe_state_verified": a.safe_state_verified,
                "allowed_min": a.allowed_min, "allowed_max": a.allowed_max,
                "max_change_per_command": a.max_change_per_command, "timeout_s": a.timeout_s,
                "busy": a.actuator_id in in_flight, "limits_basis": a.limits_basis,
            })
        return {
            "mode": st["mode"], "state": st["state"], "estop": st.get("estop"), "fault": st.get("fault"),
            "require_operator_approval": cfg.control.require_operator_approval,
            "automatic_control_enabled": cfg.control.automatic_control_enabled,
            "allowed_modes": cfg.experiment_profile.allowed_modes,
            "live_control_blockers": live_control_blockers(cfg),
            "active_proposal": proposal_view, "active_command": command_view, "verify": st.get("verify"),
            "last_decisions": st.get("last_decisions", {}), "actuators": actuators,
            "cycle_count": int(st.get("cycle_count") or 0), "last_cycle_at": st.get("last_cycle_at"),
            "loop_interval_s": cfg.control.loop_interval_s,
            "rules": [{"rule_id": r.rule_id, "measurement_key": r.measurement_key, "actuator_id": r.actuator_id,
                       "enabled": r.enabled, "use_prediction": r.use_prediction, "basis": r.basis}
                      for r in cfg.control_rules],
            "history": list(reversed(st["history"][-20:])),
        }


def proposal_to_dict(p: ControlProposal) -> dict:
    return {
        "id": p.id, "rule_id": p.rule_id, "measurement_key": p.measurement_key, "actuator_id": p.actuator_id,
        "current_value": p.current_value, "proposed_value": p.proposed_value, "proposed_action": p.proposed_action,
        "reason": p.reason, "expected_effect": p.expected_effect, "uncertainty": p.uncertainty,
        "evidence": p.evidence, "rule_or_model_version": p.rule_or_model_version, "mode": p.mode,
        "status": p.status, "created_at": _iso(p.created_at), "expires_at": _iso(p.expires_at),
        "decided_by": p.decided_by, "decided_at": _iso(p.decided_at), "decision_note": p.decision_note,
    }


def command_to_dict(c: ActuatorEvent) -> dict:
    return {
        "id": c.id, "actuator_id": c.actuator_id, "device_id": c.device_id, "proposal_id": c.proposal_id,
        "command_type": c.command_type, "value": c.value, "previous_value": c.previous_value, "units": c.units,
        "requested_by": c.requested_by, "approved_by": c.approved_by, "simulated": c.simulated,
        "created_at": _iso(c.created_at), "expires_at": _iso(c.expires_at), "sent_at": _iso(c.sent_at),
        "acknowledged_at": _iso(c.acknowledged_at), "ack_status": c.ack_status, "applied_value": c.applied_value,
        "ack_detail": c.ack_detail, "result": c.result, "fault": c.fault, "verification": c.verification,
    }
