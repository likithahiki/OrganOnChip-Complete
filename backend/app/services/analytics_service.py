"""Periodic analytics: window statistics, anomaly alerts, baseline forecasts,
device connectivity. Produces the snapshot used by the dashboard and the
decision engine."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np

from app.ai.baseline import BaselineTrendModel
from app.ai.interface import FeatureWindow
from app.analytics.anomaly import detect_conditions
from app.analytics.descriptive import compute_window_stats
from app.config.schema import SystemConfig
from app.database.base import Database
from app.database.models import Prediction, utcnow
from app.database.repositories import DeviceRepository, PredictionRepository, TelemetryRepository
from app.services.alerts import AlertService
from app.services.events import EventRecorder

MEASUREMENT_ALERT_CODES = (
    "NO_DATA", "STALE_DATA", "CRITICAL_LOW", "WARNING_LOW", "CRITICAL_HIGH", "WARNING_HIGH",
    "SPIKE", "RAPID_CHANGE", "FLATLINE", "DATA_GAP", "SENSOR_DISAGREEMENT",
)


def _epoch(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


class AnalyticsService:
    ALERT_HOLD_S = 30.0
    PREDICTION_STORE_INTERVAL_S = 30.0

    def __init__(self, db: Database, config_provider, alerts: AlertService, events: EventRecorder):
        self.db = db
        self._config = config_provider
        self.alerts = alerts
        self.events = events
        self.baseline = BaselineTrendModel()
        self._lock = threading.RLock()
        self._snapshot: dict = {"generated_at": None, "measurements": {}, "devices": {}}
        self._condition_seen: dict[tuple[str, str], float] = {}
        self._sources_initialised: set[str] = set()
        self._last_pred_store = -1e9
        self.extra_predictors: list = []   # callables(latest_by_key) -> list[PredictionResult]

    @property
    def config(self) -> SystemConfig:
        return self._config()

    # -------------------------------------------------------------------------------
    def window(self, measurement_key: str, window_s: float, now: datetime | None = None) -> dict:
        """Valid readings for one measurement plus window statistics."""
        cfg = self.config
        m = cfg.measurement(measurement_key)
        now = now or utcnow()
        start = now - timedelta(seconds=window_s)
        with self.db.session() as s:
            rows = TelemetryRepository(s).window(measurement_key, start, now, valid_only=True)
        t = np.array([_epoch(r.ts) for r in rows], dtype=float)
        v = np.array([r.value for r in rows], dtype=float)
        order = np.argsort(t, kind="stable")
        t, v = t[order], v[order]
        sensors = cfg.sensors_for(measurement_key)
        interval = min((sd.sampling_interval_s for sd in sensors), default=None)
        stats = compute_window_stats(t, v, _epoch(now), window_s, interval, max(1, len(sensors)))
        per_sensor: dict[str, float] = {}
        for r in rows:
            per_sensor[r.sensor_id] = float(r.value)
        sources = sorted({r.source for r in rows})
        return {"measurement": m, "t": t, "v": v, "stats": stats, "per_sensor_latest": per_sensor,
                "sources": sources, "now": now}

    def predict(self, measurement_key: str, window: dict) -> dict:
        cfg = self.config
        m = window["measurement"]
        fw = FeatureWindow(measurement_key=measurement_key, unit=m.unit, t=window["t"], v=window["v"],
                           completeness=window["stats"].completeness, window_s=window["stats"].window_s,
                           now=_epoch(window["now"]))
        self.baseline.min_points = cfg.analytics.min_points
        return self.baseline.predict(fw, cfg.analytics.prediction_horizon_s).as_dict()

    # -------------------------------------------------------------------------------
    def tick(self, now: datetime | None = None) -> dict:
        cfg = self.config
        now = now or utcnow()
        mono = time.monotonic()
        result: dict = {"generated_at": now.isoformat(), "measurements": {}, "devices": {}}

        with self.db.session() as s:
            latest_any = {r.sensor_id: r for r in TelemetryRepository(s).latest_per_sensor()}

        store_predictions = (cfg.analytics.store_predictions
                             and mono - self._last_pred_store >= self.PREDICTION_STORE_INTERVAL_S)
        predictions_to_store: list[Prediction] = []
        latest_by_key: dict[str, float] = {}

        for m in cfg.measurements:
            w = self.window(m.measurement_key, cfg.analytics.window_seconds, now)
            stats = w["stats"]
            conditions = detect_conditions(m, stats, w["t"], w["v"], w["per_sensor_latest"],
                                           cfg.analytics.min_points)
            prediction = self.predict(m.measurement_key, w)
            if stats.mean is not None:
                latest_by_key[m.measurement_key] = stats.latest

            sensors_view = []
            latest_reading = None
            for sd in cfg.sensors:
                if sd.measurement_key != m.measurement_key:
                    continue
                r = latest_any.get(sd.sensor_id)
                age = (now - r.ts).total_seconds() if r is not None else None
                if r is None:
                    status = "no_data" if sd.enabled else "disabled"
                elif not r.valid:
                    status = "invalid"
                elif age is not None and age > m.stale_after_seconds:
                    status = "stale"
                else:
                    status = "fresh"
                view = {
                    "sensor_id": sd.sensor_id, "display_name": sd.display_name, "enabled": sd.enabled,
                    "model": sd.model, "configured_source": sd.source, "status": status,
                    "value": r.value if r is not None else None,
                    "quality": r.quality if r is not None else None,
                    "source": r.source if r is not None else None,
                    "ts": r.ts.isoformat() if r is not None else None,
                    "age_s": age, "detail": r.detail if r is not None else None,
                }
                sensors_view.append(view)
                if r is not None and (latest_reading is None or r.ts > datetime.fromisoformat(latest_reading["ts"])):
                    latest_reading = view

            if latest_reading is None:
                freshness = "no_data"
            else:
                freshness = latest_reading["status"]
            target = cfg.experiment_profile.targets.get(m.measurement_key)
            result["measurements"][m.measurement_key] = {
                "measurement_key": m.measurement_key, "display_name": m.display_name, "unit": m.unit,
                "precision": m.precision, "stale_after_seconds": m.stale_after_seconds,
                "freshness": freshness, "latest": latest_reading, "sources": w["sources"],
                "stats": stats.as_dict(), "prediction": prediction,
                "conditions": [c.__dict__ for c in conditions], "sensors": sensors_view,
                "limits": {
                    "valid_min": m.valid_min, "valid_max": m.valid_max,
                    "warning_low": m.warning_low, "warning_high": m.warning_high,
                    "critical_low": m.critical_low, "critical_high": m.critical_high,
                    "basis": m.limits_basis,
                },
                "target": target.model_dump() if target else None,
            }
            self._sync_alerts(f"measurement:{m.measurement_key}", conditions, mono)

            if store_predictions and prediction["value"] is not None:
                predictions_to_store.append(Prediction(
                    model_id=prediction["model_id"], model_version=prediction["model_version"],
                    output_key=m.measurement_key,
                    input_window_reference={"start": (now - timedelta(seconds=cfg.analytics.window_seconds)).isoformat(),
                                            "end": now.isoformat(), "points": stats.count},
                    output_json=prediction, confidence=prediction["quality"], validated_model=False,
                    created_at=now))

        for predictor in list(self.extra_predictors):
            try:
                for pr in predictor(latest_by_key) or []:
                    result.setdefault("model_predictions", []).append(pr)
            except Exception as exc:  # a broken model must never stop analytics
                self.events.system("analytics", "model_error", f"Model prediction failed: {exc}",
                                   severity="warning")

        result["devices"] = self._device_status(now)

        if predictions_to_store:
            with self.db.session() as s:
                repo = PredictionRepository(s)
                for p in predictions_to_store:
                    repo.add(p)
            self._last_pred_store = mono

        with self._lock:
            self._snapshot = result
        return result

    def _sync_alerts(self, source: str, conditions, mono: float) -> None:
        present = {c.code: c for c in conditions}
        first_pass = source not in self._sources_initialised
        for code in MEASUREMENT_ALERT_CODES:
            key = (code, source)
            if code in present:
                c = present[code]
                self._condition_seen[key] = mono
                self.alerts.raise_alert(code, source, c.severity, c.message, c.details)
                continue
            seen = self._condition_seen.get(key)
            if seen is not None and mono - seen >= self.ALERT_HOLD_S:
                self.alerts.resolve(code, source)
                self._condition_seen.pop(key, None)
            elif seen is None and first_pass:
                # alerts left open by a previous run whose condition no longer holds
                self.alerts.resolve(code, source)
        self._sources_initialised.add(source)

    def _device_status(self, now: datetime) -> dict:
        cfg = self.config
        out: dict = {}
        with self.db.session() as s:
            repo = DeviceRepository(s)
            for d in cfg.devices:
                row = repo.get(d.device_id)
                last = row.last_seen_at if row else None
                timeout = d.heartbeat_interval_s * 3
                if last is None:
                    status = "never_seen"
                elif (now - last).total_seconds() > timeout:
                    status = "disconnected"
                else:
                    status = "connected"
                if row is not None and row.status != status and status == "disconnected":
                    row.status = status
                    self.events.system("devices", "device_disconnected",
                                       f"Device {d.device_id} disconnected (no data for {timeout:.0f}s)",
                                       severity="warning", session=s)
                    self.alerts.raise_alert("DEVICE_DISCONNECTED", f"device:{d.device_id}", "warning",
                                            f"{d.display_name or d.device_id} has not reported for "
                                            f"{timeout:.0f}s", session=s)
                out[d.device_id] = {
                    "device_id": d.device_id, "display_name": d.display_name or d.device_id,
                    "simulated": d.simulated, "board": d.board, "connection_type": d.connection_type,
                    "status": status, "last_seen_at": last.isoformat() if last else None,
                    "firmware_version": row.firmware_version if row else d.firmware_version,
                    "clock_synced": row.clock_synced if row else None,
                    "reported_mode": row.reported_mode if row else None,
                    "heartbeat": row.heartbeat_json if row else None,
                }
        return out

    @property
    def snapshot(self) -> dict:
        with self._lock:
            return self._snapshot
