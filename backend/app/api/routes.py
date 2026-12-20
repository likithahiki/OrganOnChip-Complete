"""Core API routes: health, devices, telemetry, config, alerts, analytics, control, events."""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import __version__
from app.api.deps import auth_enabled, get_container, require_device, require_operator, require_reader
from app.config.loader import validate_text
from app.container import Container
from app.database.models import utcnow
from app.database.repositories import (
    AlertRepository,
    ConfigRepository,
    ControlRepository,
    EventRepository,
    PredictionRepository,
    TelemetryRepository,
)
from app.ingestion.schemas import CommandAckIn, HeartbeatIn, IngestResult, TelemetryIn
from app.ingestion.service import IngestionError
from app.services.control_service import ControlError, command_to_dict, proposal_to_dict

router = APIRouter()
api = APIRouter(prefix="/api/v1")


def _iso(dt):
    return dt.isoformat() if dt else None


def _control_error(exc: ControlError) -> HTTPException:
    return HTTPException(exc.status_code, {"message": exc.message, "violations": exc.details})


# ---- health ---------------------------------------------------------------------------------
@router.get("/health", tags=["health"])
def health(c: Container = Depends(get_container)):
    """Backend process health only. Device and sensor health are reported separately in /ready."""
    return {"status": "ok", "version": __version__, "uptime_s": round(time.time() - c.started_at, 1)}


@router.get("/ready", tags=["health"])
def ready(c: Container = Depends(get_container)):
    db_ok = c.db.ping()
    now = time.time()
    loops = {}
    for name, interval in (("analytics", c.config_manager.config.analytics.interval_s),
                           ("control", c.config_manager.config.control.loop_interval_s)):
        last = c.last_loop_at.get(name)
        loops[name] = {"last_run_age_s": round(now - last, 1) if last else None,
                       "ok": (not c.settings.background_services) or (last is not None and now - last < interval * 5 + 10)}
    snap = c.analytics.snapshot
    devices = snap.get("devices") or (c.analytics._device_status(utcnow()) if db_ok else {})
    sensors_fresh = sum(1 for m in snap.get("measurements", {}).values() for s in m["sensors"] if s["status"] == "fresh")
    sensors_enabled = sum(1 for s in c.config_manager.config.sensors if s.enabled)
    body = {
        "ready": db_ok and all(l["ok"] for l in loops.values()),
        "database": {"ok": db_ok, "backend": c.db.engine.dialect.name},
        "config": {"loaded": True, "version_id": c.config_manager.version_id,
                   "name": c.config_manager.config.config_name},
        "loops": loops,
        "devices": {k: v["status"] for k, v in devices.items()},
        "sensors": {"enabled": sensors_enabled, "fresh": sensors_fresh},
    }
    return JSONResponse(body, status_code=200 if body["ready"] else 503)


