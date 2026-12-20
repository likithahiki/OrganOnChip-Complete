"""Authentication and account-management API.

Public (no session): ``POST /api/v1/auth/login`` and ``GET /api/v1/public/info``.
Everything else needs a session; the admin routes also need the admin role (403 otherwise).

Error shapes:

* bad credentials -> 401 ``{"detail", "code": "invalid_credentials"}``; identical for an
  unknown user, a wrong password and an inactive account (Requirement 1.4)
* account locked -> 423 ``{"detail", "code": "account_locked", "retry_after_s", "retry_after_minutes"}``
* rate limited -> 429 ``{"detail", "code": "rate_limited", "retry_after_s", "retry_after_minutes"}``
  plus a ``Retry-After`` header (Requirements 1.5, 4.4)
* service errors (duplicates and last admin -> 409, validation -> 422, unknown user -> 404,
  wrong current password -> 403) -> ``{"detail", "code", "params"}``

Passwords and raw session tokens never appear in logs or stored events. The raw token is
returned once, in the login response, so tools can use ``Authorization: Bearer``.
``GET /auth/me`` returns the session's CSRF token to cookie-authenticated callers only, so
a new browser tab can make writes; it is never logged.

``GET/PUT /auth/preferences`` read and store the user's language (en/te/hi, 422 otherwise).
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import __version__
from app.api.deps import (
    clear_session_cookie,
    get_auth_service,
    get_container,
    require_admin,
    require_user,
    set_session_cookie,
)
from app.container import Container
from app.services.auth_service import AuthService, AuthServiceError, Principal

auth_api = APIRouter(prefix="/api/v1", tags=["auth"])

SYSTEM_TITLE = "Organ-on-Chip System: Growing Life in Fluid"
SUPPORTED_LANGUAGES = ("en", "te", "hi")
NOT_A_MEDICAL_DEVICE = ("Research prototype. Not a medical device and not clinically validated. "
                        "Simulated data are always labelled.")
INVALID_CREDENTIALS = "Invalid username/email or password."
SIGN_IN_BLOCKED = "Sign-in is temporarily blocked. Try again later."

# Request bodies are bounded well above the 128-character password limit so the service,
# not the request parser, reports length errors.
_TEXT_MAX = 1024


class LoginIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=_TEXT_MAX, description="Username or email")
    password: str = Field(max_length=_TEXT_MAX)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=_TEXT_MAX)
    new_password: str = Field(max_length=_TEXT_MAX)


class CreateUserIn(BaseModel):
    username: str = Field(max_length=_TEXT_MAX)
    email: str = Field(max_length=_TEXT_MAX)
    role: Literal["admin", "member"] = "member"
    password: str = Field(max_length=_TEXT_MAX)
    must_change_password: bool = True


class RoleActiveIn(BaseModel):
    role: Literal["admin", "member"] | None = None
    active: bool | None = None


class PreferencesIn(BaseModel):
    language: str = Field(max_length=16)


class ResetPasswordIn(BaseModel):
    new_password: str = Field(max_length=_TEXT_MAX)


def _auth(c: Container = Depends(get_container)) -> AuthService:
    return get_auth_service(c)


def _error(exc: AuthServiceError) -> JSONResponse:
    return JSONResponse({"detail": exc.message, "code": exc.code, "params": exc.params},
                        status_code=exc.status)


def _blocked(status: int, code: str, retry_after_s: float) -> JSONResponse:
    retry = max(float(retry_after_s), 0.0)
    return JSONResponse(
        {"detail": SIGN_IN_BLOCKED, "code": code, "retry_after_s": math.ceil(retry),
         "retry_after_minutes": max(math.ceil(retry / 60), 1)},
        status_code=status, headers={"Retry-After": str(max(math.ceil(retry), 1))})


def _me(p: Principal) -> dict:
    return {"user_id": p.user_id, "username": p.username, "email": p.email, "role": p.role,
            "must_change_password": p.must_change_password}


# ---------------------------------------------------------------- public
@auth_api.get("/public/info")
def public_info(auth: AuthService = Depends(_auth)):
    """Title, version, languages, bootstrap flag and the prototype notice (Req 6.5, 27.4)."""
    return {"system": SYSTEM_TITLE, "version": __version__, "languages": list(SUPPORTED_LANGUAGES),
            "default_language": SUPPORTED_LANGUAGES[0], "bootstrap_required": auth.user_count() == 0,
            "notice": NOT_A_MEDICAL_DEVICE}


@auth_api.post("/auth/login")
def login(request: Request, body: LoginIn, c: Container = Depends(get_container),
          auth: AuthService = Depends(_auth)):
    client_ip = request.client.host if request.client else None
    result = auth.authenticate(body.identifier, body.password, client_ip)
    if result.reason == "rate_limited":
        return _blocked(429, "rate_limited", result.retry_after_s)
    if result.reason == "locked":
        return _blocked(423, "account_locked", result.retry_after_s)
    if not result.ok or result.user is None:
        return JSONResponse({"detail": INVALID_CREDENTIALS, "code": "invalid_credentials"}, status_code=401)
    session = auth.open_session(result.user["user_id"])
    response = JSONResponse({
        "token": session.token,
        "token_type": "bearer",
        "csrf_token": session.csrf_token,
        "expires_at": session.expires_at.isoformat(),
        "user": result.user,
        "must_change_password": result.user["must_change_password"],
    })
    set_session_cookie(response, session.token, c.settings)
    response.headers["Cache-Control"] = "no-store"
    return response


# ---------------------------------------------------------------- signed-in user
@auth_api.post("/auth/logout")
def logout(c: Container = Depends(get_container), p: Principal = Depends(require_user),
           auth: AuthService = Depends(_auth)):
    auth.revoke_session(p.session_digest)
    response = JSONResponse({"logged_out": True})
    clear_session_cookie(response, c.settings)
    return response


@auth_api.get("/auth/me")
def me(request: Request, p: Principal = Depends(require_user)):
    body = _me(p)
    # Cookie sessions get their CSRF token back so a new tab can make writes (the cookie
    # holder already owns the session). Bearer clients need no CSRF token.
    if request.headers.get("authorization") is None:
        body["csrf_token"] = p.csrf_token
    response = JSONResponse(body)
    response.headers["Cache-Control"] = "no-store"
    return response


@auth_api.get("/auth/preferences")
def get_preferences(p: Principal = Depends(require_user), auth: AuthService = Depends(_auth)):
    """The signed-in user's preferences; ``language`` is null when none is stored (Req 7.3)."""
    return {"language": auth.get_language(p.user_id)}


