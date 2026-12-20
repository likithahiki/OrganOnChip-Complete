# Safety and validation

## Defaults
* The demo profile runs in `simulation` mode with simulated actuators only. `demo_only: true` blocks any
  physical actuation.
* The live template starts in `monitoring` mode, and `allowed_modes` contains only simulation and monitoring.
  All actuators are disabled.
* `automatic_control_enabled: false` and `require_operator_approval: true`.

## Software interlocks (every command, including manual override)
Emergency stop active · FAULT active · monitoring mode · physical actuator in simulation mode · actuator
disabled · hardware not verified · safe state not verified · range or step NOT CONFIGURED · value outside the
range · step larger than `max_change_per_command` · current setting unknown · a command already in flight ·
automatic command while `automatic_control_enabled` is false · demo profile.

## Decision guards
No action is taken when data are stale, fewer than `min_points` readings exist, completeness is below
`min_data_quality`, sensors disagree, or a forecast is required but unavailable or of low quality. The
deadband (target tolerance) and `min_interval_s` prevent chasing noise. Each of these raises an alert.

## Faults
Each of these puts the system in FAULT and blocks new actions until an operator resets it with a reason:
an unacknowledged command (timeout), a command rejected by the device, a failed response verification, or a
backend restart during actuation.

## Emergency stop
Cancels pending proposals and commands, sends a `safe_state` command to every actuator with a configured and
verified safe state, and reports any actuator that could not be commanded. **A software E-stop is not a
substitute for a verified hardware emergency stop.** Design the hardware E-stop only once the electrical and
mechanical components are known.

## Firmware
Actuators are in their safe state at boot, after a watchdog reset and after 15 s without backend contact.
The device validates commands again (actuator id, enabled flag, range, expiry) before applying them.

## Trained models
Uploaded-data models are advisory. They are not connected to the decision engine, and their metrics only
describe the uploaded dataset's held-out split. "Validated" is a recorded human statement with evidence,
not a claim made by the software.

## Before any living-tissue experiment
1. Fill in `docs/hardware-matrix.md` with sources.
2. Write real sensor and actuator drivers, then bench-test them with water or a dummy load.
3. Physically verify safe states and the hardware E-stop.
4. The experiment owner supplies and approves targets, tolerances and limits (`approved_by`).
5. Use supervised mode first. Unattended operation needs a separate, independent review.
6. Follow approved institutional procedures and qualified supervision for all cell work. This project
   provides no culture protocols.
