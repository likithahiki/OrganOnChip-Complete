"""Alert lifecycle: raise (de-duplicated per code+source), acknowledge, resolve."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.database.base import Database
from app.database.models import Alert, utcnow
from app.database.repositories import AlertRepository
from app.services.events import EventRecorder

SEVERITIES = ("info", "warning", "critical")


class AlertService:
    def __init__(self, db: Database, events: EventRecorder):
        self.db = db
        self.events = events

    def raise_alert(
        self,
        code: str,
        source: str,
        severity: str,
        message: str,
        details: dict | None = None,
        session: Session | None = None,
    ) -> None:
        if session is None:
            with self.db.session() as s:
                self._raise(s, code, source, severity, message, details)
        else:
            self._raise(session, code, source, severity, message, details)

    def _raise(self, s: Session, code, source, severity, message, details) -> None:
        repo = AlertRepository(s)
        existing = repo.open_for(code, source)
        now = utcnow()
        if existing is not None:
            existing.occurrences += 1
            existing.last_seen_at = now
            existing.message = message
            existing.details = details
            if SEVERITIES.index(severity) > SEVERITIES.index(existing.severity):
                existing.severity = severity
            return
        s.add(Alert(code=code, source=source, severity=severity, message=message, details=details,
                    status="open", opened_at=now, last_seen_at=now))
        self.events.system("alerts", "alert_opened", f"[{severity}] {code} ({source}): {message}",
                           severity=severity if severity != "critical" else "error",
                           details={"code": code, "source": source, **(details or {})}, session=s)

    def resolve(self, code: str, source: str, by: str = "system", session: Session | None = None) -> bool:
        def _do(s: Session) -> bool:
            existing = AlertRepository(s).open_for(code, source)
            if existing is None:
                return False
            existing.status = "resolved"
            existing.resolved_at = utcnow()
            existing.resolved_by = by
            self.events.system("alerts", "alert_resolved", f"{code} ({source}) resolved by {by}",
                               details={"code": code, "source": source}, session=s)
            return True

        if session is None:
            with self.db.session() as s:
                return _do(s)
        return _do(session)

    def acknowledge(self, alert_id: int, actor: str) -> Alert | None:
        with self.db.session() as s:
            a = s.get(Alert, alert_id)
            if a is None:
                return None
            if a.status == "open":
                a.status = "acknowledged"
                a.acknowledged_at = utcnow()
                a.acknowledged_by = actor
                self.events.audit(actor, "alert_acknowledge", f"alert:{alert_id}", {"code": a.code}, session=s)
            return a

    def resolve_by_id(self, alert_id: int, actor: str) -> Alert | None:
        with self.db.session() as s:
            a = s.get(Alert, alert_id)
            if a is None:
                return None
            if a.status != "resolved":
                a.status = "resolved"
                a.resolved_at = utcnow()
                a.resolved_by = actor
                self.events.audit(actor, "alert_resolve", f"alert:{alert_id}", {"code": a.code}, session=s)
            return a
