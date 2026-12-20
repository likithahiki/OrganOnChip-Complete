"""First-administrator bootstrap (Requirement 5).

The backend ships with no user account and no default password. An administrator is
created either interactively with ``python -m app.cli create-admin`` or, on first
start, from the environment variables ``OOC_INITIAL_ADMIN_USERNAME``,
``OOC_INITIAL_ADMIN_EMAIL`` and ``OOC_INITIAL_ADMIN_PASSWORD``. The env path only
runs while no user exists and always sets the must-change-password flag.

Passwords are never logged, audited or written to auth_events.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from app.database.base import Database
from app.services.auth_service import AuthService, AuthServiceError

log = logging.getLogger("ooc.bootstrap")

ENV_USERNAME = "OOC_INITIAL_ADMIN_USERNAME"
ENV_EMAIL = "OOC_INITIAL_ADMIN_EMAIL"
ENV_PASSWORD = "OOC_INITIAL_ADMIN_PASSWORD"
ENV_VARS = (ENV_USERNAME, ENV_EMAIL, ENV_PASSWORD)

R_BOOTSTRAP = "bootstrap"  # auth_events.result for an admin created by a bootstrap path


def record_bootstrap(auth: AuthService, events, user: dict, source: str) -> None:
    """Write the bootstrap system event and auth_event for a newly created admin."""
    if events is not None:
        events.system("auth", "admin_bootstrap",
                      f"Administrator '{user['username']}' created by {source} bootstrap",
                      details={"user_id": user["user_id"], "username": user["username"],
                               "source": source,
                               "must_change_password": user["must_change_password"]})
    with auth.db.session() as s:
        auth._record(s, auth._now(None), R_BOOTSTRAP, identifier=user["username"],
                     user_id=user["user_id"], reason=source)


def bootstrap_admin_from_env(
    db: Database,
    events=None,
    *,
    auth: AuthService | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict | None:
    """Create the first admin from ``OOC_INITIAL_ADMIN_*`` when no user exists.

    Returns the created user dict, or None when nothing was created. Never raises
    for bad input: problems are recorded as a system warning so startup continues.
    """
    env = os.environ if environ is None else environ
    values = {k: (env.get(k) or "") for k in ENV_VARS}
    username = values[ENV_USERNAME].strip()
    email = values[ENV_EMAIL].strip()
    password = values[ENV_PASSWORD]
    provided = [k for k in ENV_VARS if (values[k].strip() if k != ENV_PASSWORD else values[k])]
    if not provided:
        return None

    auth = auth or AuthService(db, events)
    if auth.user_count() > 0:
        log.info("Initial-admin environment variables ignored: users already exist")
        return None

    def warn(message: str, details: dict) -> None:
        if events is not None:
            events.system("auth", "admin_bootstrap_failed", message, severity="warning", details=details)
        else:
            log.warning(message)

    missing = [k for k in ENV_VARS if k not in provided]
    if missing:
        warn("Initial-admin bootstrap skipped: incomplete environment variables",
             {"missing": missing})
        return None

    try:
        user = auth.create_user(username=username, email=email, role="admin", password=password,
                                actor="bootstrap:env", must_change=True)
    except AuthServiceError as exc:
        warn(f"Initial-admin bootstrap failed: {exc.message}", {"code": exc.code})
        return None

    record_bootstrap(auth, events, user, "env")
    return user


__all__ = ["ENV_VARS", "R_BOOTSTRAP", "bootstrap_admin_from_env", "record_bootstrap"]
