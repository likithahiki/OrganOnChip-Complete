"""Dashboard-driven configuration edits: targets, profile presets, persistence across restart."""

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings, sign_in


def _profile(client):
    return client.get("/api/v1/config").json()["config"]["experiment_profile"]


def test_set_target_creates_audited_version(client):
    v0 = client.get("/api/v1/config").json()["version_id"]
    r = client.post("/api/v1/config/targets",
                    json={"targets": {"dissolved_oxygen": {"target": 62.5, "tolerance": 3}}, "note": "demo tweak"})
    assert r.status_code == 200, r.text
    assert r.json()["version_id"] > v0
    t = _profile(client)["targets"]["dissolved_oxygen"]
    assert t["target"] == 62.5 and t["tolerance"] == 3
    assert t["basis"].startswith("DEMO PLACEHOLDER - set from dashboard by local-dev")
    audit = {e["event_type"] for e in client.get("/api/v1/events", params={"kind": "audit"}).json()}
    assert "targets_change" in audit
    # the decision engine sees the new target
    status = client.get("/api/v1/analytics/summary").json()["measurements"]["dissolved_oxygen"]
    assert status["target"]["target"] == 62.5


def test_set_target_rejects_unknown_or_invalid(client):
    r = client.post("/api/v1/config/targets", json={"targets": {"ph": {"target": 7.4}}})
    assert r.status_code == 422 and "no target is defined" in r.json()["errors"][0]["msg"]
    r = client.post("/api/v1/config/targets", json={"targets": {"dissolved_oxygen": {"target": 60, "tolerance": 0}}})
    assert r.status_code == 422


def test_profile_preset_switch(client):
    status = client.get("/api/v1/system/status").json()
    assert [p["profile_id"] for p in status["profile_presets"]] == ["demo-sim-profile", "demo-sim-profile-b"]
    r = client.post("/api/v1/config/profile", json={"profile_id": "demo-sim-profile-b"})
    assert r.status_code == 200, r.text
    p = _profile(client)
    assert p["profile_id"] == "demo-sim-profile-b" and p["targets"]["dissolved_oxygen"]["target"] == 66
    assert client.post("/api/v1/config/profile", json={"profile_id": "nope"}).status_code == 422
    assert client.post("/api/v1/config/profile", json={"profile_id": "demo-sim-profile"}).status_code == 200
    assert _profile(client)["targets"]["dissolved_oxygen"]["target"] == 60


def test_dashboard_changes_survive_restart_until_file_is_edited(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as c:
        sign_in(c)
        c.post("/api/v1/config/targets", json={"targets": {"dissolved_oxygen": {"target": 58}}})
    with TestClient(create_app(settings)) as c:
        sign_in(c)
        assert _profile(c)["targets"]["dissolved_oxygen"]["target"] == 58

    edited = tmp_path / "edited.yaml"
    from tests.conftest import DEMO

    edited.write_text(DEMO.read_text(encoding="utf-8").replace('config_name: "Simulation demo (placeholder values)"',
                                                               'config_name: "Edited file"'), encoding="utf-8")
    settings2 = make_settings(tmp_path, config_path=str(edited))
    with TestClient(create_app(settings2)) as c:
        sign_in(c)
        cfg = c.get("/api/v1/config").json()["config"]
        assert cfg["config_name"] == "Edited file"
        assert cfg["experiment_profile"]["targets"]["dissolved_oxygen"]["target"] == 60


def test_control_status_reports_cycles(client, container):
    container.control.tick()
    container.control.tick()
    st = client.get("/api/v1/control/status").json()
    assert st["cycle_count"] == 2 and st["rules"][0]["measurement_key"] == "dissolved_oxygen"


def test_target_change_cancels_pending_proposal(client, container, telemetry):
    from datetime import datetime, timedelta, timezone

    end = datetime.now(timezone.utc)
    for i in range(20, 0, -1):
        telemetry.send({"dissolved_oxygen": 50.0}, ts=end - timedelta(seconds=i))
    container.control.tick()
    p = client.get("/api/v1/control/status").json()["active_proposal"]
    assert p is not None
    assert client.post("/api/v1/config/targets",
                       json={"targets": {"dissolved_oxygen": {"target": 51}}}).status_code == 200
    st = client.get("/api/v1/control/status").json()
    assert st["active_proposal"] is None and st["state"] == "SIMULATION"
    assert client.post("/api/v1/control/approve", json={"proposal_id": p["id"]}).status_code == 409
