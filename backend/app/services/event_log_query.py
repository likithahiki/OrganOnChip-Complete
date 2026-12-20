"""Read side of the Event_Log: filtered, cursor-paginated queries and CSV export.

Requirements 24.3 (filters), 24.4 (AI training history via ``category=ai_training``),
24.5 (CSV export) and 24.6 (pages of at most 1000 entries with a next-page cursor).
There is deliberately no update or delete path here or anywhere else (Requirement 23.3).
"""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.database.base import Database
from app.database.models import EVENT_LOG_CATEGORIES, EventLog, Simulation, User
from app.database.repositories import EventLogRepository, SimulationRepository, UserRepository
from app.services.event_log import SEVERITIES

log = logging.getLogger("ooc.event_log")

MAX_PAGE = 1000
DEFAULT_PAGE = 200
LANGUAGES = ("en", "te", "hi")
CSV_COLUMNS = ("timestamp", "simulation", "category", "severity", "actor", "description", "description_key",
               "parameters", "previous_value", "new_value", "result")
UTF8_BOM = "\ufeff"

# Characters that make spreadsheet software treat a cell as a formula (OWASP CSV injection).
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

LOCALES_DIR = Path(__file__).resolve().parents[3] / "frontend" / "src" / "i18n" / "locales"


class EventLogQueryError(ValueError):
    def __init__(self, code: str, message: str, params: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.params = code, message, params or {}


@dataclass
class EventLogFilters:
    start: datetime | None = None
    end: datetime | None = None
    users: Sequence[str] = field(default_factory=tuple)        # user ids or usernames
    categories: Sequence[str] = field(default_factory=tuple)
    severities: Sequence[str] = field(default_factory=tuple)
    simulation: str | None = None                              # internal id or SIM- display id
    q: str | None = None

    def validate(self) -> None:
        bad = sorted(set(self.categories) - set(EVENT_LOG_CATEGORIES))
        if bad:
            raise EventLogQueryError("invalid_category", "Unknown event category.",
                                     {"invalid": bad, "allowed": list(EVENT_LOG_CATEGORIES)})
        bad = sorted(set(self.severities) - set(SEVERITIES))
        if bad:
            raise EventLogQueryError("invalid_severity", "Unknown severity.",
                                     {"invalid": bad, "allowed": list(SEVERITIES)})
        if self.start and self.end and _utc(self.start) > _utc(self.end):
            raise EventLogQueryError("invalid_range", "'from' must not be after 'to'.")


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return _utc(dt).isoformat() if dt is not None else None


# --------------------------------------------------------------------------- cursor
def encode_cursor(row: EventLog) -> str:
    raw = f"{_utc(row.timestamp).isoformat()}|{row.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        ts, row_id = base64.urlsafe_b64decode(padded.encode()).decode().rsplit("|", 1)
        return _utc(datetime.fromisoformat(ts)), int(row_id)
    except Exception as exc:
        raise EventLogQueryError("invalid_cursor", "The page cursor is not valid.") from exc


# --------------------------------------------------------------------------- CSV helpers
def csv_safe(value: Any) -> str:
    """Text for one CSV cell, neutralising spreadsheet formulas (plain numbers are kept)."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else (
        json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else str(value))
    if text.startswith(_FORMULA_PREFIXES) and not _PLAIN_NUMBER.match(text):
        return "'" + text
    return text


@lru_cache(maxsize=8)
def _locale(lang: str) -> dict:
    path = LOCALES_DIR / f"{lang}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _lookup(tree: Mapping, key: str) -> str | None:
    node: Any = tree
    for part in key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def describe(key: str, params: Mapping | None, lang: str = "en") -> str:
    """Description in ``lang`` (falling back to English, then the key) with placeholders filled."""
    template = _lookup(_locale(lang), key) or _lookup(_locale("en"), key) or key
    values = params or {}

    def fill(m: re.Match) -> str:
        v = values.get(m.group(1))
        if v is None:
            return ""
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)

    return _PLACEHOLDER.sub(fill, template)


# --------------------------------------------------------------------------- service
class EventLogQueryService:
    def __init__(self, db: Database):
        self.db = db

    def page(self, filters: EventLogFilters, *, cursor: str | None = None, limit: int = DEFAULT_PAGE) -> dict:
        filters.validate()
        limit = max(1, min(int(limit), MAX_PAGE))
        after = decode_cursor(cursor) if cursor else None
        with self.db.session() as s:
            rows = self._fetch(s, filters, after, limit + 1)
            more = len(rows) > limit
            rows = list(rows[:limit])
            items = self._serialise(s, rows)
            return {"items": items, "next_cursor": encode_cursor(rows[-1]) if more and rows else None,
                    "limit": limit}

    def iter_csv(self, filters: EventLogFilters, lang: str = "en") -> Iterator[str]:
        """UTF-8 CSV text chunks (BOM first, then a header row), newest entries first."""
        filters.validate()
        lang = lang if lang in LANGUAGES else "en"
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")

        def flush() -> str:
            out = buf.getvalue()
            buf.seek(0)
            buf.truncate(0)
            return out

        writer.writerow(CSV_COLUMNS)
        yield UTF8_BOM + flush()
        after: tuple[datetime, int] | None = None
        while True:
            with self.db.session() as s:
                rows = list(self._fetch(s, filters, after, MAX_PAGE))
                items = self._serialise(s, rows)
            if not rows:
                return
            for item in items:
                params = item["params"] or {}
                writer.writerow([csv_safe(v) for v in (
                    item["timestamp"],
                    item["simulation_display_id"] or item["simulation_id"],
                    item["category"],
                    item["severity"],
                    item["actor"]["username"] or item["actor"]["type"],
                    describe(item["description_key"], params, lang),
                    item["description_key"],
                    params or None,
                    item["previous_value"],
                    item["new_value"],
                    item["result"],
                )])
            yield flush()
            if len(rows) < MAX_PAGE:
                return
            last = rows[-1]
            after = (_utc(last.timestamp), last.id)

    # ---- internals --------------------------------------------------------------------
    def _fetch(self, s: Session, f: EventLogFilters, after: tuple[datetime, int] | None,
               limit: int) -> Sequence[EventLog]:
        sim_id: str | None = None
        if f.simulation:
            sims = SimulationRepository(s)
            ref = f.simulation.strip()
            sim = sims.get(ref) or sims.by_display_id(ref.upper())
            if sim is None:
                return []
            sim_id = sim.id
        user_ids: list[str] | None = None
        if f.users:
            users = UserRepository(s)
            user_ids = []
            for ref in f.users:
                u = users.get(ref) or users.by_username(ref)
                if u is not None:
                    user_ids.append(u.id)
            if not user_ids:
                return []
        q = (f.q or "").strip() or None
        return EventLogRepository(s).query(
            simulation_id=sim_id, user_ids=user_ids, categories=list(f.categories) or None,
            severities=list(f.severities) or None, start=f.start, end=f.end, text=q, cursor=after, limit=limit)

    @staticmethod
    def _serialise(s: Session, rows: Sequence[EventLog]) -> list[dict]:
        user_ids = {r.user_id for r in rows if r.user_id}
        sim_ids = {r.simulation_id for r in rows if r.simulation_id}
        names = {u.id: u.username for u in (s.get(User, uid) for uid in user_ids) if u is not None}
        displays = {x.id: x.display_id for x in (s.get(Simulation, sid) for sid in sim_ids) if x is not None}
        out = []
        for r in rows:
            params = r.params_json or {}
            username = names.get(r.user_id) if r.user_id else None
            if username is None and r.actor_type == "user":
                username = params.get("actor") or params.get("username")
            out.append({
                "id": r.id,
                "timestamp": _iso(r.timestamp),
                "actor": {"type": r.actor_type, "user_id": r.user_id, "username": username},
                "simulation_id": r.simulation_id,
                "simulation_display_id": displays.get(r.simulation_id) if r.simulation_id else None,
                "category": r.category,
                "severity": r.severity,
                "description_key": r.description_key,
                "params": params,
                "previous_value": r.previous_value,
                "new_value": r.new_value,
                "result": r.result,
            })
        return out


__all__ = [
    "CSV_COLUMNS",
    "EventLogFilters",
    "EventLogQueryError",
    "EventLogQueryService",
    "MAX_PAGE",
    "csv_safe",
    "decode_cursor",
    "describe",
    "encode_cursor",
]
