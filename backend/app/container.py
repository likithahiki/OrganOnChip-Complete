"""Builds and wires all services; runs the background analytics/control loop."""

from __future__ import annotations

import logging
import threading
import time

from argon2 import PasswordHasher

from app.config.settings import Settings
from app.database.base import Database
from app.ingestion.service import IngestionService
from app.services.alerts import AlertService
from app.services.analytics_service import AnalyticsService
from app.services.auth_service import AuthService
from app.services.bootstrap import bootstrap_admin_from_env
from app.services.config_manager import ConfigManager
from app.services.control_service import ControlService
from app.services.events import EventRecorder
from app.services.ml_service import MLService
from app.services.runtime import RuntimeStore
from app.services.simulation_service import SimulationService
from app.simulation.engine import SimulationEngine

log = logging.getLogger("ooc.container")


def build_auth_service(settings: Settings, db: Database, events: EventRecorder | None,
                       hasher: PasswordHasher | None = None) -> AuthService:
    """The single place an AuthService is built from settings (session timeouts, lockout, rate limit)."""
    return AuthService(
        db,
        events,
        hasher=hasher,
        idle_timeout_s=settings.session_idle_timeout_s,
        absolute_lifetime_s=settings.session_absolute_lifetime_s,
        lockout_threshold=settings.login_lockout_threshold,
        lockout_window_s=settings.login_lockout_window_s,
        lockout_duration_s=settings.login_lockout_duration_s,
        rate_limit_per_minute=settings.login_rate_limit_per_minute,
    )


class Container:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.started_at = time.time()
        self.db = Database(settings.database_url)
        self.events = EventRecorder(self.db)
        self.event_log = self.events.event_log  # append-only Event_Log (Requirement 23)
        self.alerts = AlertService(self.db, self.events)
        self.runtime = RuntimeStore(self.db)
        self.config_manager = ConfigManager(self.db, self.events, settings.config_path)
        provider = lambda: self.config_manager.config  # noqa: E731
        self.ingestion = IngestionService(self.db, provider, self.events, self.alerts, settings.max_clock_skew_s)
        self.analytics = AnalyticsService(self.db, provider, self.alerts, self.events)
        self.control = ControlService(self.db, provider, self.runtime, self.analytics, self.alerts, self.events)
        self.control._config_version_provider = lambda: self.config_manager.version_id
        self.ml = MLService(self.db, self.events, settings.data_path, settings.max_upload_mb,
                            settings.max_extracted_mb, settings.max_archive_members)
        self.config_manager.on_change(self.control.on_config_change)
        self.auth = build_auth_service(settings, self.db, self.events)
        self.simulations = SimulationService(self.db, provider, self.events)
        # Backend-hosted engine for the running simulation; proposals/commands link to it.
        self.simulation_engine = SimulationEngine(provider, self.simulations, self.ingestion, self.control,
                                                  self.events)
        self.control._simulation_id_provider = self.simulation_engine.current_simulation_id
        self.control._proposals_suspended_provider = self._simulation_paused
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.loop_errors = 0
        self.last_loop_at: dict[str, float] = {}

    def startup(self) -> None:
        if self.settings.auto_migrate:
            self.db.upgrade()
        # First-admin bootstrap from OOC_INITIAL_ADMIN_* (only when no user exists; Req 5.4).
        bootstrap_admin_from_env(self.db, self.events, auth=self.auth)
        if self.settings.operator_tokens.strip():
            # Operator tokens are replaced by user sessions (Requirement 6.4).
            self.events.system(
                "auth", "operator_tokens_ignored",
                "OOC_OPERATOR_TOKENS is set but ignored: operator tokens are replaced by user accounts",
                severity="warning")
        self.config_manager.load_initial()
        # Simulations left running/paused by a previous process cannot continue (Req 11.5).
        # Needs the configuration (parameter -> measurement key) for the final values.
        self.simulations.recover_on_startup()
        self.control.start()
        self.ml.start()
        self.events.system("backend", "startup", "Backend started",
                           details={"config": self.config_manager.config.config_name,
                                    "mode": self.config_manager.config.operating_mode})
        if self.settings.background_services:
            self._spawn("analytics", lambda: self.config_manager.config.analytics.interval_s, self.analytics.tick)
            self._spawn("control", lambda: self.config_manager.config.control.loop_interval_s, self.control.tick)
            self._spawn("simulation", self._simulation_interval, self.simulation_engine.tick)

    def _simulation_paused(self) -> bool:
        sim = self.simulations.active()
        return sim is not None and sim["status"] == "paused"

    def _simulation_interval(self) -> float:
        sim = self.config_manager.config.simulation
        return sim.publish_interval_s if sim is not None else 1.0

    def _spawn(self, name: str, interval, fn) -> None:
        def run() -> None:
            while not self._stop.is_set():
                try:
                    fn()
                    self.last_loop_at[name] = time.time()
                except Exception:
                    self.loop_errors += 1
                    log.exception(f"{name} loop iteration failed", extra={"component": name})
                self._stop.wait(max(0.2, float(interval())))

        t = threading.Thread(target=run, name=f"loop-{name}", daemon=True)
        t.start()
        self._threads.append(t)

    def shutdown(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=5)
        self.ml.shutdown()
        try:
            self.events.system("backend", "shutdown", "Backend stopped")
        except Exception:
            pass
        self.db.dispose()
