"""Closed-loop control: proposal, approval, actuation, acknowledgement, verification and faults.

Time is driven explicitly: readings are posted with past timestamps and the
control loop is ticked with an explicit `now`, so tests do not sleep.
"""

from datetime import datetime, timedelta, timezone

from tests.conftest import DEVICE


def _feed(telemetry, do_value: float, seconds: int = 20, end: datetime | None = None):
    end = end or datetime.now(timezone.utc)
    for i in range(seconds, 0, -1):
        telemetry.send({"dissolved_oxygen": do_value, "flow_rate": 20.0}, ts=end - timedelta(seconds=i))


def _proposal(client, container):
    container.control.tick()
    st = client.get("/api/v1/control/status").json()
    return st, st["active_proposal"]


def test_low_oxygen_creates_explained_proposal(client, container, telemetry):
    _feed(telemetry, 50.0)            # target 60 ± 4 in the demo profile
    st, p = _proposal(client, container)
    assert st["state"] == "AWAITING_APPROVAL"
    assert p["proposed_value"] == 25.0          # 20 + min(10 * 1.0, max step 5)
    assert "below target" in p["reason"]
    assert p["evidence"]["points"] >= 5 and p["evidence"]["target_basis"].startswith("DEMO")


def test_full_cycle_approve_ack_verify(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    r = client.post("/api/v1/control/approve", json={"proposal_id": p["id"]})
    assert r.status_code == 200, r.text
    assert client.get("/api/v1/control/status").json()["state"] == "ACTUATING"

    cmds = client.get(f"/api/v1/devices/{DEVICE}/commands").json()["commands"]
    assert len(cmds) == 1 and cmds[0]["value"] == 25.0 and cmds[0]["simulated"] is True
    ack = client.post(f"/api/v1/devices/{DEVICE}/commands/{cmds[0]['command_id']}/ack",
                      json={"status": "applied", "applied_value": 25.0})
    assert ack.status_code == 200, ack.text
    assert client.get("/api/v1/control/status").json()["state"] == "VERIFYING"

    later = datetime.now(timezone.utc) + timedelta(seconds=25)
    _feed(telemetry, 58.0, seconds=12, end=later)  # improved from -10 to -2: within tolerance
    container.control.tick(now=later)
    st = client.get("/api/v1/control/status").json()
    assert st["state"] == "SIMULATION", st
    cmd = client.get("/api/v1/control/commands").json()[0]
    assert cmd["result"] == "verified" and cmd["verification"]["passed"] is True
    assert st["actuators"][0]["current_value"] == 25.0


def test_unexpected_response_faults(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    client.post("/api/v1/control/approve", json={"proposal_id": p["id"]})
    cmd = client.get(f"/api/v1/devices/{DEVICE}/commands").json()["commands"][0]
    client.post(f"/api/v1/devices/{DEVICE}/commands/{cmd['command_id']}/ack", json={"status": "applied"})
    later = datetime.now(timezone.utc) + timedelta(seconds=25)
    _feed(telemetry, 49.0, seconds=12, end=later)   # got worse
    container.control.tick(now=later)
    st = client.get("/api/v1/control/status").json()
    assert st["state"] == "FAULT"
    # no new proposals while in FAULT
    container.control.tick(now=later + timedelta(seconds=120))
    assert client.get("/api/v1/control/status").json()["active_proposal"] is None
    codes = {a["code"] for a in client.get("/api/v1/alerts", params={"status": "active"}).json()}
    assert {"CONTROL_FAULT", "UNEXPECTED_RESPONSE"} <= codes
    assert client.post("/api/v1/control/fault/reset", json={"reason": "checked"}).status_code == 200


def test_actuator_timeout_faults(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    client.post("/api/v1/control/approve", json={"proposal_id": p["id"]})
    container.control.tick(now=datetime.now(timezone.utc) + timedelta(seconds=30))   # timeout_s = 8
    st = client.get("/api/v1/control/status").json()
    assert st["state"] == "FAULT" and "timeout" in st["fault"]["reason"]
    assert client.get("/api/v1/control/commands").json()[0]["result"] == "timeout"


def test_stale_data_blocks_control(client, container, telemetry):
    _feed(telemetry, 50.0, end=datetime.now(timezone.utc) - timedelta(seconds=30))  # stale after 10 s
    st, p = _proposal(client, container)
    assert p is None and st["state"] == "SIMULATION"
    assert "stale" in st["last_decisions"]["do-via-perfusion"]["reason"]


def test_within_tolerance_no_action(client, container, telemetry):
    _feed(telemetry, 61.0)
    _, p = _proposal(client, container)
    assert p is None


def test_rate_limit_after_rejection(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    assert client.post("/api/v1/control/reject", json={"proposal_id": p["id"]}).status_code == 200
    _, p2 = _proposal(client, container)
    assert p2 is None   # min_interval_s = 45


def test_emergency_stop_cancels_and_blocks(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    r = client.post("/api/v1/control/emergency-stop", json={"reason": "test"})
    assert r.status_code == 200 and len(r.json()["safe_state_commands"]) == 1
    st = client.get("/api/v1/control/status").json()
    assert st["state"] == "EMERGENCY_STOP"
    proposals = client.get("/api/v1/control/proposals").json()
    assert proposals[0]["status"] == "cancelled"
    blocked = client.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": 21})
    assert blocked.status_code == 409
    safe = client.get(f"/api/v1/devices/{DEVICE}/commands").json()["commands"]
    assert safe[0]["command_type"] == "safe_state" and safe[0]["value"] == 0
    assert client.post("/api/v1/control/emergency-stop/reset", json={"reason": "ok"}).status_code == 200
    assert client.get("/api/v1/control/status").json()["state"] == "SIMULATION"


def test_manual_command_cannot_bypass_limits(client):
    too_big = client.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": 40})
    assert too_big.status_code == 409
    assert any("exceeds max" in v for v in too_big.json()["detail"]["violations"])
    out_of_range = client.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": -1})
    assert out_of_range.status_code == 409
    ok = client.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": 22})
    assert ok.status_code == 200, ok.text


def test_monitoring_mode_never_actuates(client, container, telemetry):
    assert client.post("/api/v1/control/mode", json={"mode": "monitoring"}).status_code == 200
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    assert p is None
    r = client.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": 22})
    assert r.status_code == 409


def test_audit_trail_records_operator_actions(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    client.post("/api/v1/control/approve", json={"proposal_id": p["id"], "note": "demo"})
    events = client.get("/api/v1/events", params={"kind": "audit"}).json()
    assert any(e["event_type"] == "proposal_approve" and e["actor"] == "local-dev" for e in events)


def test_unconfirmed_safe_state_raises_critical_alert(client, container):
    client.post("/api/v1/control/emergency-stop", json={"reason": "test"})
    container.control.tick(now=datetime.now(timezone.utc) + timedelta(seconds=60))   # command_expiry_s = 30
    alerts = {a["code"]: a for a in client.get("/api/v1/alerts", params={"status": "active"}).json()}
    assert alerts["SAFE_STATE_NOT_CONFIRMED"]["severity"] == "critical"
    client.post("/api/v1/control/emergency-stop/reset", json={"reason": "checked hardware"})
    codes = {a["code"] for a in client.get("/api/v1/alerts", params={"status": "active"}).json()}
    assert "SAFE_STATE_NOT_CONFIRMED" not in codes


def test_feedback_trace_records_inputs_decision_and_changes(client, container, telemetry):
    _feed(telemetry, 50.0)
    _, p = _proposal(client, container)
    client.post("/api/v1/control/approve", json={"proposal_id": p["id"], "note": "trace test"})
    cmd = client.get(f"/api/v1/devices/{DEVICE}/commands").json()["commands"][0]
    client.post(f"/api/v1/devices/{DEVICE}/commands/{cmd['command_id']}/ack", json={"status": "applied", "applied_value": 25})
    later = datetime.now(timezone.utc) + timedelta(seconds=25)
    _feed(telemetry, 58.0, seconds=12, end=later)
    container.control.tick(now=later)

    entries = client.get("/api/v1/control/trace").json()["entries"]
    kinds = [e["kind"] for e in reversed(entries)]           # oldest first
    i = kinds.index("feedback")
    assert kinds[i:i + 6] == ["feedback", "awaiting_approval", "approval", "command", "ack", "verification"]
    fb = entries[len(entries) - 1 - i]
    assert fb["inputs"]["measurement_key"] == "dissolved_oxygen"
    assert fb["inputs"]["mean"] == 50.0 and fb["inputs"]["target"] == 60 and fb["inputs"]["error"] == -10.0
    assert fb["inputs"]["actuator_value"] == 20 and fb["inputs"]["points"] >= 5
    assert fb["output"]["code"] == "PROPOSE" and fb["output"]["proposed_value"] == 25.0 and fb["output"]["step"] == 5.0
    assert fb["proposal_id"] == p["id"]
    command = next(e for e in entries if e["kind"] == "command")
    assert command["previous_value"] == 20 and command["value"] == 25 and command["approved_by"] == "local-dev"
    verification = entries[0]
    assert verification["kind"] == "verification" and verification["passed"] is True
    assert verification["error_before"] == -10.0 and abs(verification["error_after"] + 2.0) < 1e-6


def test_trace_collapses_repeated_no_action_cycles(client, container, telemetry):
    _feed(telemetry, 61.0)
    for _ in range(5):
        container.control.tick()
    entries = client.get("/api/v1/control/trace").json()["entries"]
    feedback = [e for e in entries if e["kind"] == "feedback"]
    assert len(feedback) == 1 and feedback[0]["count"] == 5
    assert feedback[0]["output"]["code"] == "WITHIN_TOLERANCE"


def test_auto_approval_closes_the_loop_in_simulation(client, container, telemetry):
    r = client.post("/api/v1/control/approval-mode", json={"require_operator_approval": False})
    assert r.status_code == 200, r.text
    assert r.json()["status"]["require_operator_approval"] is False
    _feed(telemetry, 50.0)
    container.control.tick()
    st = client.get("/api/v1/control/status").json()
    assert st["state"] == "ACTUATING"                        # no human step
    kinds = [e["kind"] for e in client.get("/api/v1/control/trace").json()["entries"][:3]]
    assert kinds == ["command", "approval", "feedback"]
    audit = {e["event_type"] for e in client.get("/api/v1/events", params={"kind": "audit"}).json()}
    assert "approval_mode" in audit
    assert client.post("/api/v1/control/approval-mode", json={"require_operator_approval": True}).status_code == 409


def test_auto_approval_refused_for_physical_actuators(tmp_path):
    import yaml
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import DEMO, make_settings, sign_in

    data = yaml.safe_load(DEMO.read_text(encoding="utf-8"))
    data["devices"][0]["simulated"] = False
    data.pop("simulation")
    for sensor in data["sensors"]:
        sensor["source"] = "live"
    cfg = tmp_path / "physical.yaml"
    cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
    with TestClient(create_app(make_settings(tmp_path, config_path=str(cfg)))) as c:
        sign_in(c)
        r = c.post("/api/v1/control/approval-mode", json={"require_operator_approval": False})
        assert r.status_code == 422 and "simulated" in r.json()["errors"][0]["msg"]
