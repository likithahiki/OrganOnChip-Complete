"""Migration 0002 / new tables: append-only event log, case-insensitive users, repositories."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database.base import Database
from app.database.models import EventLog, Simulation, SimulationParameter, Telemetry, User, utcnow
from app.database.repositories import EventLogRepository, SimulationRepository, UserRepository


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    d.upgrade()
    yield d
    d.dispose()


def _user(name="alice", email="alice@example.org"):
    return User(username=name, email=email, role="admin", password_hash="x", active=True,
                must_change_password=False)


def test_head_is_0002_with_triggers(db):
    with db.engine.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0002"
        trig = {r[0] for r in c.execute(text("select name from sqlite_master where type='trigger'"))}
    assert {"event_logs_no_update", "event_logs_no_delete"} <= trig


def test_event_log_rejects_update_and_delete(db):
    with db.session() as s:
        EventLogRepository(s).add(EventLog(actor_type="system", category="system_error", severity="info",
                                           description_key="events.test"))
    for stmt in ("update event_logs set severity='critical'", "delete from event_logs"):
        with pytest.raises(Exception, match="append-only"):
            with db.engine.begin() as c:
                c.execute(text(stmt))
    with db.session() as s:
        assert EventLogRepository(s).count() == 1


def test_username_and_email_unique_case_insensitive(db):
    with db.session() as s:
        UserRepository(s).add(_user())
    for name, email in (("ALICE", "other@example.org"), ("bob", "Alice@Example.org")):
        with pytest.raises(IntegrityError):
            with db.session() as s:
                UserRepository(s).add(_user(name, email))
    with db.session() as s:
        repo = UserRepository(s)
        assert repo.by_identifier("ALICE@example.ORG").username == "alice"
        assert repo.count() == 1 and repo.active_admin_count() == 1


def test_simulation_links_and_active_lookup(db):
    with db.session() as s:
        u = _user()
        s.add(u)
        s.flush()
        repo = SimulationRepository(s)
        sim = Simulation(display_id="SIM-0001", owner_id=u.id, status="running", started_at=utcnow())
        repo.add(sim, [SimulationParameter(parameter="ph", unit="pH", initial=7.4, target=7.4, min=6.0, max=8.5,
                                           warn_low=7.0, warn_high=7.8, crit_low=6.5, crit_high=8.2)])
        s.add(Telemetry(device_id="d", sensor_id="s", measurement_key="ph", value=7.4, unit="pH", ts=utcnow(),
                        timestamp_status="synced", quality="ok", valid=True, source="simulated", boot_id="b",
                        sequence_number=1, simulation_id=sim.id))
    with db.session() as s:
        repo = SimulationRepository(s)
        active = repo.active()
        assert active.display_id == "SIM-0001"
        assert [p.parameter for p in repo.parameters(active.id)] == ["ph"]
        assert len(repo.telemetry(active.id)) == 1
        assert repo.max_display_number() == 1
        assert repo.mark_interrupted("backend restart") == 1
        assert repo.active() is None


def test_simulation_fk_enforced(db):
    with pytest.raises(IntegrityError):
        with db.session() as s:
            s.add(Simulation(display_id="SIM-0002", owner_id="missing-user", status="running"))
