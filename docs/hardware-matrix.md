# Hardware inventory and configurable component matrix

Every value is **TBD** until the team supplies it with a source (datasheet, calibration record, protocol).
Where each value goes: `config/system.yaml` (backend) and `firmware/esp32/include/hardware_config.h` (device).

| Item | Value | Source / reference | Config field |
|---|---|---|---|
| ESP32 board variant | TBD | | `devices[].board`, `platformio.ini: board` |
| Communication method | TBD (Wi-Fi HTTP implemented; serial not implemented) | | `devices[].connection_type` |
| Measurement 1: name, unit | TBD | | `measurements[]` |
| Sensor 1: make/model | TBD | | `sensors[].model` |
| Sensor 1: interface, address/pin | TBD | | `sensors[].interface/address`, `SENSOR_CHANNELS` |
| Sensor 1: electrical range | TBD | datasheet | `SENSOR_CHANNELS[].electrical_min/max` |
| Sensor 1: validated measurement range | TBD | | `measurements[].valid_min/max` + `limits_basis` |
| Sensor 1: calibration method | TBD | | `sensors[].calibration_reference` |
| Sampling interval | TBD | | `sensors[].sampling_interval_s`, `OOC_SAMPLE_INTERVAL_MS` |
| Fluid-control hardware model | TBD | | `actuators[].model/type` |
| Actuator driver / power interface | TBD (no direct GPIO drive) | electrical review | `actuators[].interface` |
| Command units and allowed range | TBD | | `actuators[].command_units/allowed_min/max` |
| Maximum change per command | TBD | | `actuators[].max_change_per_command` |
| Physically verified safe state | TBD | test record | `actuators[].safe_state`, `safe_state_verified` |
| Hardware emergency stop | TBD (required before living tissue) | | not software-controlled |
| Experiment targets and tolerances | TBD, from the experiment owner | approved protocol | `experiment_profile.targets` |
| Database | SQLite chosen as local default; confirm | | `OOC_DATABASE_URL` |
| Training dataset / prediction target | not supplied; upload via AI Training | | ML module |
| Budget / bill of materials | presentation says "around 5000cha"; currency and BOM unconfirmed | | n/a |

## Calibration record template

| Date | Sensor ID | Reference standard | Points (reference → reading) | Fit | Accepted by | Notes |
|---|---|---|---|---|---|---|
| | | | | | | |
