"""Command-line administration.

Usage (from ``backend/``)::

    python -m app.cli create-admin --username alice --email alice@example.org
    python -m app.cli create-admin --username bob --email bob@example.org --additional

The password is read twice from a hidden prompt; it is never accepted as an argument
or environment variable here. ``create-admin`` refuses (exit code 2) when an active
administrator already exists unless ``--additional`` is given. An additional admin
gets the must-change-password flag, since someone else chose the password.

Exit codes: 0 created, 1 invalid input / prompt failure, 2 refused (admin exists).
"""

from __future__ import annotations

import argparse
import getpass
import sys

from app.config.settings import Settings
from app.database.base import Database
from app.services.auth_service import AuthService, AuthServiceError
from app.services.bootstrap import record_bootstrap
from app.services.events import EventRecorder

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_REFUSED = 2


def _read_password() -> str | None:
    first = getpass.getpass("Password (10-128 characters): ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        print("Passwords do not match.", file=sys.stderr)
        return None
    return first


def create_admin(username: str, email: str, additional: bool, settings: Settings | None = None) -> int:
    settings = settings or Settings()
    db = Database(settings.database_url)
    try:
        if settings.auto_migrate:
            db.upgrade()
        events = EventRecorder(db)
        auth = AuthService(db, events)
        if auth.active_admin_count() > 0 and not additional:
            print("An active administrator already exists. Use --additional to create another.",
                  file=sys.stderr)
            return EXIT_REFUSED
        try:
            password = _read_password()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.", file=sys.stderr)
            return EXIT_INVALID
        if password is None:
            return EXIT_INVALID
        try:
            user = auth.create_user(username=username, email=email, role="admin", password=password,
                                    actor="bootstrap:cli", must_change=additional)
        except AuthServiceError as exc:
            print(f"Error: {exc.message}", file=sys.stderr)
            return EXIT_INVALID
        record_bootstrap(auth, events, user, "cli")
        print(f"Administrator '{user['username']}' created.")
        return EXIT_OK
    finally:
        db.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Organ-on-Chip administration")
    sub = parser.add_subparsers(dest="command", required=True)
    ca = sub.add_parser("create-admin", help="Create an administrator account")
    ca.add_argument("--username", required=True)
    ca.add_argument("--email", required=True)
    ca.add_argument("--additional", action="store_true",
                    help="Allow creating an admin when an active admin already exists")
    args = parser.parse_args(argv)
    if args.command == "create-admin":
        return create_admin(args.username, args.email, args.additional)
    parser.error(f"unknown command {args.command}")
    return EXIT_INVALID


if __name__ == "__main__":
    sys.exit(main())
