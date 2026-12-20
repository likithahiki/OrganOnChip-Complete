"""Actuator drivers.

`DeviceCommandQueueDriver` is the default: commands are stored as `actuator_events`
rows, the ESP32 (or the simulator acting as a virtual ESP32) polls
``GET /api/v1/devices/{id}/commands`` and acknowledges with
``POST /api/v1/devices/{id}/commands/{command_id}/ack``. The same path is used for
simulated and physical devices, so the demo exercises the real interface.

A different transport (e.g. a host-connected pump controller) implements
`ActuatorDriver.dispatch` and reports the acknowledgement through
`ControlService.acknowledge`.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.orm import Session

from app.database.models import ActuatorEvent


class ActuatorDriver(Protocol):
    name: str

    def dispatch(self, session: Session, command: ActuatorEvent) -> None:
        """Hand the command to the transport. Must not block for the acknowledgement."""


class DeviceCommandQueueDriver:
    name = "device-command-queue"

    def dispatch(self, session: Session, command: ActuatorEvent) -> None:
        command.result = "pending"
        session.add(command)


def command_payload(cmd: ActuatorEvent) -> dict:
    """Wire format delivered to the device (see docs/api.md)."""
    ttl = max(0.0, (cmd.expires_at - cmd.created_at).total_seconds())
    return {
        "command_id": cmd.id,
        "actuator_id": cmd.actuator_id,
        "command_type": cmd.command_type,
        "value": cmd.value,
        "units": cmd.units,
        "issued_at": cmd.created_at.isoformat(),
        "expires_at": cmd.expires_at.isoformat(),
        "ttl_s": ttl,
        "simulated": cmd.simulated,
    }
