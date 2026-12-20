"""Example tests for the simulation configuration, preset and record endpoints (task 3.4)."""

from __future__ import annotations

import copy

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database.models import AuditEvent, Simulation, User
from app.main import create_app
from tests.conftest import make_settings, sign_in

PARAMS = ("ph", "temperature", "oxygen", "flow")
FIELDS = ("initial", "min", "critical_low", "warning_low", "target", "warning_high", "critical_high", "max",
          "significant_change")


def default_settings(client) -> dict:
    body = client.get("/api/v1/simulation/defaults").json()
    return {name: {f: body["parameters"][name][f] for f in FIELDS} for name in PARAMS}


def test_defaults_return_configured_values_units_and_provenance(client):
    r = client.get("/api/v1/simulation/defaults")
    assert r.status_code == 200
    body = r.json()
    assert body["configured"] is True and body["order"] == list(PARAMS)
    oxygen = body["parameters"]["oxygen"]
    assert oxygen["unit"] == "%" and oxygen["oxygen_kind"] == "dissolved_oxygen"
    assert oxygen["validated"] is False and "NOT VALIDATED" in oxygen["basis"]
    assert oxygen["limits"] == {"min": 0.0, "max": 100.0}
    assert body["parameters"]["temperature"]["target"] == 37.0


def test_validate_reports_valid_and_each_violation(client):
    settings = default_settings(client)
    assert client.post("/api/v1/simulation/validate", json={"settings": settings}).json() == {
        "valid": True, "errors": []}
    bad = copy.deepcopy(settings)
    bad["ph"]["warning_low"] = bad["ph"]["target"]  # breaks warning_low < target
    del bad["flow"]
    body = client.post("/api/v1/simulation/validate", json={"settings": bad}).json()
    assert body["valid"] is False
    codes = {(e["parameter"], e["field"], e["code"]) for e in body["errors"]}
    assert ("ph", "warning_low", "order_violation") in codes
    assert ("flow", None, "parameter_missing") in codes


def test_start_creates_running_record_and_second_start_conflicts(client, container):
    settings = default_settings(client)
    r = client.post("/api/v1/simulation/start", json={"settings": settings, "planned_duration_s": 600})
    assert r.status_code == 201, r.text
    sim = r.json()
    assert sim["display_id"] == "SIM-0001" and sim["status"] == "running"
    assert sim["owner_username"] == "local-dev" and sim["started_at"] and sim["ended_at"] is None
    assert sim["planned_duration_s"] == 600 and sim["feedback_mode"] == "advisory"
    assert set(sim["parameters"]) == set(PARAMS)
    assert sim["parameters"]["oxygen"]["unit"] == "%"
    assert {f: sim["parameters"]["ph"][f] for f in FIELDS} == settings["ph"]

    with container.db.session() as s:
        owner = s.execute(select(User).where(User.username == "local-dev")).scalar_one()
        assert sim["owner_id"] == owner.id
        audit = s.execute(select(AuditEvent).where(AuditEvent.action == "simulation_start")).scalar_one()
        assert audit.actor == owner.id and audit.target == "SIM-0001"

    assert client.get("/api/v1/simulation/active").json()["active"]["id"] == sim["id"]
    assert client.get("/api/v1/simulation/SIM-0001").json()["id"] == sim["id"]
    assert client.get(f"/api/v1/simulation/{sim['id']}").json()["display_id"] == "SIM-0001"
    assert client.get("/api/v1/simulation/SIM-9999").status_code == 404

    second = client.post("/api/v1/simulation/start", json={"settings": settings})
    assert second.status_code == 409
    assert second.json()["code"] == "simulation_active"
    assert second.json()["params"]["active_display_id"] == "SIM-0001"
    listed = client.get("/api/v1/simulations").json()
    assert [x["display_id"] for x in listed] == ["SIM-0001"]


def test_start_rejects_invalid_settings_without_creating_a_record(client):
    settings = default_settings(client)
    settings["temperature"]["initial"] = 99.0  # outside min/max
    r = client.post("/api/v1/simulation/start", json={"settings": settings})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "invalid_settings"
    assert {"parameter": "temperature", "field": "initial", "code": "initial_out_of_range"}.items() <= \
        body["errors"][0].items()
    assert client.get("/api/v1/simulation/active").json() == {"active": None}
    assert client.get("/api/v1/simulations").json() == []


def test_display_ids_continue_after_restart(tmp_path):
    def run_once() -> str:
        with TestClient(create_app(make_settings(tmp_path))) as c:
            sign_in(c)
            r = c.post("/api/v1/simulation/start", json={"settings": default_settings(c)})
            assert r.status_code == 201, r.text
            with c.app.state.container.db.session() as s:  # end it so the next run can start
                s.get(Simulation, r.json()["id"]).status = "stopped"
            return r.json()["display_id"]

    assert [run_once(), run_once()] == ["SIM-0001", "SIM-0002"]


def test_presets_are_per_user_with_unique_names(client):
    settings = default_settings(client)
    r = client.post("/api/v1/simulation/presets", json={"name": "Baseline", "settings": settings})
    assert r.status_code == 201, r.text
    preset = r.json()
    assert preset["name"] == "Baseline" and preset["created_by"] and preset["created_at"]
    listed = client.get("/api/v1/simulation/presets").json()
    assert len(listed) == 1 and listed[0]["settings"] == settings  # load returns what was saved

    dup = client.post("/api/v1/simulation/presets", json={"name": "baseline", "settings": settings})
    assert dup.status_code == 409 and dup.json()["code"] == "preset_name_exists"
    bad = copy.deepcopy(settings)
    bad["oxygen"]["max"] = 500.0
    assert client.post("/api/v1/simulation/presets", json={"name": "Bad", "settings": bad}).status_code == 422
    assert client.post("/api/v1/simulation/presets", json={"name": "  ", "settings": settings}).status_code == 422

    admin_auth = client.headers["Authorization"]
    sign_in(client, "member-one", role="member")
    assert client.get("/api/v1/simulation/presets").json() == []
    assert client.post("/api/v1/simulation/presets", json={"name": "Baseline", "settings": settings}).status_code == 201
    client.headers["Authorization"] = admin_auth
    assert len(client.get("/api/v1/simulation/presets").json()) == 1


def test_simulation_endpoints_require_a_session(client):
    client.headers.pop("Authorization")
    for method, path in (("get", "/api/v1/simulation/defaults"), ("post", "/api/v1/simulation/validate"),
                         ("get", "/api/v1/simulation/presets"), ("post", "/api/v1/simulation/presets"),
                         ("post", "/api/v1/simulation/start"), ("get", "/api/v1/simulation/active"),
                         ("get", "/api/v1/simulation/SIM-0001"), ("get", "/api/v1/simulations")):
        assert getattr(client, method)(path).status_code == 401, path
    assert client.get("/api/v1/simulation/scenario").status_code == 200  # still public
