"""Control state machine. Sensing, proposal, approval, actuation and verification
are separate states; illegal transitions raise."""

from __future__ import annotations

from enum import Enum


class ControlState(str, Enum):
    INITIALIZING = "INITIALIZING"
    SIMULATION = "SIMULATION"
    MONITORING = "MONITORING"
    PROPOSAL_PENDING = "PROPOSAL_PENDING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    ACTUATING = "ACTUATING"
    VERIFYING = "VERIFYING"
    FAULT = "FAULT"
    EMERGENCY_STOP = "EMERGENCY_STOP"


S = ControlState
IDLE_STATES = {S.SIMULATION, S.MONITORING}

ALLOWED: dict[ControlState, set[ControlState]] = {
    S.INITIALIZING: {S.SIMULATION, S.MONITORING, S.FAULT, S.EMERGENCY_STOP},
    S.SIMULATION: {S.SIMULATION, S.MONITORING, S.PROPOSAL_PENDING, S.ACTUATING, S.FAULT, S.EMERGENCY_STOP},
    S.MONITORING: {S.SIMULATION, S.MONITORING, S.PROPOSAL_PENDING, S.ACTUATING, S.FAULT, S.EMERGENCY_STOP},
    S.PROPOSAL_PENDING: {S.AWAITING_APPROVAL, S.ACTUATING, S.SIMULATION, S.MONITORING, S.FAULT,
                         S.EMERGENCY_STOP},
    S.AWAITING_APPROVAL: {S.ACTUATING, S.SIMULATION, S.MONITORING, S.FAULT, S.EMERGENCY_STOP},
    S.ACTUATING: {S.VERIFYING, S.SIMULATION, S.MONITORING, S.FAULT, S.EMERGENCY_STOP},
    S.VERIFYING: {S.SIMULATION, S.MONITORING, S.FAULT, S.EMERGENCY_STOP},
    S.FAULT: {S.SIMULATION, S.MONITORING, S.EMERGENCY_STOP},
    S.EMERGENCY_STOP: {S.SIMULATION, S.MONITORING},
}


class InvalidTransition(Exception):
    pass


def check_transition(current: ControlState, new: ControlState) -> None:
    if new not in ALLOWED[current]:
        raise InvalidTransition(f"transition {current.value} -> {new.value} is not allowed")


def idle_state_for_mode(mode: str) -> ControlState:
    return S.SIMULATION if mode == "simulation" else S.MONITORING
