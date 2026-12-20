"""Example tests for the backend-hosted simulation engine (task 4.1, Requirements 11.6, 12.1-12.7)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.database.models import ActuatorEvent, Simulation, Telemetry, utcnow
from app.simulation.engine import simulation_device_problem

PARAMS = ("ph", "temperature", "oxygen", "flow")
FIELDS = ("initial", "min", "critical_low", "warning_low", "target", "warning_high", "critical_high", "max",
          "significant_change")
KEYS = {"ph": "ph", "temperature": "temperature", "oxygen": "dissolved_oxygen", "flow": "flow_rate"}


def start(client) -> dict:
    body = client.get("/api/v1/simulation/defaults").json()
    settings = {name: {f: body["parameters"][name][f] for f in FIELDS} for name in PARAMS}
    r = client.post("/api/v1/simulation/start", json={"settings": settings})
    assert r.status_code == 201, r.text
    return r.json()


def engine(container):
    e = container.simulation_engine
    e.noise = False  # deterministic values; read when the run is built and on every reading
    return e


def rows(container, simulation_id=None) -> list[Telemetry]:
    with container.db.session() as s:
        stmt = select(Telemetry).order_by(Telemetry.id)
        if simulation_id is not None:
            stmt = stmt.where(Telemetry.simulation_id == simulation_id)
        out = list(s.execute(stmt).scalars())
        s.expunge_all()
        return out


def latest(container, key: str) -> float:
    return [r.value for r in rows(container) if r.measurement_key == key][-1]


def set_status(container, sim_id: str, status: str) -> None:
    with container.db.session() as s:
        s.get(Simulation, sim_id).status = status


def test_first_readings_equal_initial_values_and_are_simulated(client, container):
    sim = start(client)
    result = engine(container).tick(utcnow())
    assert result.status == "sent" and result.readings == 4
    stored = {r.measurement_key: r for r in rows(container)}
    for name in PARAMS:
        r = stored[KEYS[name]]
        assert abs(r.value - sim["parameters"][name]["initial"]) < 1e-9
        assert r.source == "simulated" and r.device_id == "esp32-sim-01" and r.valid


def test_every_reading_is_linked_to_the_simulation(client, container):
    sim = start(client)
    e, t0 = engine(container), utcnow()
    for k in range(3):
        e.tick(t0 + timedelta(seconds=k))
    all_rows = rows(container)
    assert len(all_rows) == 12
    assert {r.simulation_id for r in all_rows} == {sim["id"]}


def test_paused_simulation_produces_no_readings(client, container):
    sim = start(client)
    e, t0 = engine(container), utcnow()
    e.tick(t0)
    set_status(container, sim["id"], "paused")
    for k in range(1, 4):
        assert e.tick(t0 + timedelta(seconds=k)).status == "paused"
    assert len(rows(container)) == 4
    set_status(container, sim["id"], "running")
    assert e.tick(t0 + timedelta(seconds=5)).status == "sent"
    assert len(rows(container)) == 8


def test_actuator_command_is_acknowledged_and_moves_readings(client, container):
    sim = start(client)
    e, t0 = engine(container), utcnow()
    e.tick(t0)
    assert latest(container, "flow_rate") == 20.0
    cmd_id = container.control.manual_command("perfusion_pump", 25.0, "local-dev")["command_id"]
    for k in range(1, 8):
        e.tick(t0 + timedelta(seconds=k))
    with container.db.session() as s:
        cmd = s.get(ActuatorEvent, cmd_id)
        assert cmd.ack_status == "applied" and cmd.applied_value == 25.0
        assert cmd.result in ("acknowledged", "completed")
        assert cmd.simulation_id == sim["id"]
    # gain 1.0 on flow and 1.5 on dissolved oxygen, applied to the +5 uL/min step
    assert 24.0 < latest(container, "flow_rate") <= 25.0
    assert 62.0 + 5.0 < latest(container, "dissolved_oxygen") <= 62.0 + 7.5
    assert latest(container, "ph") == 7.40 and latest(container, "temperature") == 37.0


def test_fault_scenarios_affect_only_their_target(client, container):
    start(client)
    e, t0 = engine(container), utcnow()
    e.tick(t0)
    e.set_fault("sensor_stops", "ph")
    e.tick(t0 + timedelta(seconds=1))
    last = [r for r in rows(container) if r.sequence_number == 2]
    assert {r.measurement_key for r in last} == {"temperature", "dissolved_oxygen", "flow_rate"}

    e.set_fault("parameter_drift", "temperature", drift_per_minute=6.0)
    for k in range(2, 12):
        e.tick(t0 + timedelta(seconds=k))
    assert latest(container, "temperature") > 37.5
    assert latest(container, "ph") == 7.40 and latest(container, "flow_rate") == 20.0
    assert latest(container, "dissolved_oxygen") == 62.0

    e.set_fault("ineffective_correction", "flow")  # resolves to the flow parameter's actuator
    cmd_id = container.control.manual_command("perfusion_pump", 25.0, "local-dev")["command_id"]
    for k in range(12, 18):
        e.tick(t0 + timedelta(seconds=k))
    with container.db.session() as s:
        assert s.get(ActuatorEvent, cmd_id).ack_status == "applied"
    assert latest(container, "flow_rate") == 20.0  # acknowledged, but the plant did not respond


def test_non_simulated_device_is_refused(client, container):
    cfg = container.config_manager.config
    assert simulation_device_problem(cfg) is None
    devices = [d.model_copy(update={"simulated": False}) for d in cfg.devices]
    problem = simulation_device_problem(cfg.model_copy(update={"devices": devices}))
    assert problem is not None and problem.code == "simulation_device_not_simulated"
