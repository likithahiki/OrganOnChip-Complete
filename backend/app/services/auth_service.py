"""User accounts, password hashing (Argon2id), server-side sessions and login history.

Security rules followed throughout this module:

* Passwords are stored only as Argon2id hashes and are never logged or returned.
* Session tokens are random (``secrets.token_urlsafe(32)``, 32 bytes of entropy);
  only their SHA-256 hex digest is stored.
* ``auth_events`` rows hold the submitted identifier (truncated to 120 chars),
  the matched user id, the client address, a result and a reason code; never a
  password or token.
* Lockout and rate-limit decisions come from the pure helpers in
  ``app.auth.policy``; this service only supplies stored history and the clock.

Routes and request dependencies are wired elsewhere (``api/deps.py``,
``api/auth_routes.py``).
"""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.policy import (
    DEFAULT_LOCKOUT_DURATION_S,
    DEFAULT_LOCKOUT_THRESHOLD,
    DEFAULT_LOCKOUT_WINDOW_S,
    DEFAULT_RATE_LIMIT_PER_MINUTE,
    Attempt,
    LockoutPolicy,
    LockState,
    RateLimiter,
    password_ok,
    session_valid,
)
from app.database.base import Database
from app.database.models import AuthEvent, AuthSession, User, utcnow
from app.database.repositories import AuthEventRepository, SessionRepository, UserRepository
from app.services.event_log import EventLogService

ROLES = ("admin", "member")
IDENTIFIER_MAX = 120
USERNAME_MAX = 64
EMAIL_MAX = 254
DEFAULT_IDLE_TIMEOUT_S = 30 * 60
DEFAULT_ABSOLUTE_LIFETIME_S = 12 * 60 * 60
# last_seen_at is written at most this often per session to avoid a DB write per request.
LAST_SEEN_RESOLUTION_S = 15.0

# Auth_Event result values.
R_SUCCESS = "success"
R_FAILURE = "failure"
R_LOCKED = "locked"  # attempt refused because the account is locked
R_LOCKOUT = "lockout"  # the account became locked
R_RATE_LIMITED = "rate_limited"
R_LOGOUT = "logout"
R_SESSION_EXPIRED = "session_expired"
R_SESSION_REVOKED = "session_revoked"
R_PASSWORD_CHANGE = "password_change"
R_PASSWORD_RESET = "password_reset"

