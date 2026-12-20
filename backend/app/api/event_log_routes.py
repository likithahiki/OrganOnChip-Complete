"""Event_Log history and export API (any signed-in user; read-only).

* ``GET /api/v1/event-log``             filtered page, newest first:
  ``{"items": [entry], "next_cursor": str | null, "limit": int}``
* ``GET /api/v1/event-log/export.csv``  same filters, streamed UTF-8 CSV (with BOM) of every match

Filters (all optional, combinable): ``from``/``to`` (ISO datetimes, naive = UTC), ``user``
(repeatable; user id or username), ``category`` (repeatable), ``severity`` (repeatable),
``simulation`` (internal id or ``SIM-`` display id) and ``q`` (text in the description key,
parameters, result or simulation display id). ``cursor`` + ``limit`` (1..1000, default 200)
page the list; AI training history is ``category=ai_training`` (Requirement 24.4).

Entry: ``{id, timestamp, actor: {type, user_id, username}, simulation_id, simulation_display_id,
category, severity, description_key, params, previous_value, new_value, result}``.

There are no update or delete endpoints for the Event_Log (Requirement 23.3).
Errors: ``422 {"detail", "code", "params"}`` for unknown category/severity, bad range or cursor.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import get_container, require_user
from app.container import Container
from app.database.models import utcnow
from app.services.auth_service import Principal
from app.services.event_log_query import (
    DEFAULT_PAGE,
    LANGUAGES,
    MAX_PAGE,
    EventLogFilters,
    EventLogQueryError,
    EventLogQueryService,
)

event_log_api = APIRouter(prefix="/api/v1", tags=["event-log"])


def _svc(c: Container = Depends(get_container)) -> EventLogQueryService:
    return EventLogQueryService(c.db)


def _filters(
    start: datetime | None = Query(None, alias="from"),
    end: datetime | None = Query(None, alias="to"),
    user: list[str] = Query([], max_length=64),
    category: list[str] = Query([], max_length=32),
    severity: list[str] = Query([], max_length=16),
    simulation: str | None = Query(None, max_length=32, description="Internal id or SIM- display id"),
    q: str | None = Query(None, max_length=100),
) -> EventLogFilters:
    return EventLogFilters(start=start, end=end, users=tuple(user), categories=tuple(category),
                           severities=tuple(severity), simulation=simulation, q=q)


def _error(exc: EventLogQueryError) -> JSONResponse:
    return JSONResponse({"detail": exc.message, "code": exc.code, "params": exc.params}, status_code=422)


@event_log_api.get("/event-log")
def event_log(
    filters: EventLogFilters = Depends(_filters),
    cursor: str | None = Query(None, max_length=200),
    limit: int = Query(DEFAULT_PAGE, ge=1, le=MAX_PAGE),
    _: Principal = Depends(require_user),
    svc: EventLogQueryService = Depends(_svc),
):
    try:
        return svc.page(filters, cursor=cursor, limit=limit)
    except EventLogQueryError as exc:
        return _error(exc)


@event_log_api.get("/event-log/export.csv")
def export_csv(
    filters: EventLogFilters = Depends(_filters),
    lang: str = Query("en", pattern="^(" + "|".join(LANGUAGES) + ")$"),
    _: Principal = Depends(require_user),
    svc: EventLogQueryService = Depends(_svc),
):
    try:
        filters.validate()
    except EventLogQueryError as exc:
        return _error(exc)
    name = f"event-log-{utcnow().strftime('%Y%m%dT%H%M%SZ')}.csv"
    return StreamingResponse(
        (chunk.encode("utf-8") for chunk in svc.iter_csv(filters, lang)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )
