"""Example tests for the Event_Log service and recorder mirroring (task 5.1, Requirements 23.1, 23.2, 23.5)."""

from __future__ import annotations

import json

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select

from app.database.base import Database
from app.database.models import EVENT_LOG_CATEGORIES, EventLog, SystemEvent, User
from app.services import event_log as event_log_module
from app.services.auth_service import AuthService
from app.services.event_log import REDACTED, scrub
from app.services.events import EventRecorder
from tests.test_simulation_lifecycle import start, user_id

FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
PW = "correct-horse-1"


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{(tmp_path / 'events.db').as_posix()}")
    d.upgrade()
    yield d
    d.dispose()


def rows(db, **where) -> list[EventLog]:
    with db.session() as s:
        stmt = select(EventLog).order_by(EventLog.id)
        for k, v in where.items():
            stmt = stmt.where(getattr(EventLog, k) == v)
        return list(s.execute(stmt).scalars())


def add_user(db, username="alice") -> str:
    with db.session() as s:
        u = User(username=username, email=f"{username}@example.org", role="admin", password_hash="x")
        s.add(u)
        s.flush()
        return u.id


def test_system_and_audit_events_are_mirrored_with_categories_and_keys(db):
    rec = EventRecorder(db)
    rec.system("control", "state_change", "MONITORING -> FAULT", severity="warning",
               details={"from": "MONITORING", "to": "FAULT"})
    rec.system("alerts", "alert_opened", "[warning] STALE_DATA", severity="warning",
               details={"code": "STALE_DATA", "source": "measurement:ph"})
    rec.system("alerts", "alert_resolved", "STALE_DATA resolved", details={"code": "STALE_DATA",
                                                                          "source": "measurement:ph"})
    rec.audit("system:auto", "emergency_stop", "control", {"reason": "test"})
    rec.audit("bob", "manual_command", "actuator:pump-1", {"value": 3.5})
    rec.audit("bob", "proposal_approve", "proposal:abcdef1234", {"note": None})
    rec.system("ml", "training_completed", "Trained regression model 'flow' v2 (ridge): r2=0.900")

    got = [(r.category, r.description_key) for r in rows(db)]
    assert got == [
        ("safety", "events.control_state_changed"),
        ("sensor", "events.sensor_stale"),
        ("sensor", "events.sensor_recovered"),
        ("safety", "events.emergency_stop"),
        ("parameter_adjustment", "events.manual_command"),
        ("feedback_control", "events.proposal_approved"),
        ("ai_training", "events.model_trained"),
    ]
    by_key = {r.description_key: r for r in rows(db)}
    state = by_key["events.control_state_changed"]
    assert (state.previous_value, state.new_value, state.severity) == ("MONITORING", "FAULT", "warning")
    assert by_key["events.sensor_stale"].params_json["parameter"] == "ph"
    assert by_key["events.emergency_stop"].severity == "critical"
    assert by_key["events.manual_command"].new_value == "3.5"
    assert by_key["events.model_trained"].params_json["model"] == "flow v2"
    # One Event_Log row per recorder call, and the original tables are still written.
    with db.session() as s:
        assert len(s.execute(select(SystemEvent)).all()) == 4


def test_unmapped_event_types_use_default_categories_and_are_kept(db):
    rec = EventRecorder(db)
    rec.system("ml", "something_new", "New ML thing")
    rec.system("mystery", "odd", "Unexpected failure", severity="error")
    rec.audit("bob", "brand_new_action", "thing:1")
    got = [(r.category, r.description_key, r.severity) for r in rows(db)]
    assert got == [
        ("ai_training", "events.system_event", "info"),
        ("system_error", "events.system_error", "error"),
        ("user_activity", "events.user_action", "info"),
    ]
    assert all(r.category in EVENT_LOG_CATEGORIES for r in rows(db))
    assert rows(db)[0].params_json["message"] == "New ML thing"


def test_actor_attribution_user_by_id_or_name_and_system(db):
    uid = add_user(db, "alice")
    rec = EventRecorder(db)
    rec.audit(uid, "mode_change", "control", {"from": "simulation", "to": "manual"})
    rec.audit("alice", "alert_acknowledge", "alert:1", {"code": "X"})
    rec.audit("system:auto", "proposal_approve", "proposal:1")
    rec.system("control", "control_started", "started", details={"mode": "simulation"})
    rec.audit("local-dev-no-account", "fault_reset", "control", {"reason": "r"})
    r = rows(db)
    assert [(x.actor_type, x.user_id) for x in r] == [("user", uid), ("user", uid), ("system", None),
                                                       ("system", None), ("user", None)]
    assert r[0].params_json["actor"] == "alice" and r[0].params_json["username"] == "alice"
    assert r[4].params_json["actor"] == "local-dev-no-account"


