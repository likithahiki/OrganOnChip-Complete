"""Telemetry ingestion service."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError

from app.config.schema import SystemConfig
from app.database.base import Database
from app.database.models import Telemetry, utcnow
from app.database.repositories import DeviceRepository, TelemetryRepository
from app.ingestion.schemas import HeartbeatIn, IngestResult, RejectedReading, TelemetryIn
from app.sensors.normalize import UnitMismatch, normalize
from app.services.alerts import AlertService
from app.services.events import EventRecorder


class IngestionError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


class IngestionService:
    DIAGNOSTIC_INTERVAL_S = 60.0

    def __init__(self, db: Database, config_provider, events: EventRecorder, alerts: AlertService,
                 max_clock_skew_s: float = 300.0):
        self.db = db
        self._config = config_provider
        self.events = events
        self.alerts = alerts
        self.max_clock_skew_s = max_clock_skew_s
        self._diag_last: dict[tuple, float] = {}
        self._lock = threading.Lock()
        self.stats = {"messages": 0, "duplicates": 0, "readings": 0, "rejected": 0}

    @property
    def config(self) -> SystemConfig:
        return self._config()

    # -------------------------------------------------------------------------------
    def _effective_ts(self, device_ts: datetime | None, status: str, received: datetime) -> tuple[datetime, str]:
        if device_ts is None:
            return received, "missing" if status == "missing" else status
        if device_ts.tzinfo is None:
            device_ts = device_ts.replace(tzinfo=timezone.utc)
        if status != "synced":
            # Unsynchronised device clocks are never treated as authoritative.
            return received, "unsynchronized"
        if abs((device_ts - received).total_seconds()) > self.max_clock_skew_s:
            return received, "skewed"
        return device_ts, "synced"

    def _diagnostic(self, key: tuple, message: str, details: dict, session) -> None:
        now = time.monotonic()
        with self._lock:
            last = self._diag_last.get(key)
            if last is not None and now - last < self.DIAGNOSTIC_INTERVAL_S:
                return
            self._diag_last[key] = now
        self.events.system("ingestion", "diagnostic", message, severity="warning", details=details,
                           session=session)

    # -------------------------------------------------------------------------------
    def ingest(self, payload: TelemetryIn, received_at: datetime | None = None,
               simulation_id: str | None = None) -> IngestResult:
        """Validate and store one telemetry message.

        ``simulation_id`` is set only by the backend-hosted simulation engine (never taken
        from the wire payload) and links every stored reading to that simulation.
        """
        cfg = self.config
        received = received_at or utcnow()
        device_def = cfg.device(payload.device_id)
        if device_def is None:
            with self.db.session() as s:
                self._diagnostic(("unknown_device", payload.device_id),
                                 f"Telemetry from unknown device '{payload.device_id}' rejected",
                                 {"device_id": payload.device_id}, s)
            raise IngestionError(404, f"unknown device '{payload.device_id}'")
        if device_def.simulated and payload.source == "live":
            raise IngestionError(
                422, "a simulated device cannot submit data labelled 'live'; use source='simulated'"
            )

        ts, ts_status = self._effective_ts(payload.device_timestamp, payload.timestamp_status, received)
        rows: list[Telemetry] = []
        rejected: list[RejectedReading] = []
        stored_invalid = 0

        with self.db.session() as s:
            trepo = TelemetryRepository(s)
            if trepo.message_exists(payload.device_id, payload.boot_id, payload.sequence_number):
                self.stats["duplicates"] += 1
                return IngestResult(status="duplicate", received_at=received, timestamp_status=ts_status)

            for r in payload.readings:
                sensor = cfg.sensor(r.sensor_id)
                reason = None
                if sensor is None:
                    reason = "unknown sensor"
                elif sensor.device_id != payload.device_id:
                    reason = f"sensor belongs to device '{sensor.device_id}'"
                elif not sensor.enabled:
                    reason = "sensor disabled in configuration"
                elif sensor.measurement_key != r.measurement_key:
                    reason = f"sensor is configured for '{sensor.measurement_key}'"
                measurement = cfg.measurement(r.measurement_key) if reason is None else None
                if reason is None and measurement is None:
                    reason = "unknown measurement"
                if reason is None:
                    try:
                        n = normalize(r.value, r.unit, r.quality, measurement)
                    except UnitMismatch as exc:
                        reason = str(exc)
                if reason is not None:
                    rejected.append(RejectedReading(sensor_id=r.sensor_id, reason=reason))
                    self._diagnostic(("rejected", payload.device_id, r.sensor_id, reason),
                                     f"Reading from {payload.device_id}/{r.sensor_id} rejected: {reason}",
                                     {"device_id": payload.device_id, "sensor_id": r.sensor_id,
                                      "reason": reason}, s)
                    continue

                r_ts, r_status = (ts, ts_status)
                if r.device_timestamp is not None:
                    r_ts, r_status = self._effective_ts(r.device_timestamp, payload.timestamp_status, received)
                rows.append(Telemetry(
                    device_id=payload.device_id, sensor_id=r.sensor_id, measurement_key=r.measurement_key,
                    value=n.value, raw_value=r.value, unit=n.unit, raw_unit=r.unit, ts=r_ts,
                    device_timestamp=r.device_timestamp or payload.device_timestamp, received_at=received,
                    timestamp_status=r_status, quality=n.quality, valid=n.valid, source=payload.source,
                    boot_id=payload.boot_id, sequence_number=payload.sequence_number,
                    detail=(r.detail or n.detail), simulation_id=simulation_id,
                ))
                source_key = f"sensor:{r.sensor_id}"
                if n.valid:
                    self.alerts.resolve("SENSOR_FAULT", source_key, session=s)
                else:
                    stored_invalid += 1
                    self._diagnostic(("invalid", r.sensor_id, n.quality),
                                     f"Invalid reading from {r.sensor_id}: {n.quality} ({n.detail})",
                                     {"sensor_id": r.sensor_id, "quality": n.quality, "detail": n.detail,
                                      "raw_value": r.value}, s)
                    if n.quality in ("sensor_unavailable", "parse_error", "comm_error",
                                     "out_of_range_electrical", "invalid"):
                        self.alerts.raise_alert("SENSOR_FAULT", source_key, "warning",
                                                f"{sensor.display_name} reports '{n.quality}'",
                                                {"detail": n.detail}, session=s)

            if ts_status == "skewed":
                self._diagnostic(("skew", payload.device_id),
                                 f"Device {payload.device_id} clock differs from server by more than "
                                 f"{self.max_clock_skew_s:.0f}s; using server receive time",
                                 {"device_id": payload.device_id}, s)

            if not rows:
                result = IngestResult(status="rejected", rejected=rejected, received_at=received,
                                      timestamp_status=ts_status)
            else:
                trepo.add_many(rows)
                self._touch_device(s, payload.device_id, payload.firmware_version, payload.boot_id,
                                   payload.operating_mode, payload.timestamp_status == "synced", received)
                result = IngestResult(status="accepted", stored=len(rows) - stored_invalid,
                                      stored_invalid=stored_invalid, rejected=rejected,
                                      received_at=received, timestamp_status=ts_status)
            try:
                s.flush()
            except IntegrityError:
                s.rollback()
                self.stats["duplicates"] += 1
                return IngestResult(status="duplicate", received_at=received, timestamp_status=ts_status)

        self.stats["messages"] += 1
        self.stats["readings"] += len(rows)
        self.stats["rejected"] += len(rejected)
        return result

    def _touch_device(self, s, device_id, fw, boot_id, mode, synced, now) -> None:
        d = DeviceRepository(s).get(device_id)
        if d is None:
            return
        reconnected = d.status != "connected"
        d.last_seen_at = now
        d.firmware_version = fw
        if d.boot_id is not None and d.boot_id != boot_id:
            self.events.system("devices", "device_reboot", f"Device {device_id} reported a new boot id",
                               details={"old": d.boot_id, "new": boot_id}, session=s)
        d.boot_id = boot_id
        d.reported_mode = mode
        d.clock_synced = synced
        d.status = "connected"
        if reconnected:
            self.events.system("devices", "device_connected", f"Device {device_id} connected",
                               details={"device_id": device_id}, session=s)
            self.alerts.resolve("DEVICE_DISCONNECTED", f"device:{device_id}", session=s)

    def heartbeat(self, device_id: str, hb: HeartbeatIn) -> None:
        if self.config.device(device_id) is None:
            raise IngestionError(404, f"unknown device '{device_id}'")
        now = utcnow()
        with self.db.session() as s:
            self._touch_device(s, device_id, hb.firmware_version, hb.boot_id, hb.operating_mode,
                               hb.clock_synced, now)
            d = DeviceRepository(s).get(device_id)
            if d is not None:
                d.last_heartbeat_at = now
                d.heartbeat_json = hb.model_dump(mode="json")
