"""Example tests for GET /api/v1/simulation/{id}/series (task 4.4, Requirements 13.3-13.5)."""

from __future__ import annotations

from datetime import timedelta

from app.database.models import ParameterAdjustment, Prediction, Telemetry, utcnow
from app.simulation.series import downsample
from tests.test_simulation_engine import KEYS, PARAMS, engine, start


def series(client, sim_id, **params):
    return client.get(f"/api/v1/simulation/{sim_id}/series", params=params)


def add_readings(container, sim_id, key, values, t0, source="simulated", boot="bulk"):
    with container.db.session() as s:
        s.add_all([Telemetry(device_id="esp32-sim-01", sensor_id=f"bulk-{key}", measurement_key=key, value=v,
                             unit="x", ts=t0 + timedelta(seconds=i), timestamp_status="synced", quality="ok",
                             valid=True, source=source, boot_id=boot, sequence_number=i, simulation_id=sim_id)
                   for i, v in enumerate(values)])


def test_shape_labels_targets_thresholds_and_initial(client, container):
    sim = start(client)
    e, t0 = engine(container), utcnow()
    for k in range(3):
        e.tick(t0 + timedelta(seconds=k))
    body = series(client, sim["display_id"]).json()  # display id accepted
    assert body["simulation"]["id"] == sim["id"] and body["max_points"] == 2000
    assert set(body["parameters"]) == set(PARAMS)
    for name in PARAMS:
        p, cfg = body["parameters"][name], sim["parameters"][name]
        assert p["measurement_key"] == KEYS[name] and p["initial"] == cfg["initial"]
        assert p["target"] == {"label": "target", "value": cfg["target"],
                               "band": {"low": cfg["warning_low"], "high": cfg["warning_high"]}}
        assert p["thresholds"] == {k: cfg[k] for k in ("warning_low", "warning_high", "critical_low",
                                                       "critical_high")}
        assert set(p["series"]) == {"simulated", "sensor", "predicted"}
        assert all(p["series"][label]["label"] == label for label in p["series"])
        sim_points = p["series"]["simulated"]["points"]
        assert len(sim_points) == 3 and abs(sim_points[0]["v"] - cfg["initial"]) < 1e-9
        assert p["series"]["sensor"]["points"] == [] and p["series"]["predicted"]["points"] == []
        assert p["adjustments"] == []
    assert series(client, sim["id"]).json() == body  # internal id gives the same answer


def test_only_linked_data_and_markers_are_returned(client, container):
    sim = start(client)
    e, t0 = engine(container), utcnow()
    e.tick(t0)
    add_readings(container, None, "ph", [1.0, 2.0], t0, boot="unlinked")  # not linked: excluded
    add_readings(container, sim["id"], "ph", [7.2], t0 + timedelta(seconds=1), source="live", boot="hw")
    cmd = container.control.manual_command("perfusion_pump", 25.0, "local-dev")["command_id"]
    with container.db.session() as s:
        s.add(ParameterAdjustment(simulation_id=sim["id"], parameter="temperature", origin="user",
                                  previous_value=37.0, requested_value=37.5, applied_value=37.5,
                                  outcome="accepted", reason="test"))
        s.add(Prediction(model_id="m", model_version="1", output_key="ph", input_window_reference={},
                         output_json={"value": 7.35}, simulation_id=sim["id"], parameter="ph",
                         horizon_s=30.0, source="predicted"))
    p = series(client, sim["id"]).json()["parameters"]
    assert [x["v"] for x in p["ph"]["series"]["simulated"]["points"]] == [7.40]
    assert [x["v"] for x in p["ph"]["series"]["sensor"]["points"]] == [7.2]
    assert [x["v"] for x in p["ph"]["series"]["predicted"]["points"]] == [7.35]
    temp_marks = p["temperature"]["adjustments"]
    assert len(temp_marks) == 1 and temp_marks[0]["kind"] == "adjustment"
    assert temp_marks[0]["requested_value"] == 37.5 and temp_marks[0]["origin"] == "user"
    flow_marks = p["flow"]["adjustments"]
    assert [(m["kind"], m["id"]) for m in flow_marks] == [("actuator_command", cmd)]
    params_cfg = container.config_manager.config.simulation_parameters
    for name in ("ph", "oxygen"):  # markers follow each parameter's configured actuator
        expected = [cmd] if getattr(params_cfg, name).actuator_id == "perfusion_pump" else []
        assert [m["id"] for m in p[name]["adjustments"]] == expected


def test_long_history_is_downsampled_keeping_first_and_last(client, container):
    sim = start(client)
    t0 = utcnow()
    values = [float(i % 97) for i in range(5000)]
    values[1234] = 999.0  # spike survives min/max bucketing
    add_readings(container, sim["id"], "temperature", values, t0)
    s = series(client, sim["id"]).json()["parameters"]["temperature"]["series"]["simulated"]
    assert s["total_points"] == 5000 and s["downsampled"] is True
    assert len(s["points"]) <= 2000
    assert s["points"][0]["v"] == values[0] and s["points"][-1]["v"] == values[-1]
    assert s["points"][0]["t"] == t0.isoformat()
    assert 999.0 in [x["v"] for x in s["points"]]
    small = series(client, sim["id"], max_points=100).json()["parameters"]["temperature"]["series"]["simulated"]
    assert len(small["points"]) <= 100 and small["points"][-1]["v"] == values[-1]
    since = series(client, sim["id"], since=(t0 + timedelta(seconds=4990)).isoformat()).json()
    assert since["parameters"]["temperature"]["series"]["simulated"]["total_points"] == 10
    assert series(client, sim["id"], max_points=5000).status_code == 422  # capped at 2000


def test_downsample_function_examples():
    pts = [(i, float(i)) for i in range(10)]
    assert downsample(pts, 2000) == pts
    out = downsample(pts, 4)
    assert len(out) <= 4 and out[0] == pts[0] and out[-1] == pts[-1]
    assert downsample([], 10) == []


def test_unknown_simulation_is_404(client):
    r = series(client, "SIM-9999")
    assert r.status_code == 404 and r.json()["code"] == "simulation_not_found"


def test_series_requires_a_session(client):
    sim = start(client)
    client.headers.pop("Authorization")
    assert series(client, sim["id"]).status_code == 401