def test_sign_in_history_and_preferences_are_logged(db):
    svc = AuthService(db, EventRecorder(db), hasher=FAST)
    u = svc.create_user(username="carol", email="carol@example.org", role="member", password=PW, actor="test",
                        must_change=False)
    assert svc.authenticate("carol", "wrong-password-1", "10.0.0.1").ok is False
    assert svc.authenticate("nobody", PW, "10.0.0.1").ok is False
    assert svc.authenticate("carol", PW, "10.0.0.1").ok is True
    token = svc.open_session(u["user_id"])
    from app.services.auth_service import token_digest
    svc.revoke_session(token_digest(token.token))
    svc.set_language(u["user_id"], "te")
    auth_rows = rows(db, category="authentication")
    keys = [r.description_key for r in auth_rows]
    assert keys == ["events.user_created", "events.login_failed", "events.login_failed",
                    "events.login_success", "events.logout"]
    assert auth_rows[1].user_id == u["user_id"] and auth_rows[1].actor_type == "user"
    assert auth_rows[2].user_id is None and auth_rows[2].actor_type == "system"
    assert auth_rows[3].params_json["username"] == "carol"
    pref = rows(db, category="user_activity")
    assert [(p.description_key, p.previous_value, p.new_value, p.user_id) for p in pref] == [
        ("events.language_changed", None, "te", u["user_id"])]


def test_no_passwords_tokens_or_csrf_values_are_stored(db):
    svc = AuthService(db, EventRecorder(db), hasher=FAST)
    u = svc.create_user(username="dave", email="dave@example.org", role="admin", password=PW, actor="test",
                        must_change=False)
    svc.authenticate("dave", PW, "127.0.0.1")
    session = svc.open_session(u["user_id"])
    new_pw = "another-secret-99"
    svc.change_password(u["user_id"], PW, new_pw)
    svc.reset_password(u["user_id"], u["user_id"], "reset-secret-777")
    # A careless caller passing secrets in details is scrubbed defensively.
    EventRecorder(db).audit("dave", "custom_action", "x", {
        "password": PW, "csrf_token": session.csrf_token,
        "nested": {"session_token": session.token, "list": [{"api_key": "k-123"}]}, "ok": "visible"})
    dump = json.dumps([[r.params_json, r.previous_value, r.new_value, r.result] for r in rows(db)])
    for secret in (PW, new_pw, "reset-secret-777", session.token, session.csrf_token, "k-123"):
        assert secret not in dump
    custom = rows(db, description_key="events.user_action")[0].params_json
    assert custom["password"] == REDACTED and custom["csrf_token"] == REDACTED
    assert custom["nested"]["session_token"] == REDACTED
    assert custom["nested"]["list"][0]["api_key"] == REDACTED and custom["ok"] == "visible"
    keys = {r.description_key for r in rows(db, category="authentication")}
    assert {"events.password_changed", "events.password_reset"} <= keys


def test_scrub_makes_values_json_safe():
    out = scrub({"when": object(), "n": float("nan"), "t": ("a", 1), "token_type": "bearer"})
    json.dumps(out)
    assert out["token_type"] == REDACTED and out["t"] == ["a", 1] and out["n"] == "nan"


def test_mapping_failure_never_breaks_the_caller(db, monkeypatch):
    def broken(_event):
        raise RuntimeError("mapping bug")

    monkeypatch.setitem(event_log_module.SYSTEM_MAP, "state_change", broken)
    rec = EventRecorder(db)
    rec.system("control", "state_change", "A -> B", details={"from": "A", "to": "B"})
    # An unknown simulation id (foreign key) must not break the caller's transaction either.
    rec.system("simulation", "engine_attached", "Simulation engine attached to SIM-9999 (device d)",
               details={"simulation_id": "does-not-exist", "device_id": "d"})
    with db.session() as s:
        types = [e.event_type for e in s.execute(select(SystemEvent).order_by(SystemEvent.id)).scalars()]
    assert types == ["state_change", "engine_attached"]
    r = rows(db)
    assert [x.description_key for x in r] == ["events.engine_attached"]
    assert r[0].simulation_id is None


def test_simulation_events_link_to_the_simulation_and_user(client, container):
    sim = start(client)
    uid = user_id(container)
    assert client.post(f"/api/v1/simulation/{sim['id']}/pause").status_code == 200
    # Control/sensor events without an explicit id are linked to the active simulation.
    container.events.system("control", "state_change", "x", details={"from": "SIMULATION", "to": "SIMULATION"})
    container.events.system("backend", "startup", "Backend started")
    assert client.post(f"/api/v1/simulation/{sim['id']}/stop", json={"reason": "done"}).status_code == 200

    db = container.db
    sim_rows = rows(db, category="simulation")
    keys = [r.description_key for r in sim_rows if r.description_key.startswith("events.simulation_")]
    assert keys == ["events.simulation_started", "events.simulation_paused", "events.simulation_stopped"]
    for r in sim_rows:
        if r.description_key.startswith("events.simulation_"):
            assert r.simulation_id == sim["id"] and r.user_id == uid and r.actor_type == "user"
            assert r.params_json["simulation"] == sim["display_id"]
    # Exactly one Event_Log row per lifecycle action (the paired system event is not mirrored).
    assert len([r for r in sim_rows if r.description_key == "events.simulation_started"]) == 1
    control = [r for r in rows(db, description_key="events.control_state_changed")
               if r.previous_value == "SIMULATION"]
    assert control and control[-1].simulation_id == sim["id"]
    startup = rows(db, description_key="events.backend_started")
    assert startup and startup[-1].simulation_id is None
