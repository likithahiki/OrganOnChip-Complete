"""Wire schemas shared by the ESP32 firmware, the simulator and the backend.

See docs/api.md for the full protocol description.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.config.schema import IdStr

Quality = Literal[
    "ok",
    "suspect",
    "invalid",
    "sensor_unavailable",
    "parse_error",
    "out_of_range_electrical",
    "comm_error",
]


class ReadingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sensor_id: IdStr
    measurement_key: IdStr
    value: float | None = None
    unit: str = Field(min_length=1, max_length=32)
    quality: Quality = "ok"
    device_timestamp: datetime | None = None
    detail: str | None = Field(None, max_length=256)


class TelemetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: IdStr
    firmware_version: str = Field(min_length=1, max_length=64)
    boot_id: str = Field("0", min_length=1, max_length=64)
    sequence_number: int = Field(ge=0, le=2**31 - 1)
    device_timestamp: datetime | None = None
    timestamp_status: Literal["synced", "unsynchronized", "missing"] = "missing"
    operating_mode: str = Field(min_length=1, max_length=32)
    source: Literal["live", "simulated", "replay"]
    readings: list[ReadingIn] = Field(min_length=1, max_length=256)


class RejectedReading(BaseModel):
    sensor_id: str
    reason: str


class IngestResult(BaseModel):
    status: Literal["accepted", "duplicate", "rejected"]
    stored: int = 0
    stored_invalid: int = 0
    rejected: list[RejectedReading] = Field(default_factory=list)
    received_at: datetime
    timestamp_status: str


class HeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    firmware_version: str = Field(min_length=1, max_length=64)
    boot_id: str = Field("0", min_length=1, max_length=64)
    uptime_s: float | None = Field(None, ge=0)
    free_heap: int | None = Field(None, ge=0)
    rssi_dbm: float | None = None
    clock_synced: bool = False
    operating_mode: str = Field(min_length=1, max_length=32)
    safe_state_active: bool = False
    actuator_states: dict[str, float | None] = Field(default_factory=dict)
    detail: str | None = Field(None, max_length=256)


class CommandAckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["applied", "rejected"]
    applied_value: float | None = None
    detail: str | None = Field(None, max_length=256)