@auth_api.put("/auth/preferences")
def put_preferences(body: PreferencesIn, p: Principal = Depends(require_user),
                    auth: AuthService = Depends(_auth)):
    if body.language not in SUPPORTED_LANGUAGES:
        return JSONResponse({"detail": "Unsupported language.", "code": "unsupported_language",
                             "params": {"language": body.language,
                                        "supported": list(SUPPORTED_LANGUAGES)}}, status_code=422)
    try:
        return {"language": auth.set_language(p.user_id, body.language)}
    except AuthServiceError as exc:
        return _error(exc)


@auth_api.post("/auth/change-password")
def change_password(body: ChangePasswordIn, p: Principal = Depends(require_user),
                    auth: AuthService = Depends(_auth)):
    try:
        auth.change_password(p.user_id, body.current_password, body.new_password,
                             current_session_digest=p.session_digest)
    except AuthServiceError as exc:
        return _error(exc)
    return {"changed": True, "user": auth.get_user(p.user_id)}


# ---------------------------------------------------------------- admin
@auth_api.get("/auth/users")
def list_users(_: Principal = Depends(require_admin), auth: AuthService = Depends(_auth)):
    return auth.list_users()


@auth_api.post("/auth/users", status_code=201)
def create_user(body: CreateUserIn, p: Principal = Depends(require_admin), auth: AuthService = Depends(_auth)):
    try:
        return auth.create_user(username=body.username, email=body.email, role=body.role,
                                password=body.password, actor=p.user_id, must_change=body.must_change_password)
    except AuthServiceError as exc:
        return _error(exc)


@auth_api.post("/auth/users/{user_id}/role")
def update_role_active(user_id: str, body: RoleActiveIn = Body(...), p: Principal = Depends(require_admin),
                       auth: AuthService = Depends(_auth)):
    if body.role is None and body.active is None:
        return JSONResponse({"detail": "Provide role and/or active.", "code": "nothing_to_change",
                             "params": {}}, status_code=422)
    try:
        return auth.set_role_active(p.user_id, user_id, role=body.role, active=body.active)
    except AuthServiceError as exc:
        return _error(exc)


@auth_api.post("/auth/users/{user_id}/reset-password")
def reset_password(user_id: str, body: ResetPasswordIn, p: Principal = Depends(require_admin),
                   auth: AuthService = Depends(_auth)):
    try:
        auth.reset_password(p.user_id, user_id, body.new_password)
    except AuthServiceError as exc:
        return _error(exc)
    return {"reset": True, "user": auth.get_user(user_id)}


@auth_api.get("/auth/events")
def auth_events(limit: int = Query(200, ge=1, le=1000), before: datetime | None = None,
                _: Principal = Depends(require_admin), auth: AuthService = Depends(_auth)):
    return auth.list_auth_events(limit, before)