# ---- overview -------------------------------------------------------------------------------
@api.get("/system/status", tags=["overview"])
def system_status(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    cfg = c.config_manager.config
    snap = c.analytics.snapshot
    with c.db.session() as s:
        alert_counts = AlertRepository(s).active_counts()
        telemetry_rows = TelemetryRepository(s).count()
    sources = sorted({src for m in snap.get("measurements", {}).values() for src in m.get("sources", [])})
    return {
        "system": "Organ-on-Chip System: Growing Life in Fluid", "version": __version__,
        "config_name": cfg.config_name, "config_version_id": c.config_manager.version_id,
        "demo_only": cfg.experiment_profile.demo_only,
        "profile": {"profile_id": cfg.experiment_profile.profile_id, "name": cfg.experiment_profile.name,
                    "version": cfg.experiment_profile.version, "owner": cfg.experiment_profile.owner,
                    "approved_by": cfg.experiment_profile.approved_by,
                    "demo_only": cfg.experiment_profile.demo_only},
        "profile_presets": [{"profile_id": p.profile_id, "name": p.name, "demo_only": p.demo_only}
                            for p in cfg.profile_presets],
        "simulation_disclaimer": cfg.simulation.disclaimer if cfg.simulation else None,
        "data_sources": sources, "database": {"ok": c.db.ping(), "backend": c.db.engine.dialect.name,
                                              "telemetry_rows": telemetry_rows},
        "auth_enabled": auth_enabled(c), "control": c.control.status(), "devices": snap.get("devices", {}),
        "alerts": alert_counts, "analytics_generated_at": snap.get("generated_at"),
        "ingestion": c.ingestion.stats, "server_time": utcnow().isoformat(),
    }


# ---- devices / telemetry -------------------------------------------------------------------
@api.get("/devices", tags=["devices"])
def devices(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    snap = c.analytics.snapshot.get("devices") or c.analytics._device_status(utcnow())
    return list(snap.values())


@api.post("/telemetry", response_model=IngestResult, tags=["telemetry"])
def post_telemetry(payload: TelemetryIn, x_device_token: str | None = Header(None),
                   c: Container = Depends(get_container)):
    require_device(payload.device_id, x_device_token, c)
    try:
        result = c.ingestion.ingest(payload)
    except IngestionError as exc:
        raise HTTPException(exc.status_code, exc.message)
    if result.status == "rejected":
        return JSONResponse(result.model_dump(mode="json"), status_code=422)
    return result


@api.post("/devices/{device_id}/heartbeat", tags=["devices"])
def heartbeat(device_id: str, hb: HeartbeatIn, x_device_token: str | None = Header(None),
              c: Container = Depends(get_container)):
    require_device(device_id, x_device_token, c)
    try:
        c.ingestion.heartbeat(device_id, hb)
    except IngestionError as exc:
        raise HTTPException(exc.status_code, exc.message)
    return {"status": "ok", "server_time": utcnow().isoformat()}


@api.get("/devices/{device_id}/commands", tags=["devices"])
def poll_commands(device_id: str, x_device_token: str | None = Header(None), c: Container = Depends(get_container)):
    require_device(device_id, x_device_token, c)
    if c.config_manager.config.device(device_id) is None:
        raise HTTPException(404, "unknown device")
    return {"commands": c.control.poll_commands(device_id), "server_time": utcnow().isoformat()}


@api.post("/devices/{device_id}/commands/{command_id}/ack", tags=["devices"])
def ack_command(device_id: str, command_id: str, ack: CommandAckIn, x_device_token: str | None = Header(None),
                c: Container = Depends(get_container)):
    require_device(device_id, x_device_token, c)
    try:
        return c.control.acknowledge(device_id, command_id, ack)
    except ControlError as exc:
        raise _control_error(exc)


def _reading(r) -> dict:
    return {"id": r.id, "device_id": r.device_id, "sensor_id": r.sensor_id, "measurement_key": r.measurement_key,
            "value": r.value, "unit": r.unit, "raw_value": r.raw_value, "raw_unit": r.raw_unit, "ts": _iso(r.ts),
            "device_timestamp": _iso(r.device_timestamp), "received_at": _iso(r.received_at),
            "timestamp_status": r.timestamp_status, "quality": r.quality, "valid": r.valid, "source": r.source,
            "sequence_number": r.sequence_number, "detail": r.detail}


@api.get("/telemetry/latest", tags=["telemetry"])
def telemetry_latest(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    """Latest valid reading per configured measurement, with freshness."""
    cfg = c.config_manager.config
    now = utcnow()
    with c.db.session() as s:
        rows = TelemetryRepository(s).latest_valid_per_sensor()
    best: dict[str, object] = {}
    for r in rows:
        if r.measurement_key not in best or r.ts > best[r.measurement_key].ts:
            best[r.measurement_key] = r
    out = []
    for m in cfg.measurements:
        r = best.get(m.measurement_key)
        age = (now - r.ts).total_seconds() if r else None
        out.append({"measurement_key": m.measurement_key, "display_name": m.display_name, "unit": m.unit,
                    "reading": _reading(r) if r else None, "age_s": age,
                    "stale": age is None or age > m.stale_after_seconds})
    return out


@api.get("/telemetry/history", tags=["telemetry"])
def telemetry_history(
    measurement_key: str | None = None, device_id: str | None = None, sensor_id: str | None = None,
    start: datetime | None = None, end: datetime | None = None,
    minutes: float | None = Query(None, gt=0, le=60 * 24 * 31),
    include_invalid: bool = False, limit: int = Query(2000, ge=1, le=20000),
    c: Container = Depends(get_container), _: str = Depends(require_reader),
):
    if minutes and not start:
        start = utcnow() - timedelta(minutes=minutes)
    for name, dt in (("start", start), ("end", end)):
        if dt is not None and dt.tzinfo is None:
            if name == "start":
                start = dt.replace(tzinfo=timezone.utc)
            else:
                end = dt.replace(tzinfo=timezone.utc)
    if start and end and start > end:
        raise HTTPException(422, "start must be before end")
    with c.db.session() as s:
        rows = TelemetryRepository(s).history(measurement_key, device_id, sensor_id, start, end, include_invalid, limit)
    return {"count": len(rows), "limit": limit, "truncated": len(rows) == limit,
            "readings": [_reading(r) for r in rows]}


# ---- configuration --------------------------------------------------------------------------
@api.get("/config", tags=["config"])
def get_config(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    report = validate_text(c.config_manager.raw_text)
    return {**c.config_manager.safe_view(), "warnings": report.warnings,
            "live_control_blockers": report.live_control_blockers, "raw_yaml": c.config_manager.raw_text}


class ConfigText(BaseModel):
    yaml: str = Field(min_length=1, max_length=1_000_000)


@api.post("/config/validate", tags=["config"])
def validate_config(body: ConfigText, _: str = Depends(require_reader)):
    return validate_text(body.yaml).as_dict()


@api.post("/config/apply", tags=["config"])
def apply_config(body: ConfigText, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    _require_not_actuating(c)
    result = c.config_manager.apply(body.yaml, actor)
    if not result["applied"]:
        return JSONResponse(result, status_code=422)
    return result


class TargetChange(BaseModel):
    target: float
    tolerance: float | None = Field(None, gt=0)


class TargetsRequest(BaseModel):
    targets: dict[str, TargetChange] = Field(min_length=1, max_length=50)
    note: str | None = Field(None, max_length=300)


def _require_not_actuating(c: Container) -> None:
    if c.control.status()["state"] in ("ACTUATING", "VERIFYING"):
        raise HTTPException(409, "a command is in progress; change the configuration after it finishes")


@api.post("/config/targets", tags=["config"])
def set_targets(body: TargetsRequest, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    """Change existing experiment targets/tolerances. Creates a new, audited configuration version."""
    _require_not_actuating(c)
    changes = {}
    for key, ch in body.targets.items():
        if not math.isfinite(ch.target):
            raise HTTPException(422, f"target for '{key}' must be a finite number")
        changes[key] = {"target": ch.target, **({"tolerance": ch.tolerance} if ch.tolerance is not None else {})}
    result = c.config_manager.set_targets(changes, body.note, actor)
    if not result["applied"]:
        return JSONResponse(result, status_code=422)
    return result


class ProfileRequest(BaseModel):
    profile_id: str = Field(min_length=1, max_length=64)


@api.post("/config/profile", tags=["config"])
def select_profile(body: ProfileRequest, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    """Switch the active experiment profile to one of the configured `profile_presets`."""
    _require_not_actuating(c)
    result = c.config_manager.select_profile(body.profile_id, actor)
    if not result["applied"]:
        return JSONResponse(result, status_code=422)
    return result


@api.get("/config/versions", tags=["config"])
def config_versions(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    with c.db.session() as s:
        return [{"id": v.id, "hash": v.config_hash, "name": v.config_name, "source": v.source,
                 "created_by": v.created_by, "created_at": _iso(v.created_at), "active": v.active}
                for v in ConfigRepository(s).list()]


# ---- alerts ----------------------------------------------------------------------------------
@api.get("/alerts", tags=["alerts"])
def list_alerts(status: Literal["active", "open", "acknowledged", "resolved"] | None = None,
                limit: int = Query(200, ge=1, le=2000), c: Container = Depends(get_container),
                _: str = Depends(require_reader)):
    with c.db.session() as s:
        return [{"id": a.id, "severity": a.severity, "code": a.code, "message": a.message, "source": a.source,
                 "details": a.details, "status": a.status, "occurrences": a.occurrences,
                 "opened_at": _iso(a.opened_at), "last_seen_at": _iso(a.last_seen_at),
                 "acknowledged_at": _iso(a.acknowledged_at), "acknowledged_by": a.acknowledged_by,
                 "resolved_at": _iso(a.resolved_at), "resolved_by": a.resolved_by}
                for a in AlertRepository(s).list(status, limit)]


@api.post("/alerts/{alert_id}/acknowledge", tags=["alerts"])
def ack_alert(alert_id: int, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    if c.alerts.acknowledge(alert_id, actor) is None:
        raise HTTPException(404, "alert not found")
    return {"status": "acknowledged"}


@api.post("/alerts/{alert_id}/resolve", tags=["alerts"])
def resolve_alert(alert_id: int, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    if c.alerts.resolve_by_id(alert_id, actor) is None:
        raise HTTPException(404, "alert not found")
    return {"status": "resolved"}


# ---- analytics -------------------------------------------------------------------------------
@api.get("/analytics/summary", tags=["analytics"])
def analytics_summary(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    snap = c.analytics.snapshot
    if not snap.get("generated_at"):
        snap = c.analytics.tick()
    return {**snap, "model_status": {
        "active_model": c.analytics.baseline.model_id, "version": c.analytics.baseline.model_version,
        "trained": False, "validated": False,
        "description": "Baseline statistical trend model (linear extrapolation). No training data are used, "
                       "and it is not validated. Models trained on uploaded datasets are listed under "
                       "/api/v1/ml/models and are advisory only.",
        "controls_actuators": "Decision rules use measured values; forecasts are used only when a rule sets use_prediction.",
    }}


@api.get("/predictions", tags=["analytics"])
def predictions(measurement_key: str | None = None, limit: int = Query(100, ge=1, le=1000),
                c: Container = Depends(get_container), _: str = Depends(require_reader)):
    with c.db.session() as s:
        return [{"id": p.id, "model_id": p.model_id, "model_version": p.model_version, "output_key": p.output_key,
                 "output": p.output_json, "confidence": p.confidence, "validated_model": p.validated_model,
                 "input_window_reference": p.input_window_reference, "created_at": _iso(p.created_at)}
                for p in PredictionRepository(s).recent(measurement_key, limit)]


# ---- control -----------------------------------------------------------------------------------
@api.get("/control/status", tags=["control"])
def control_status(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    return c.control.status()


@api.get("/control/proposals", tags=["control"])
def list_proposals(status: str | None = None, limit: int = Query(100, ge=1, le=1000),
                   c: Container = Depends(get_container), _: str = Depends(require_reader)):
    with c.db.session() as s:
        return [proposal_to_dict(p) for p in ControlRepository(s).proposals(status, limit)]


class ProposalRequest(BaseModel):
    actuator_id: str = Field(min_length=1, max_length=64)
    value: float
    note: str | None = Field(None, max_length=500)


@api.post("/control/proposals", tags=["control"])
def create_proposal(body: ProposalRequest | None = Body(None), actor: str = Depends(require_operator),
                    c: Container = Depends(get_container)):
    """Without a body: evaluate the decision rules now (creates a proposal if one is warranted).
    With a body: a manual command request, which passes the same interlocks (cannot bypass limits)."""
    if body is None:
        c.analytics.tick()
        c.control.tick()
        return c.control.status()
    try:
        return c.control.manual_command(body.actuator_id, body.value, actor, body.note)
    except ControlError as exc:
        raise _control_error(exc)


class Decision(BaseModel):
    proposal_id: str = Field(min_length=1, max_length=32)
    note: str | None = Field(None, max_length=500)


@api.post("/control/approve", tags=["control"])
def approve(body: Decision, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        return c.control.approve(body.proposal_id, actor, body.note)
    except ControlError as exc:
        raise _control_error(exc)


@api.post("/control/reject", tags=["control"])
def reject(body: Decision, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        c.control.reject(body.proposal_id, actor, body.note)
    except ControlError as exc:
        raise _control_error(exc)
    return {"status": "rejected"}


class Reason(BaseModel):
    reason: str = Field("operator request", min_length=1, max_length=500)


@api.post("/control/emergency-stop", tags=["control"])
def emergency_stop(body: Reason | None = Body(None), actor: str = Depends(require_operator),
                   c: Container = Depends(get_container)):
    return c.control.emergency_stop(actor, (body or Reason()).reason)


@api.post("/control/emergency-stop/reset", tags=["control"])
def reset_estop(body: Reason, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        c.control.reset_emergency_stop(actor, body.reason)
    except ControlError as exc:
        raise _control_error(exc)
    return c.control.status()


@api.post("/control/fault/reset", tags=["control"])
def reset_fault(body: Reason, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        c.control.reset_fault(actor, body.reason)
    except ControlError as exc:
        raise _control_error(exc)
    return c.control.status()


class ModeRequest(BaseModel):
    mode: Literal["simulation", "monitoring", "manual", "supervised_auto"]


@api.post("/control/mode", tags=["control"])
def set_mode(body: ModeRequest, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        return c.control.set_mode(body.mode, actor)
    except ControlError as exc:
        raise _control_error(exc)


@api.get("/control/trace", tags=["control"])
def control_trace(limit: int = Query(80, ge=1, le=400), c: Container = Depends(get_container),
                  _: str = Depends(require_reader)):
    """Feedback trace, newest first: what each loop cycle sent to the decision engine (inputs), the decision,
    and the resulting approval, command, device acknowledgement and verification. Kept in memory
    (cleared on restart); the permanent record is in proposals, commands and the audit log."""
    return {"entries": c.control.trace(limit), "server_time": utcnow().isoformat()}


class ApprovalMode(BaseModel):
    require_operator_approval: bool


@api.post("/control/approval-mode", tags=["control"])
def approval_mode(body: ApprovalMode, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    """Switch operator approval of rule proposals on/off. OFF is allowed only when all enabled
    actuators are simulated. Creates an audited configuration version."""
    _require_not_actuating(c)
    result = c.config_manager.set_operator_approval(body.require_operator_approval, actor)
    if not result["applied"]:
        return JSONResponse(result, status_code=422)
    return {**result, "status": c.control.status()}


@api.get("/control/commands", tags=["control"])
def list_commands(actuator_id: str | None = None, limit: int = Query(100, ge=1, le=1000),
                  c: Container = Depends(get_container), _: str = Depends(require_reader)):
    with c.db.session() as s:
        return [command_to_dict(x) for x in ControlRepository(s).commands(actuator_id, limit)]


# ---- events ------------------------------------------------------------------------------------
@api.get("/events", tags=["events"])
def events(q: str | None = Query(None, max_length=200), kind: Literal["system", "audit"] | None = None,
           before: datetime | None = None, limit: int = Query(200, ge=1, le=2000),
           c: Container = Depends(get_container), _: str = Depends(require_reader)):
    with c.db.session() as s:
        rows = EventRepository(s).search(q, kind, limit, before)
    for r in rows:
        r["timestamp"] = _iso(r["timestamp"])
    return rows


# ---- simulator scenario (read by the simulator, set from the dashboard) -------------------------
SCENARIOS = ("normal", "gradual_drift", "sudden_spike", "sensor_disconnected", "stale_data", "noisy_sensor",
             "actuator_timeout", "device_offline")


class ScenarioRequest(BaseModel):
    scenario: Literal["normal", "gradual_drift", "sudden_spike", "sensor_disconnected", "stale_data",
                      "noisy_sensor", "actuator_timeout", "device_offline"]
    target_measurement: str | None = Field(None, max_length=64)


@api.get("/simulation/scenario", tags=["simulation"])
def get_scenario(c: Container = Depends(get_container)):
    return {"available": SCENARIOS, **c.runtime.get("sim_scenario", {"scenario": "normal", "target_measurement": None})}


@api.post("/simulation/scenario", tags=["simulation"])
def set_scenario(body: ScenarioRequest, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    if c.config_manager.config.simulation is None:
        raise HTTPException(409, "the active configuration has no simulation section")
    value = {"scenario": body.scenario, "target_measurement": body.target_measurement, "set_by": actor,
             "set_at": utcnow().isoformat()}
    c.runtime.put("sim_scenario", value)
    c.events.audit(actor, "sim_scenario", body.scenario, value)
    return value
