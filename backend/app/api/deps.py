"""Request dependencies: container access, user-session authentication and device tokens.

People authenticate with server-side sessions (``AuthService``):

* Browsers send the session token in the HttpOnly, SameSite=Strict cookie
  (``Settings.session_cookie_name``). State-changing requests authenticated this way must
  also send the session's CSRF token in ``Settings.csrf_header_name``; otherwise 403.
* Tools and tests may send ``Authorization: Bearer <session token>`` instead. Bearer
  requests are checked against the same session records and need no CSRF header.

Every ``/api/v1`` endpoint outside ``PUBLIC_ENDPOINTS`` requires a session; this is
enforced once by the middleware in ``app.main`` and again by the route dependencies
below. Devices keep using ``X-Device-Token`` (``require_device``, unchanged).
``OOC_OPERATOR_TOKENS`` is no longer used for authentication.
"""

from __future__ import annotations

import re
import secrets
import threading

from fastapi import Depends, HTTPException, Request, Response

from app.config.settings import Settings, match_token
from app.container import Container
from app.container import build_auth_service as _build_auth_service
from app.services.auth_service import AuthService, Principal

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# (methods, path pattern) reachable without a session (Requirement 6.3). /health and /ready
# live outside /api/v1 and are never gated.
PUBLIC_ENDPOINTS: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = tuple(
    (frozenset(methods), re.compile(pattern))
    for methods, pattern in (
        ({"POST"}, r"^/api/v1/auth/login$"),
        ({"GET", "HEAD"}, r"^/api/v1/public/info$"),
        ({"GET", "HEAD"}, r"^/api/v1/simulation/scenario$"),
        # Device endpoints: authenticated with X-Device-Token by the route itself.
        ({"POST"}, r"^/api/v1/telemetry$"),
        ({"POST"}, r"^/api/v1/devices/[^/]+/heartbeat$"),
        ({"GET", "HEAD"}, r"^/api/v1/devices/[^/]+/commands$"),
        ({"POST"}, r"^/api/v1/devices/[^/]+/commands/[^/]+/ack$"),
    )
)

_auth_lock = threading.Lock()


class AuthFailure(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail

    def to_http(self) -> HTTPException:
        headers = {"WWW-Authenticate": "Bearer"} if self.status == 401 else None
        return HTTPException(self.status, self.detail, headers=headers)


def get_container(request: Request) -> Container:
    return request.app.state.container


def build_auth_service(c: Container, hasher=None) -> AuthService:
    """Build an AuthService for ``c`` via the container's builder (tests pass a cheap hasher)."""
    return _build_auth_service(c.settings, c.db, c.events, hasher=hasher)


def get_auth_service(c: Container) -> AuthService:
    """Return the container's AuthService (``container.auth``, registered in ``Container.__init__``).

    Fallback for container-like objects built without one: create it once with the same
    builder and store it as ``c.auth`` so every request shares it.
    """
    svc = getattr(c, "auth", None)
    if svc is None:
        with _auth_lock:
            svc = getattr(c, "auth", None)
            if svc is None:
                svc = build_auth_service(c)
                c.auth = svc
    return svc


def is_public(method: str, path: str) -> bool:
    method = method.upper()
    return any(method in methods and pattern.match(path) for methods, pattern in PUBLIC_ENDPOINTS)


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


def authenticate_request(request: Request, c: Container) -> Principal:
    """Resolve the request's session (bearer first, then cookie) or raise AuthFailure.

    Cookie-authenticated state-changing requests must carry the matching CSRF header.
    """
    auth = get_auth_service(c)
    header = request.headers.get("authorization")
    if header is not None:
        principal = auth.resolve_session(_bearer(header))
        if principal is None:
            raise AuthFailure(401, "authentication required")
        return principal
    cookie = request.cookies.get(c.settings.session_cookie_name)
    principal = auth.resolve_session(cookie) if cookie else None
    if principal is None:
        raise AuthFailure(401, "authentication required")
    if request.method.upper() not in SAFE_METHODS:
        sent = request.headers.get(c.settings.csrf_header_name) or ""
        if not secrets.compare_digest(sent.encode(), principal.csrf_token.encode()):
            raise AuthFailure(403, "CSRF token missing or invalid")
    return principal


def require_user(request: Request, c: Container = Depends(get_container)) -> Principal:
    """Any signed-in user. Reuses the principal resolved by the auth middleware."""
    principal = getattr(request.state, "principal", None)
    if principal is not None:
        return principal
    try:
        principal = authenticate_request(request, c)
    except AuthFailure as exc:
        raise exc.to_http() from None
    request.state.principal = principal
    return principal


# Any signed-in user, admin or member.
require_member = require_user


def require_admin(principal: Principal = Depends(require_user)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(403, "administrator role required")
    return principal


def require_operator(principal: Principal = Depends(require_user)) -> str:
    """Existing write routes: any signed-in user; returns the username recorded as actor."""
    return principal.username


def require_reader(principal: Principal = Depends(require_user)) -> str:
    """Existing read routes: any signed-in user; returns the username."""
    return principal.username


def auth_enabled(c: Container) -> bool:
    """Authentication is always on; kept for the system-status field."""
    return True


def set_session_cookie(response: Response, token: str, settings: Settings, max_age_s: float | None = None) -> None:
    """Deliver the session token as an HttpOnly, SameSite=Strict cookie (Requirement 3.4)."""
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=int(max_age_s if max_age_s is not None else settings.session_absolute_lifetime_s),
        httponly=True,
        samesite="strict",
        secure=settings.session_cookie_secure,
        path="/",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(settings.session_cookie_name, path="/", httponly=True, samesite="strict",
                           secure=settings.session_cookie_secure)


def require_device(device_id: str, x_device_token: str | None, c: Container) -> None:
    tokens = c.settings.device_token_map()
    if not tokens:
        return
    allowed = match_token(x_device_token, tokens)
    if allowed is None or (allowed != "*" and allowed != device_id):
        raise HTTPException(401, "valid X-Device-Token required for this device")
