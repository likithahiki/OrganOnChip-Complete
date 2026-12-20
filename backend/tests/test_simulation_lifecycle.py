"""Example tests for the simulation lifecycle (task 4.3, Requirements 11.4, 11.5, 11.7, 15.1-15.3)."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database.models import AuditEvent, Simulation, SystemEvent, Telemetry, User, utcnow
from app.main import create_app
from tests.conftest import make_settings, sign_in

PARAMS = ("ph", "temperature", "oxygen", "flow")
FIELDS = ("initial", "min", "critical_low", "warning_low", "target", "warning_high", "critical_high", "max",
          "significant_change")


class Clock:
    def __init__(self):
        self.now = utcnow()

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += timedelta(seconds=seconds)
        return self.now


def settings_of(client) -> dict:
    body = client.get("/api/v1/simulation/defaults").json()
    return {name: {f: body["parameters"][name][f] for f in FIELDS} for name in PARAMS}


def start(client, **extra) -> dict:
    r = client.post("/api/v1/simulation/start", json={"settings": settings_of(client), **extra})
    assert r.status_code == 201, r.text
    return r.json()


def user_id(container, username="local-dev") -> str:
    with container.db.session() as s:
        return s.execute(select(User.id).where(User.username == username)).scalar_one()


def audit_actions(container, target: str) -> list[tuple[str, str]]:
    with container.db.session() as s:
        rows = s.execute(select(AuditEvent).where(AuditEvent.target == target).order_by(AuditEvent.id)).scalars()
        return [(a.action, a.actor) for a in rows]


def telemetry_count(container, sim_id: str) -> int:
    with container.db.session() as s:
        return len(s.execute(select(Telemetry.id).where(Telemetry.simulation_id == sim_id)).all())


def test_pause_resume_stop_store_status_reason_end_time_and_events(client, container):
    sim = start(client)
    uid = user_id(container)

    r = client.post(f"/api/v1/simulation/{sim['id']}/pause")
    assert r.status_code == 200 and r.json()["status"] == "paused"
    r = client.post(f"/api/v1/simulation/{sim['display_id']}/resume")  # display id also accepted
    assert r.status_code == 200 and r.json()["status"] == "running"
    r = client.post(f"/api/v1/simulation/{sim['id']}/stop", json={"reason": "enough data"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "stopped" and body["termination_reason"] == "user_stop"
    assert body["ended_at"] is not None and set(body["final_values"]) == set(PARAMS)

    with container.db.session() as s:
        row = s.get(Simulation, sim["id"])
        assert row.status == "stopped" and row.termination_reason == "user_stop" and row.ended_at is not None
        types = {e.event_type for e in s.execute(select(SystemEvent)).scalars()}
    assert {"simulation_pause", "simulation_resume", "simulation_stopped"} <= types
    assert audit_actions(container, sim["display_id"]) == [
        ("simulation_start", uid), ("simulation_pause", uid), ("simulation_resume", uid),
        ("simulation_stopped", uid)]
    assert client.get("/api/v1/simulation/active").json() == {"active": None}


def test_invalid_transitions_return_409_with_code(client):
    sim = start(client)
    url = f"/api/v1/simulation/{sim['id']}"
    r = client.post(f"{url}/resume")                      # running -> running
    assert r.status_code == 409 and r.json()["code"] == "invalid_transition"
    assert r.json()["params"]["from"] == "running"
    assert client.post(f"{url}/pause").status_code == 200
    assert client.post(f"{url}/pause").json()["code"] == "invalid_transition"   # paused -> paused
    assert client.post(f"{url}/stop").status_code == 200  # paused -> stopped, no body
    for action in ("pause", "resume", "stop"):            # ended simulations stay ended
        r = client.post(f"{url}/{action}")
        assert r.status_code == 409 and r.json()["code"] == "invalid_transition"
        assert r.json()["params"]["from"] == "stopped"
    assert client.post("/api/v1/simulation/SIM-9999/pause").status_code == 404


def test_lifecycle_endpoints_require_a_session(client):
    sim = start(client)
    anon = TestClient(client.app)
    for action in ("pause", "resume", "stop"):
        assert anon.post(f"/api/v1/simulation/{sim['id']}/{action}").status_code == 401


def test_planned_duration_completes_and_paused_time_does_not_count(client, container):
    clock = Clock()
    container.simulations._clock = clock
    engine = container.simulation_engine
    engine.noise = False
    sim = start(client, planned_duration_s=10)

    assert engine.tick(clock.now).status == "sent"
    clock.advance(4)
    assert engine.tick(clock.now).status == "sent"               # 4 s running
    client.post(f"/api/v1/simulation/{sim['id']}/pause")
    clock.advance(60)                                            # paused time is excluded
    assert engine.tick(clock.now).status == "paused"
    client.post(f"/api/v1/simulation/{sim['id']}/resume")
    clock.advance(5)
    assert engine.tick(clock.now).status == "sent"               # 9 s running: not yet due
    assert container.simulations.get(sim["id"])["status"] == "running"
    clock.advance(1)
    assert engine.tick(clock.now).status == "completed"          # 10 s running
    done = container.simulations.get(sim["id"])
    assert done["status"] == "completed" and done["termination_reason"] == "planned_duration_reached"
    assert done["ended_at"] == clock.now.isoformat()
    assert ("simulation_complete", "system") in audit_actions(container, sim["display_id"])

    produced = telemetry_count(container, sim["id"])
    for _ in range(3):                                           # finalized: no more readings
        assert engine.tick(clock.advance(1)).status == "idle"
    assert telemetry_count(container, sim["id"]) == produced


def test_final_values_are_latest_reading_per_parameter(client, container):
    engine = container.simulation_engine
    engine.noise = False
    sim = start(client)
    t0 = utcnow()
    engine.tick(t0)
    container.control.manual_command("perfusion_pump", 25.0, "local-dev")
    for k in range(1, 8):
        engine.tick(t0 + timedelta(seconds=k))
    with container.db.session() as s:
        latest = {}
        for r in s.execute(select(Telemetry).where(Telemetry.simulation_id == sim["id"])
                           .order_by(Telemetry.ts, Telemetry.id)).scalars():
            latest[r.measurement_key] = r.value
    body = client.post(f"/api/v1/simulation/{sim['id']}/stop").json()
    assert body["final_values"] == {"ph": latest["ph"], "temperature": latest["temperature"],
                                    "oxygen": latest["dissolved_oxygen"], "flow": latest["flow_rate"]}
    assert 24.0 < body["final_values"]["flow"] <= 25.0           # the commanded change is reflected
    assert engine.tick(t0 + timedelta(seconds=9)).status == "idle"


def test_new_simulation_can_start_after_one_ends(client):
    first = start(client)
    assert client.post(f"/api/v1/simulation/{first['id']}/stop").status_code == 200
    second = start(client)
    assert second["display_id"] == "SIM-0002" and second["status"] == "running"
    assert client.get("/api/v1/simulation/active").json()["active"]["id"] == second["id"]


def test_restart_marks_active_simulation_interrupted(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        sign_in(c)
        sim = start(c)
        c.app.state.container.simulation_engine.tick(utcnow())   # one reading -> final values
    with TestClient(create_app(make_settings(tmp_path))) as c:
        sign_in(c)
        after = c.get(f"/api/v1/simulation/{sim['id']}").json()
        assert after["status"] == "interrupted" and after["termination_reason"] == "backend_restart"
        assert after["ended_at"] is not None
        assert all(after["final_values"][p] is not None for p in PARAMS)
        assert c.get("/api/v1/simulation/active").json() == {"active": None}
        assert start(c)["display_id"] == "SIM-0002"