# Auth_Event result -> (Event_Log description key, severity).
_AUTH_EVENT_LOG: dict[str, tuple[str, str]] = {
    R_SUCCESS: ("events.login_success", "info"),
    R_FAILURE: ("events.login_failed", "warning"),
    R_LOCKED: ("events.login_refused_locked", "warning"),
    R_LOCKOUT: ("events.account_locked", "warning"),
    R_RATE_LIMITED: ("events.login_rate_limited", "warning"),
    R_LOGOUT: ("events.logout", "info"),
    R_SESSION_EXPIRED: ("events.session_expired", "info"),
    R_SESSION_REVOKED: ("events.session_revoked", "info"),
}

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthServiceError(Exception):
    """Domain error carrying the HTTP status the API layer should use."""

    def __init__(self, status: int, code: str, message: str, params: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.params = params or {}


@dataclass(frozen=True)
class LoginResult:
    ok: bool
    reason: str  # "ok" | "invalid_credentials" | "locked" | "rate_limited"
    user: dict | None = None
    retry_after_s: float = 0.0

    @property
    def retry_after_minutes(self) -> int:
        return math.ceil(self.retry_after_s / 60) if self.retry_after_s > 0 else 0


@dataclass(frozen=True)
class SessionToken:
    """Returned once at sign-in. ``token`` is the raw value and is never stored."""

    token: str
    csrf_token: str
    session_id: str
    expires_at: datetime


@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str
    email: str
    role: str
    must_change_password: bool
    session_id: str
    session_digest: str
    csrf_token: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def token_digest(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def user_dict(u: User) -> dict:
    """Public representation of a user (no password hash)."""
    return {
        "user_id": u.id,
        "username": u.username,
        "email": u.email,
        "role": u.role,
        "active": bool(u.active),
        "must_change_password": bool(u.must_change_password),
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
    }


class AuthService:
    def __init__(
        self,
        db: Database,
        events=None,
        *,
        idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
        absolute_lifetime_s: float = DEFAULT_ABSOLUTE_LIFETIME_S,
        lockout_threshold: int = DEFAULT_LOCKOUT_THRESHOLD,
        lockout_window_s: float = DEFAULT_LOCKOUT_WINDOW_S,
        lockout_duration_s: float = DEFAULT_LOCKOUT_DURATION_S,
        rate_limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE,
        hasher: PasswordHasher | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.db = db
        self.events = events  # EventRecorder (optional) for audit of account changes
        self.event_log = getattr(events, "event_log", None) or EventLogService(db)
        self.idle_timeout_s = float(idle_timeout_s)
        self.absolute_lifetime_s = float(absolute_lifetime_s)
        self.lockout = LockoutPolicy(lockout_threshold, lockout_window_s, lockout_duration_s)
        self.rate_limiter = RateLimiter(rate_limit_per_minute)
        self.hasher = hasher or PasswordHasher()  # argon2id by default
        self.clock = clock
        self._dummy_hash = self.hasher.hash(secrets.token_urlsafe(16))
        # Accepted (processed) sign-in attempts per client address; 429s are not added.
        self._ip_hits: dict[str, list[datetime]] = {}
        self._ip_lock = threading.Lock()
        # Lockout history lookback: long enough to replay any lock that can still be in force.
        self._lock_lookback = timedelta(
            seconds=4 * (lockout_window_s + lockout_duration_s)
        )

    # ------------------------------------------------------------------ helpers
    def _now(self, now: datetime | None) -> datetime:
        return _aware(now) if now is not None else _aware(self.clock())

    def _audit(self, actor: str, action: str, target: str, details: dict | None, s: Session) -> None:
        if self.events is not None:
            self.events.audit(actor, action, target, details, session=s)  # also mirrors to the Event_Log
        else:
            self.event_log.mirror_audit(s, actor, action, target, details)

    def _record(
        self,
        s: Session,
        now: datetime,
        result: str,
        *,
        identifier: str = "",
        user_id: str | None = None,
        client_ip: str | None = None,
        reason: str | None = None,
    ) -> None:
        AuthEventRepository(s).add(
            AuthEvent(
                timestamp=now,
                identifier=(identifier or "")[:IDENTIFIER_MAX],
                user_id=user_id,
                client_ip=(client_ip or None) and client_ip[:64],
                result=result,
                reason=reason,
            )
        )
        # Mirror sign-in history into the Event_Log (Requirement 23.2, category authentication).
        # Password change/reset rows are mirrored from their audit events instead.
        spec = _AUTH_EVENT_LOG.get(result)
        if spec is not None:
            key, severity = spec
            params = {"identifier": (identifier or "")[:IDENTIFIER_MAX], "reason": reason}
            if client_ip:
                params["client_ip"] = client_ip[:64]
            self.event_log.log("authentication", key, params,
                               actor_type="user" if user_id else "system", user_id=user_id,
                               severity=severity, result=result, session=s)

    def hash_password(self, password: str) -> str:
        if not password_ok(password):
            raise AuthServiceError(422, "password_length", "Password must be 10 to 128 characters.",
                                   {"min": 10, "max": 128})
        return self.hasher.hash(password)

    def _verify(self, stored_hash: str, password: str) -> bool:
        try:
            return self.hasher.verify(stored_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def _lock_state(self, s: Session, user_id: str, now: datetime) -> LockState:
        rows = AuthEventRepository(s).attempts_for_user(
            user_id, now - self._lock_lookback, (R_SUCCESS, R_FAILURE)
        )
        attempts = [Attempt(at=_aware(r.timestamp), success=r.result == R_SUCCESS) for r in rows]
        return self.lockout.evaluate(attempts, now)

    def _ip_key(self, client_ip: str | None) -> str:
        return client_ip or "unknown"

    def _rate_check_and_hit(self, client_ip: str | None, now: datetime) -> float:
        """Return 0 and record a hit when allowed, else seconds until allowed (no hit)."""
        key = self._ip_key(client_ip)
        with self._ip_lock:
            window = self.rate_limiter.window
            hits = [t for t in self._ip_hits.get(key, []) if now - t < window or t > now]
            if not self.rate_limiter.allowed(hits, now):
                self._ip_hits[key] = hits
                return max(self.rate_limiter.retry_after_s(hits, now), 1.0)
            hits.append(now)
            self._ip_hits[key] = hits
            return 0.0

    @staticmethod
    def _get_user(s: Session, user_id: str) -> User:
        user = UserRepository(s).get(user_id)
        if user is None:
            raise AuthServiceError(404, "user_not_found", "User not found.", {"user_id": user_id})
        return user

    # ------------------------------------------------------------------ accounts
    def create_user(
        self,
        *,
        username: str,
        email: str,
        role: str,
        password: str,
        actor: str,
        must_change: bool = True,
        now: datetime | None = None,
    ) -> dict:
        now = self._now(now)
        username = (username or "").strip()
        email = (email or "").strip()
        if not _USERNAME_RE.match(username):
            raise AuthServiceError(422, "username_invalid",
                                   "Username must be 3 to 64 letters, digits, '.', '_' or '-'.")
        if len(email) > EMAIL_MAX or not _EMAIL_RE.match(email):
            raise AuthServiceError(422, "email_invalid", "Email address is not valid.")
        if role not in ROLES:
            raise AuthServiceError(422, "role_invalid", "Role must be admin or member.", {"allowed": list(ROLES)})
        password_hash = self.hash_password(password)
        try:
            with self.db.session() as s:
                users = UserRepository(s)
                if users.by_username(username) is not None:
                    raise AuthServiceError(409, "username_taken", "Username is already in use.")
                if users.by_email(email) is not None:
                    raise AuthServiceError(409, "email_taken", "Email is already in use.")
                user = User(username=username, email=email, role=role, password_hash=password_hash,
                            active=True, must_change_password=must_change, created_at=now)
                users.add(user)
                s.flush()
                self._audit(actor, "user_create", f"user:{user.id}",
                            {"username": username, "role": role, "must_change_password": must_change}, s)
                return user_dict(user)
        except IntegrityError as exc:  # concurrent insert hit the case-insensitive unique index
            raise AuthServiceError(409, "user_exists", "Username or email is already in use.") from exc

    def get_user(self, user_id: str) -> dict | None:
        with self.db.session() as s:
            user = UserRepository(s).get(user_id)
            return user_dict(user) if user else None

    def get_language(self, user_id: str) -> str | None:
        """The user's stored language, or None when they have not chosen one yet."""
        with self.db.session() as s:
            row = UserRepository(s).preference(user_id)
            return row.language if row else None

    def set_language(self, user_id: str, language: str) -> str:
        """Store the user's language. Callers validate ``language`` against the supported set."""
        with self.db.session() as s:
            self._get_user(s, user_id)
            users = UserRepository(s)
            current = users.preference(user_id)
            previous = current.language if current is not None else None
            stored = users.set_language(user_id, language).language
            if previous != stored:
                self.event_log.log_user(user_id, "user_activity", "events.language_changed",
                                        {"language": stored}, prev=previous, new=stored,
                                        result="saved", session=s)
            return stored

    def list_users(self) -> list[dict]:
        with self.db.session() as s:
            return [user_dict(u) for u in UserRepository(s).all()]

    def user_count(self) -> int:
        with self.db.session() as s:
            return UserRepository(s).count()

    def active_admin_count(self) -> int:
        with self.db.session() as s:
            return UserRepository(s).active_admin_count()

    def set_role_active(
        self, admin: str, user_id: str, *, role: str | None = None, active: bool | None = None
    ) -> dict:
        """Change role and/or active flag. Refuses to remove the last active admin (409)."""
        if role is not None and role not in ROLES:
            raise AuthServiceError(422, "role_invalid", "Role must be admin or member.", {"allowed": list(ROLES)})
        with self.db.session() as s:
            users = UserRepository(s)
            user = self._get_user(s, user_id)
            new_role = role if role is not None else user.role
            new_active = active if active is not None else bool(user.active)
            was_active_admin = user.role == "admin" and bool(user.active)
            stays_active_admin = new_role == "admin" and new_active
            if was_active_admin and not stays_active_admin and users.active_admin_count() <= 1:
                raise AuthServiceError(409, "last_admin", "The last active administrator cannot be "
                                       "deactivated or demoted.")
            previous = {"role": user.role, "active": bool(user.active)}
            user.role = new_role
            user.active = new_active
            if not new_active:
                SessionRepository(s).revoke_for_user(user.id)
            s.flush()
            self._audit(admin, "user_update", f"user:{user.id}",
                        {"previous": previous, "new": {"role": new_role, "active": new_active}}, s)
            return user_dict(user)

    # ------------------------------------------------------------------ sign-in
    def authenticate(
        self, identifier: str, password: str, client_ip: str | None, now: datetime | None = None
    ) -> LoginResult:
        now = self._now(now)
        identifier = (identifier or "").strip()
        ident = identifier[:IDENTIFIER_MAX]

        retry = self._rate_check_and_hit(client_ip, now)
        if retry > 0:
            with self.db.session() as s:
                self._record(s, now, R_RATE_LIMITED, identifier=ident, client_ip=client_ip,
                             reason="rate_limited")
            return LoginResult(ok=False, reason="rate_limited", retry_after_s=retry)

        with self.db.session() as s:
            user = UserRepository(s).by_identifier(identifier) if identifier else None
            if user is None:
                self._verify(self._dummy_hash, password or "")  # equalise timing
                self._record(s, now, R_FAILURE, identifier=ident, client_ip=client_ip, reason="unknown_user")
                return LoginResult(ok=False, reason="invalid_credentials")

            state = self._lock_state(s, user.id, now)
            if state.locked:
                self._record(s, now, R_LOCKED, identifier=ident, user_id=user.id, client_ip=client_ip,
                             reason="account_locked")
                return LoginResult(ok=False, reason="locked", retry_after_s=state.retry_after_s)

            good = isinstance(password, str) and self._verify(user.password_hash, password)
            if good and user.active:
                if self.hasher.check_needs_rehash(user.password_hash):
                    user.password_hash = self.hasher.hash(password)
                user.last_login_at = now
                self._record(s, now, R_SUCCESS, identifier=ident, user_id=user.id, client_ip=client_ip,
                             reason="ok")
                s.flush()
                return LoginResult(ok=True, reason="ok", user=user_dict(user))

            self._record(s, now, R_FAILURE, identifier=ident, user_id=user.id, client_ip=client_ip,
                         reason="bad_password" if not good else "inactive")
            s.flush()
            after = self._lock_state(s, user.id, now)
            if after.locked:
                self._record(s, now, R_LOCKOUT, identifier=ident, user_id=user.id, client_ip=client_ip,
                             reason="too_many_failures")
                return LoginResult(ok=False, reason="locked", retry_after_s=after.retry_after_s)
            return LoginResult(ok=False, reason="invalid_credentials")

    # ------------------------------------------------------------------ sessions
    def open_session(self, user_id: str, now: datetime | None = None) -> SessionToken:
        now = self._now(now)
        raw = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self.db.session() as s:
            self._get_user(s, user_id)
            row = AuthSession(user_id=user_id, token_sha256=token_digest(raw), csrf_token=csrf,
                              created_at=now, last_seen_at=now,
                              expires_at=now + timedelta(seconds=self.absolute_lifetime_s))
            SessionRepository(s).add(row)
            s.flush()
            return SessionToken(token=raw, csrf_token=csrf, session_id=row.id, expires_at=row.expires_at)

    def resolve_session(self, raw_token: str | None, now: datetime | None = None) -> Principal | None:
        """Return the signed-in principal, or None when the token is unknown, revoked or expired.

        An expired session is revoked and a ``session_expired`` Auth_Event is recorded once.
        """
        if not raw_token:
            return None
        now = self._now(now)
        digest = token_digest(raw_token)
        with self.db.session() as s:
            row = SessionRepository(s).by_digest(digest)
            if row is None or row.revoked_at is not None:
                return None
            user = UserRepository(s).get(row.user_id)
            if user is None or not user.active:
                return None
            created, last_seen = _aware(row.created_at), _aware(row.last_seen_at)
            if not session_valid(created, last_seen, now, self.idle_timeout_s, self.absolute_lifetime_s):
                row.revoked_at = now
                reason = "absolute" if (now - created).total_seconds() > self.absolute_lifetime_s else "idle"
                self._record(s, now, R_SESSION_EXPIRED, identifier=user.username, user_id=user.id,
                             reason=reason)
                return None
            if (now - last_seen).total_seconds() >= LAST_SEEN_RESOLUTION_S:
                row.last_seen_at = now
            return Principal(user_id=user.id, username=user.username, email=user.email, role=user.role,
                             must_change_password=bool(user.must_change_password), session_id=row.id,
                             session_digest=digest, csrf_token=row.csrf_token)

    def revoke_session(self, digest: str, now: datetime | None = None, reason: str = "logout") -> bool:
        """Revoke one session by token digest (logout). Returns True when a live session was revoked."""
        now = self._now(now)
        with self.db.session() as s:
            row = SessionRepository(s).by_digest(digest)
            if row is None or row.revoked_at is not None:
                return False
            row.revoked_at = now
            user = UserRepository(s).get(row.user_id)
            self._record(s, now, R_LOGOUT if reason == "logout" else R_SESSION_REVOKED,
                         identifier=user.username if user else "", user_id=row.user_id, reason=reason)
            return True

    def revoke_user_sessions(self, user_id: str, except_digest: str | None = None) -> int:
        with self.db.session() as s:
            return SessionRepository(s).revoke_for_user(user_id, except_digest)

    # ------------------------------------------------------------------ passwords
    def set_password(
        self,
        user_id: str,
        new_password: str,
        actor: str,
        clear_must_change: bool,
        *,
        keep_session_digest: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Store a new hash and revoke the user's sessions except ``keep_session_digest``."""
        now = self._now(now)
        new_hash = self.hash_password(new_password)
        with self.db.session() as s:
            user = self._get_user(s, user_id)
            user.password_hash = new_hash
            user.must_change_password = not clear_must_change
            SessionRepository(s).revoke_for_user(user.id, keep_session_digest)
            self._record(s, now, R_PASSWORD_CHANGE, identifier=user.username, user_id=user.id,
                         reason="self" if actor == user.id else "admin")
            self._audit(actor, "password_change", f"user:{user.id}", None, s)

    def change_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
        *,
        current_session_digest: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Self-service change (Req 2.7): requires the correct current password."""
        with self.db.session() as s:
            user = self._get_user(s, user_id)
            ok = isinstance(current_password, str) and self._verify(user.password_hash, current_password)
        if not ok:
            raise AuthServiceError(403, "current_password_invalid", "Current password is incorrect.")
        if current_password == new_password:
            raise AuthServiceError(422, "password_unchanged", "New password must differ from the current one.")
        self.set_password(user_id, new_password, user_id, clear_must_change=True,
                          keep_session_digest=current_session_digest, now=now)

    def reset_password(self, admin: str, user_id: str, new_password: str, now: datetime | None = None) -> None:
        """Admin reset (Req 2.5): new hash, must-change set, every session revoked."""
        now = self._now(now)
        new_hash = self.hash_password(new_password)
        with self.db.session() as s:
            user = self._get_user(s, user_id)
            user.password_hash = new_hash
            user.must_change_password = True
            SessionRepository(s).revoke_for_user(user.id)
            self._record(s, now, R_PASSWORD_RESET, identifier=user.username, user_id=user.id,
                         reason="admin_reset")
            self._audit(admin, "password_reset", f"user:{user.id}", None, s)

    # ------------------------------------------------------------------ login history
    def list_auth_events(self, limit: int = 200, before: datetime | None = None) -> list[dict]:
        limit = max(1, min(int(limit), 1000))
        with self.db.session() as s:
            rows = AuthEventRepository(s).list(limit, _aware(before) if before else None)
            names = {u.id: u.username for u in UserRepository(s).all()}
            return [
                {
                    "id": r.id,
                    "timestamp": _aware(r.timestamp).isoformat(),
                    "identifier": r.identifier,
                    "user_id": r.user_id,
                    "username": names.get(r.user_id) if r.user_id else None,
                    "client_ip": r.client_ip,
                    "result": r.result,
                    "reason": r.reason,
                }
                for r in rows
            ]


__all__ = [
    "AuthService",
    "AuthServiceError",
    "LoginResult",
    "Principal",
    "ROLES",
    "SessionToken",
    "token_digest",
    "user_dict",
]
