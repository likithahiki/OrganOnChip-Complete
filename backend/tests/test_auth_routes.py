"""Example tests for the auth API (/api/v1/auth/*, /api/v1/public/info)."""

from __future__ import annotations

from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import TEST_ADMIN, TEST_ADMIN_PASSWORD, make_settings, sign_in

MEMBER_PW = "member-password-1"


@contextmanager
def started(tmp_path, **overrides):
    """Started app with a cheap-hash AuthService and a bearer-signed-in admin."""
    with TestClient(create_app(make_settings(tmp_path, **overrides))) as c:
        yield sign_in(c)


def anon(c: TestClient) -> TestClient:
    c.headers.pop("Authorization", None)
    c.cookies.clear()
    return c


def add_member(c: TestClient, username="member1", must_change=False) -> dict:
    r = c.post("/api/v1/auth/users", json={"username": username, "email": f"{username}@lab.test",
                                           "role": "member", "password": MEMBER_PW,
                                           "must_change_password": must_change})
    assert r.status_code == 201, r.text
    return r.json()


def test_public_info_without_session_reports_bootstrap_and_notice(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        info = c.get("/api/v1/public/info").json()
        assert info["bootstrap_required"] is True
        assert info["languages"] == ["en", "te", "hi"]
        assert "not a medical device" in info["notice"].lower()
        sign_in(c)
        assert anon(c).get("/api/v1/public/info").json()["bootstrap_required"] is False


def test_login_sets_cookie_and_returns_tokens_then_logout_revokes(tmp_path):
    with started(tmp_path) as c:
        anon(c)
        r = c.post("/api/v1/auth/login", json={"identifier": TEST_ADMIN, "password": TEST_ADMIN_PASSWORD})
        assert r.status_code == 200
        body = r.json()
        assert body["token_type"] == "bearer" and body["token"] and body["csrf_token"]
        assert body["user"]["username"] == TEST_ADMIN and body["must_change_password"] is False
        assert "password_hash" not in body["user"] and TEST_ADMIN_PASSWORD not in r.text
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        # Cookie session works for reads; logout (a write) needs the CSRF header.
        assert c.get("/api/v1/auth/me").json()["username"] == TEST_ADMIN
        assert c.post("/api/v1/auth/logout").status_code == 403
        r = c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": body["csrf_token"]})
        assert r.status_code == 200
        assert c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {body['token']}"}).status_code == 401


def test_bad_login_message_is_identical_for_unknown_user_and_wrong_password(tmp_path):
    with started(tmp_path) as c:
        anon(c)
        unknown = c.post("/api/v1/auth/login", json={"identifier": "nobody", "password": "whatever-123"})
        wrong = c.post("/api/v1/auth/login", json={"identifier": TEST_ADMIN, "password": "wrong-password"})
        assert unknown.status_code == wrong.status_code == 401
        assert unknown.json() == wrong.json()


def test_lockout_returns_423_with_retry_time_even_for_correct_password(tmp_path):
    with started(tmp_path, login_lockout_threshold=3) as c:
        anon(c)
        for _ in range(2):
            assert c.post("/api/v1/auth/login", json={"identifier": TEST_ADMIN, "password": "nope-nope-1"}
                          ).status_code == 401
        r = c.post("/api/v1/auth/login", json={"identifier": TEST_ADMIN, "password": "nope-nope-1"})
        assert r.status_code == 423 and r.json()["code"] == "account_locked"
        assert r.json()["retry_after_s"] > 0 and r.json()["retry_after_minutes"] >= 1
        r = c.post("/api/v1/auth/login", json={"identifier": TEST_ADMIN, "password": TEST_ADMIN_PASSWORD})
        assert r.status_code == 423


def test_rate_limit_returns_429_with_retry_after(tmp_path):
    with started(tmp_path, login_rate_limit_per_minute=2) as c:
        anon(c)
        for _ in range(2):
            c.post("/api/v1/auth/login", json={"identifier": "x-user", "password": "abcdefghijk"})
        r = c.post("/api/v1/auth/login", json={"identifier": "x-user", "password": "abcdefghijk"})
        assert r.status_code == 429
        assert r.json()["retry_after_s"] >= 1 and int(r.headers["Retry-After"]) >= 1


def test_admin_user_management_and_errors(tmp_path):
    with started(tmp_path) as c:
        member = add_member(c, must_change=True)
        assert member["must_change_password"] is True and member["role"] == "member"
        assert any(u["username"] == "member1" for u in c.get("/api/v1/auth/users").json())
        dup = c.post("/api/v1/auth/users", json={"username": "MEMBER1", "email": "other@lab.test",
                                                 "role": "member", "password": MEMBER_PW})
        assert dup.status_code == 409
        short = c.post("/api/v1/auth/users", json={"username": "m2", "email": "m2@lab.test",
                                                   "role": "member", "password": "short"})
        assert short.status_code == 422
        uid = member["user_id"]
        assert c.post(f"/api/v1/auth/users/{uid}/role", json={"active": False}).json()["active"] is False
        assert c.post(f"/api/v1/auth/users/{uid}/role", json={"active": True, "role": "admin"}
                      ).json()["role"] == "admin"
        assert c.post(f"/api/v1/auth/users/{uid}/reset-password", json={"new_password": "brand-new-pass"}
                      ).json()["user"]["must_change_password"] is True
        assert c.get("/api/v1/auth/events").status_code == 200


def test_last_admin_cannot_be_demoted(tmp_path):
    with started(tmp_path) as c:
        me = c.get("/api/v1/auth/me").json()
        r = c.post(f"/api/v1/auth/users/{me['user_id']}/role", json={"role": "member"})
        assert r.status_code == 409 and r.json()["code"] == "last_admin"


def test_member_gets_403_on_admin_routes(tmp_path):
    with started(tmp_path) as c:
        admin_id = c.get("/api/v1/auth/me").json()["user_id"]
        sign_in(c, "member1", role="member")
        assert c.get("/api/v1/auth/users").status_code == 403
        assert c.get("/api/v1/auth/events").status_code == 403
        assert c.post("/api/v1/auth/users", json={"username": "m3", "email": "m3@lab.test",
                                                  "role": "member", "password": MEMBER_PW}).status_code == 403
        assert c.post(f"/api/v1/auth/users/{admin_id}/role", json={"active": False}).status_code == 403
        assert c.post(f"/api/v1/auth/users/{admin_id}/reset-password",
                      json={"new_password": "brand-new-pass"}).status_code == 403


def test_preferences_default_null_then_put_and_get(tmp_path):
    with started(tmp_path) as c:
        assert c.get("/api/v1/auth/preferences").json() == {"language": None}
        r = c.put("/api/v1/auth/preferences", json={"language": "te"})
        assert r.status_code == 200 and r.json() == {"language": "te"}
        assert c.get("/api/v1/auth/preferences").json() == {"language": "te"}
        assert c.put("/api/v1/auth/preferences", json={"language": "hi"}).json() == {"language": "hi"}
        assert c.get("/api/v1/auth/preferences").json() == {"language": "hi"}
        # Preferences are per user.
        sign_in(c, "member1", role="member")
        assert c.get("/api/v1/auth/preferences").json() == {"language": None}


def test_preferences_reject_unsupported_language_and_need_session(tmp_path):
    with started(tmp_path) as c:
        for bad in ("fr", "EN", "", "x" * 40):
            r = c.put("/api/v1/auth/preferences", json={"language": bad})
            assert r.status_code == 422, bad
        assert c.get("/api/v1/auth/preferences").json() == {"language": None}
        anon(c)
        assert c.get("/api/v1/auth/preferences").status_code == 401
        assert c.put("/api/v1/auth/preferences", json={"language": "en"}).status_code == 401


def test_me_returns_csrf_token_for_cookie_session_only(tmp_path):
    with started(tmp_path) as c:
        assert "csrf_token" not in c.get("/api/v1/auth/me").json()  # bearer
        anon(c)
        login = c.post("/api/v1/auth/login", json={"identifier": TEST_ADMIN, "password": TEST_ADMIN_PASSWORD})
        me = c.get("/api/v1/auth/me")
        assert me.json()["csrf_token"] == login.json()["csrf_token"]
        assert me.headers["cache-control"] == "no-store"
        # A "new tab" that only has the cookie can write using the token from /me.
        assert c.put("/api/v1/auth/preferences", json={"language": "hi"}).status_code == 403
        r = c.put("/api/v1/auth/preferences", json={"language": "hi"},
                  headers={"X-CSRF-Token": me.json()["csrf_token"]})
        assert r.status_code == 200


def test_change_password_clears_flag_and_needs_current_password(tmp_path):
    with started(tmp_path) as c:
        add_member(c, must_change=True)
        anon(c)
        login = c.post("/api/v1/auth/login", json={"identifier": "member1@lab.test", "password": MEMBER_PW})
        assert login.status_code == 200 and login.json()["must_change_password"] is True
        c.cookies.clear()
        c.headers["Authorization"] = f"Bearer {login.json()['token']}"
        bad = c.post("/api/v1/auth/change-password",
                     json={"current_password": "wrong-current", "new_password": "new-member-pass"})
        assert bad.status_code == 403
        ok = c.post("/api/v1/auth/change-password",
                    json={"current_password": MEMBER_PW, "new_password": "new-member-pass"})
        assert ok.status_code == 200 and ok.json()["user"]["must_change_password"] is False
        assert c.get("/api/v1/auth/me").json()["must_change_password"] is False
