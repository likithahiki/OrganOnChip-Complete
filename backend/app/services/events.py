"""System-event and audit recording (database + structured log).

Every ``system``/``audit`` call also writes a matching Event_Log row in the same session
(``EventLogService.mirror_*``, Requirement 23.5). Pass ``mirror=False`` only when the same
action is already mirrored by another call (one Event_Log row per action).
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.database.base import Database
from app.database.models import AuditEvent, SystemEvent, utcnow
from app.database.repositories import EventRepository
from app.services.event_log import EventLogService

log = logging.getLogger("ooc.events")

_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING,
           "error": logging.ERROR, "critical": logging.CRITICAL}


class EventRecorder:
    def __init__(self, db: Database, event_log: EventLogService | None = None):
        self.db = db
        self.event_log = event_log if event_log is not None else EventLogService(db)

    def system(
        self,
        component: str,
        event_type: str,
        message: str,
        severity: str = "info",
        details: dict | None = None,
        session: Session | None = None,
        mirror: bool = True,
    ) -> None:
        log.log(_LEVELS.get(severity, logging.INFO), message,
                extra={"component": component, "event_type": event_type})
        ev = SystemEvent(component=component, event_type=event_type, severity=severity,
                         message=message, details_json=details, timestamp=utcnow())
        if session is not None:
            EventRepository(session).add_system(ev)
            if mirror:
                self.event_log.mirror_system(session, component, event_type, message, severity, details)
        else:
            with self.db.session() as s:
                EventRepository(s).add_system(ev)
                if mirror:
                    self.event_log.mirror_system(s, component, event_type, message, severity, details)

    def audit(
        self,
        actor: str,
        action: str,
        target: str,
        details: dict | None = None,
        session: Session | None = None,
        mirror: bool = True,
    ) -> None:
        log.info(f"audit {action} {target}", extra={"actor": actor, "event_type": action})
        ev = AuditEvent(actor=actor, action=action, target=target, details_json=details, timestamp=utcnow())
        if session is not None:
            EventRepository(session).add_audit(ev)
            if mirror:
                self.event_log.mirror_audit(session, actor, action, target, details)
        else:
            with self.db.session() as s:
                EventRepository(s).add_audit(ev)
                if mirror:
                    self.event_log.mirror_audit(s, actor, action, target, details)
