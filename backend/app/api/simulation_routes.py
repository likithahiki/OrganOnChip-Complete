"""Simulation configuration, presets and records API (all endpoints need a signed-in user).

* ``GET  /api/v1/simulation/defaults``  configured defaults, units, limits, validated flag, basis
* ``POST /api/v1/simulation/validate``  ``{"settings"}`` -> ``{"valid", "errors"}`` (always 200)
* ``GET  /api/v1/simulation/presets``   the caller's presets
* ``POST /api/v1/simulation/presets``   ``{"name", "settings"}`` -> 201 preset; 409 duplicate name
* ``POST /api/v1/simulation/start``     ``{"settings", "planned_duration_s"?, "feedback_mode"?}``
  -> 201 simulation (status ``running``); 422 invalid settings; 409 another simulation active
* ``GET  /api/v1/simulation/active``    ``{"active": simulation | null}``
* ``POST /api/v1/simulation/{id}/pause``   running -> paused
* ``POST /api/v1/simulation/{id}/resume``  paused -> running
* ``POST /api/v1/simulation/{id}/stop``    ``{"reason"?}`` running|paused -> stopped (``user_stop``)
  (all three: 409 ``invalid_transition`` otherwise, 404 when unknown)
* ``GET  /api/v1/simulation/{id}/series`` ``?since=&max_points=`` (2..2000, default 2000)
  per-parameter chart history: labelled ``simulated``/``sensor``/``predicted`` series, target
  and band, thresholds, initial value and adjustment markers; 404 when unknown
* ``GET  /api/v1/simulation/{id}``      by internal id or display id; 404 when unknown
* ``GET  /api/v1/simulations``          summaries (with ``event_count``), newest first

Error body: ``{"detail", "code", "params"}`` plus ``"errors": [{parameter, field, code, params}]``
for validation failures. This router is mounted after the core router so the public
``GET /simulation/scenario`` keeps matching first.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_user
from app.container import Container
from app.services.auth_service import Principal
from app.services.simulation_service import (
    PRESET_NAME_MAX,
    SimulationService,
    SimulationServiceError,
)
from app.simulation.series import MAX_POINTS as MAX_SERIES_POINTS

simulation_api = APIRouter(prefix="/api/v1", tags=["simulation"])

MAX_PLANNED_DURATION_S = 7 * 24 * 3600


class SettingsIn(BaseModel):
    # Left untyped so the validator, not the request parser, reports every problem.
    settings: Any = None


class PresetIn(SettingsIn):
    name: str = Field(max_length=PRESET_NAME_MAX * 2)


class StartIn(SettingsIn):
    planned_duration_s: int | None = Field(None, gt=0, le=MAX_PLANNED_DURATION_S)
    feedback_mode: Literal["advisory", "automatic"] = "advisory"


class StopIn(BaseModel):
    reason: str | None = Field(None, max_length=500)


def _svc(c: Container = Depends(get_container)) -> SimulationService:
    return c.simulations


def _error(exc: SimulationServiceError) -> JSONResponse:
    body: dict = {"detail": exc.message, "code": exc.code, "params": exc.params}
    if exc.errors is not None:
        body["errors"] = exc.errors
    return JSONResponse(body, status_code=exc.status)


@simulation_api.get("/simulation/defaults")
def defaults(_: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    return svc.defaults()


@simulation_api.post("/simulation/validate")
def validate(body: SettingsIn, _: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    errors = [v.to_dict() for v in svc.validate(body.settings)]
    return {"valid": not errors, "errors": errors}


@simulation_api.get("/simulation/presets")
def list_presets(p: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    return svc.list_presets(p.user_id)


@simulation_api.post("/simulation/presets", status_code=201)
def save_preset(body: PresetIn, p: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    try:
        return svc.save_preset(p.user_id, body.name, body.settings)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.post("/simulation/start", status_code=201)
def start(body: StartIn, p: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    try:
        return svc.create(p.user_id, body.settings, planned_duration_s=body.planned_duration_s,
                          feedback_mode=body.feedback_mode)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.get("/simulation/active")
def active(_: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    return {"active": svc.active()}


@simulation_api.post("/simulation/{sim_id}/pause")
def pause(sim_id: str, p: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    try:
        return svc.pause(sim_id, p.user_id)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.post("/simulation/{sim_id}/resume")
def resume(sim_id: str, p: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    try:
        return svc.resume(sim_id, p.user_id)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.post("/simulation/{sim_id}/stop")
def stop(sim_id: str, body: StopIn | None = None, p: Principal = Depends(require_user),
         svc: SimulationService = Depends(_svc)):
    try:
        return svc.stop(sim_id, p.user_id, body.reason if body else None)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.get("/simulation/{sim_id}/series")
def series(
    sim_id: str,
    since: datetime | None = None,
    max_points: int = Query(MAX_SERIES_POINTS, ge=2, le=MAX_SERIES_POINTS),
    _: Principal = Depends(require_user),
    svc: SimulationService = Depends(_svc),
):
    try:
        return svc.series(sim_id, since=since, max_points=max_points)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.get("/simulation/{sim_id}")
def get_simulation(sim_id: str, _: Principal = Depends(require_user), svc: SimulationService = Depends(_svc)):
    try:
        return svc.get(sim_id)
    except SimulationServiceError as exc:
        return _error(exc)


@simulation_api.get("/simulations")
def list_simulations(
    owner_id: str | None = Query(None, max_length=32),
    status: Literal["running", "paused", "completed", "stopped", "aborted_safety", "failed",
                    "interrupted"] | None = None,
    q: str | None = Query(None, max_length=24, description="Display-id search"),
    before: datetime | None = None,
    limit: int = Query(100, ge=1, le=1000),
    _: Principal = Depends(require_user),
    svc: SimulationService = Depends(_svc),
):
    return svc.list(owner_id=owner_id, status=status, display_id_like=q, limit=limit, before=before)
