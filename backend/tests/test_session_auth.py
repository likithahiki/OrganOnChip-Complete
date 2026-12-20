"""Session gate examples: bearer vs cookie+CSRF, public endpoints, roles, operator-token warning."""

from fastapi import Depends
from fastapi.testclient import TestClient

from app.api.deps import require_admin, set_session_cookie
from app.main import create_app
from tests.conftest import DEVICE, make_settings, sign_in


def _open(c: TestClient, username: str = "local-dev"):
    sign_in(c, username)
    auth = c.app.state.container.auth
    user = next(u for u in auth.list_users() if u["username"] == username)
    return auth.open_session(user["user_id"])


def test_unauthenticated_api_gets_401_but_public_endpoints_work(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        assert c.get("/api/v1/system/status").status_code == 401
        assert c.post("/api/v1/control/emergency-stop", json={}).status_code == 401
        assert c.get("/api/v1/system/status", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert c.get("/health").status_code == 200
        assert c.get("/api/v1/simulation/scenario").status_code == 200
        assert c.get(f"/api/v1/devices/{DEVICE}/commands").status_code == 200


def test_cookie_session_needs_csrf_for_writes_and_bearer_does_not(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        tok = _open(c)
        del c.headers["Authorization"]
        c.cookies.set("ooc_session", tok.token)
        assert c.get("/api/v1/system/status").status_code == 200
        body = {"note": "x", "targets": {"dissolved_oxygen": {"target": 61}}}
        assert c.post("/api/v1/config/targets", json=body).status_code == 403
        assert c.post("/api/v1/config/targets", json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        assert c.post("/api/v1/config/targets", json=body,
                      headers={"X-CSRF-Token": tok.csrf_token}).status_code == 200
        c.cookies.clear()
        r = c.post("/api/v1/config/targets", json=body, headers={"Authorization": f"Bearer {tok.token}"})
        assert r.status_code == 200


def test_revoked_session_is_refused(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        tok = _open(c)
        c.app.state.container.auth.revoke_user_sessions(
            next(u["user_id"] for u in c.app.state.container.auth.list_users()))
        r = c.get("/api/v1/system/status", headers={"Authorization": f"Bearer {tok.token}"})
        assert r.status_code == 401


def test_require_admin_rejects_members(tmp_path):
    app = create_app(make_settings(tmp_path))

    @app.get("/api/v1/_admin_probe")
    def probe(p=Depends(require_admin)):
        return {"user": p.username}

    app.router.routes.insert(0, app.router.routes.pop())  # ahead of the SPA catch-all
    with TestClient(app) as c:
        sign_in(c, "member1", role="member")
        assert c.get("/api/v1/_admin_probe").status_code == 403
        sign_in(c)
        assert c.get("/api/v1/_admin_probe").json() == {"user": "local-dev"}


def test_session_cookie_flags(tmp_path):
    from fastapi import Response

    settings = make_settings(tmp_path)
    r = Response()
    set_session_cookie(r, "abc", settings)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "ooc_session=abc" in cookie


def test_operator_tokens_ignored_with_warning(tmp_path):
    with TestClient(create_app(make_settings(tmp_path, operator_tokens="op:operator-secret-1"))) as c:
        r = c.get("/api/v1/system/status", headers={"Authorization": "Bearer operator-secret-1"})
        assert r.status_code == 401
        sign_in(c)
        events = c.get("/api/v1/events", params={"kind": "system"}).json()
        assert sum(e["event_type"] == "operator_tokens_ignored" and e["severity"] == "warning"
                   for e in events) == 1


def test_container_registers_auth_from_settings(tmp_path):
    from app.api.deps import get_auth_service
    from app.container import Container

    settings = make_settings(tmp_path, session_idle_timeout_s=123, session_absolute_lifetime_s=4567,
                             login_lockout_threshold=7, login_rate_limit_per_minute=9)
    container = Container(settings)
    try:
        auth = container.auth
        assert get_auth_service(container) is auth
        assert (auth.idle_timeout_s, auth.absolute_lifetime_s) == (123, 4567)
        assert auth.lockout.threshold == 7 and auth.rate_limiter.per_minute == 9
    finally:
        container.db.dispose()


def test_env_admin_bootstrap_uses_container_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("OOC_INITIAL_ADMIN_USERNAME", "boot-admin")
    monkeypatch.setenv("OOC_INITIAL_ADMIN_EMAIL", "boot@test.local")
    monkeypatch.setenv("OOC_INITIAL_ADMIN_PASSWORD", "boot-admin-password")
    with TestClient(create_app(make_settings(tmp_path))) as c:
        users = c.app.state.container.auth.list_users()
        assert [u["username"] for u in users] == ["boot-admin"]
