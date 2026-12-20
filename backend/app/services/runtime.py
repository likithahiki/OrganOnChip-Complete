"""Small persisted key/value store for runtime state (mode, e-stop, scenario...)."""

from __future__ import annotations

import copy
import threading

from app.database.base import Database
from app.database.repositories import RuntimeRepository


class RuntimeStore:
    def __init__(self, db: Database):
        self.db = db
        self._cache: dict[str, dict] = {}
        self._lock = threading.RLock()

    def get(self, key: str, default: dict | None = None) -> dict:
        with self._lock:
            if key not in self._cache:
                with self.db.session() as s:
                    value = RuntimeRepository(s).get(key)
                self._cache[key] = value if value is not None else copy.deepcopy(default or {})
            return copy.deepcopy(self._cache[key])

    def put(self, key: str, value: dict) -> None:
        with self._lock:
            with self.db.session() as s:
                RuntimeRepository(s).put(key, value)
            self._cache[key] = copy.deepcopy(value)
