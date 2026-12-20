"""Unit tests for AuthService (accounts, Argon2id, sessions, lockout, login history)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from argon2 import PasswordHasher
from sqlalchemy import text

from app.database.base import Database
from app.services.auth_service import AuthService, AuthServiceError, token_digest

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
PW = "correct-horse-1"
FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{(tmp_path / 'auth.db').as_posix()}")
    d.upgrade()
    yield d
    d.dispose()


@pytest.fixture
def svc(db):
    return AuthService(db, hasher=FAST, idle_timeout_s=600, absolute_lifetime_s=3600)


def make(svc, username="alice", email="alice@example.org", role="admin", password=PW):
    return svc.create_user(username=username, email=email, role=role, password=password, actor="test", now=T0)


def test_create_user_sets_must_change_and_hides_hash(svc):
    u = make(svc)
    assert u["username"] == "alice" and u["role"] == "admin" and u["active"]
    assert u["must_change_password"] is True
    assert "password_hash" not in u and PW not in str(u)


@pytest.mark.parametrize("username,email", [("ALICE", "other@example.org"), ("bob", "Alice@Example.ORG")])
def test_duplicate_username_or_email_case_insensitive(svc, username, email):
    make(svc)
    with pytest.raises(AuthServiceError) as e:
        make(svc, username=username, email=email)
    assert e.value.status == 409


def test_password_length_rejected(svc):
    with pytest.raises(AuthServiceError) as e:
        make(svc, password="short")
    assert e.value.status == 422 and e.value.code == "password_length"


def test_authenticate_success_updates_last_login(svc):
    make(svc)
    r = svc.authenticate("Alice@example.org", PW, "10.0.0.1", now=T0 + timedelta(minutes=1))
    assert r.ok and r.user["last_login_at"].startswith("2026-01-01T12:01")
    events = svc.list_auth_events()
    assert events[0]["result"] == "success" and events[0]["client_ip"] == "10.0.0.1"


def test_authenticate_failures_are_generic(svc):
    make(svc)
    bad_pw = svc.authenticate("alice", "wrong-password-x", "ip", now=T0)
    unknown = svc.authenticate("nobody", "wrong-password-x", "ip", now=T0)
    assert not bad_pw.ok and not unknown.ok
    assert bad_pw.reason == unknown.reason == "invalid_credentials"
    reasons = {e["reason"] for e in svc.list_auth_events()}
    assert {"bad_password", "unknown_user"} <= reasons


def test_identifier_truncated_to_120(svc):
    svc.authenticate("x" * 300, "whatever-pass", "ip", now=T0)
    assert len(svc.list_auth_events()[0]["identifier"]) == 120


def test_lockout_after_threshold_blocks_correct_password(svc):
    make(svc)
    for i in range(4):
        assert svc.authenticate("alice", "wrong-password", "ip", now=T0 + timedelta(seconds=i)).reason == \
            "invalid_credentials"
    fifth = svc.authenticate("alice", "wrong-password", "ip", now=T0 + timedelta(seconds=4))
    assert fifth.reason == "locked" and fifth.retry_after_minutes == 15
    blocked = svc.authenticate("alice", PW, "ip", now=T0 + timedelta(minutes=5))
    assert not blocked.ok and blocked.reason == "locked" and blocked.retry_after_minutes == 11
    assert "lockout" in {e["result"] for e in svc.list_auth_events()}
    assert svc.authenticate("alice", PW, "ip", now=T0 + timedelta(minutes=16)).ok


def test_rate_limit_per_ip(db):
    svc = AuthService(db, hasher=FAST, rate_limit_per_minute=3)
    results = [svc.authenticate("nobody", "x" * 10, "1.2.3.4", now=T0 + timedelta(seconds=i)) for i in range(4)]
    assert [r.reason for r in results] == ["invalid_credentials"] * 3 + ["rate_limited"]
    assert results[3].retry_after_s > 0
    assert svc.authenticate("nobody", "x" * 10, "5.6.7.8", now=T0 + timedelta(seconds=4)).reason != "rate_limited"
    assert svc.authenticate("nobody", "x" * 10, "1.2.3.4", now=T0 + timedelta(seconds=61)).reason != "rate_limited"


def test_session_open_resolve_and_digest_only(svc, db):
    u = make(svc)
    tok = svc.open_session(u["user_id"], now=T0)
    assert len(tok.token) >= 43  # 32 random bytes, base64url
    p = svc.resolve_session(tok.token, now=T0 + timedelta(minutes=1))
    assert p is not None and p.user_id == u["user_id"] and p.csrf_token == tok.csrf_token
    with db.engine.connect() as c:
        stored = c.execute(text("SELECT token_sha256 FROM sessions")).scalar_one()
    assert stored == token_digest(tok.token) and stored != tok.token
    assert svc.resolve_session("not-a-token", now=T0) is None


def test_session_idle_and_absolute_expiry(svc):
    u = make(svc)
    idle = svc.open_session(u["user_id"], now=T0)
    assert svc.resolve_session(idle.token, now=T0 + timedelta(seconds=601)) is None
    assert svc.resolve_session(idle.token, now=T0 + timedelta(seconds=1)) is None  # stays revoked
    old = svc.open_session(u["user_id"], now=T0)
    for m in range(5, 60, 5):  # keep it active so only the absolute lifetime applies
        assert svc.resolve_session(old.token, now=T0 + timedelta(minutes=m)) is not None
    assert svc.resolve_session(old.token, now=T0 + timedelta(seconds=3601)) is None
    expired = [e for e in svc.list_auth_events() if e["result"] == "session_expired"]
    assert {e["reason"] for e in expired} == {"idle", "absolute"}


def test_revoke_session_logout(svc):
    u = make(svc)
    tok = svc.open_session(u["user_id"], now=T0)
    assert svc.revoke_session(token_digest(tok.token), now=T0)
    assert svc.resolve_session(tok.token, now=T0) is None
    assert svc.list_auth_events()[0]["result"] == "logout"


def test_change_password_keeps_current_session_only(svc):
    u = make(svc)
    current = svc.open_session(u["user_id"], now=T0)
    other = svc.open_session(u["user_id"], now=T0)
    with pytest.raises(AuthServiceError) as e:
        svc.change_password(u["user_id"], "wrong-current", "brand-new-pass", now=T0)
    assert e.value.status == 403
    svc.change_password(u["user_id"], PW, "brand-new-pass", current_session_digest=token_digest(current.token),
                        now=T0)
    assert svc.resolve_session(current.token, now=T0) is not None
    assert svc.resolve_session(other.token, now=T0) is None
    assert svc.get_user(u["user_id"])["must_change_password"] is False
    assert svc.authenticate("alice", "brand-new-pass", "ip", now=T0 + timedelta(seconds=1)).ok


def test_reset_password_sets_must_change_and_revokes(svc):
    admin = make(svc)
    member = make(svc, username="bob", email="bob@example.org", role="member")
    svc.change_password(member["user_id"], PW, "member-own-pass", now=T0)
    tok = svc.open_session(member["user_id"], now=T0)
    svc.reset_password(admin["user_id"], member["user_id"], "reset-by-admin", now=T0)
    assert svc.get_user(member["user_id"])["must_change_password"] is True
    assert svc.resolve_session(tok.token, now=T0) is None
    assert svc.authenticate("bob", "reset-by-admin", "ip", now=T0 + timedelta(seconds=1)).ok


def test_last_admin_guard(svc):
    a = make(svc)
    for kwargs in ({"role": "member"}, {"active": False}):
        with pytest.raises(AuthServiceError) as e:
            svc.set_role_active(a["user_id"], a["user_id"], **kwargs)
        assert e.value.status == 409 and e.value.code == "last_admin"
    b = make(svc, username="carol", email="carol@example.org", role="admin")
    assert svc.set_role_active(a["user_id"], b["user_id"], role="member")["role"] == "member"
    with pytest.raises(AuthServiceError):
        svc.set_role_active(a["user_id"], a["user_id"], active=False)


def test_deactivated_user_cannot_sign_in_or_use_session(svc):
    a = make(svc)
    m = make(svc, username="dave", email="dave@example.org", role="member")
    tok = svc.open_session(m["user_id"], now=T0)
    svc.set_role_active(a["user_id"], m["user_id"], active=False)
    assert svc.resolve_session(tok.token, now=T0) is None
    assert svc.authenticate("dave", PW, "ip", now=T0).reason == "invalid_credentials"


def test_no_plaintext_password_or_token_in_database(svc, db):
    u = make(svc)
    svc.authenticate("alice", PW, "ip", now=T0)
    svc.authenticate("alice", "another-wrong-pw", "ip", now=T0)
    tok = svc.open_session(u["user_id"], now=T0)
    svc.revoke_session(token_digest(tok.token), now=T0)
    with db.engine.connect() as c:
        pw_hash = c.execute(text("SELECT password_hash FROM users")).scalar_one()
        dump = "\n".join(str(row) for t in ("users", "sessions", "auth_events", "audit_events", "system_events")
                         for row in c.execute(text(f"SELECT * FROM {t}")))
    assert pw_hash.startswith("$argon2id$")
    for secret in (PW, "another-wrong-pw", tok.token):
        assert secret not in dump
