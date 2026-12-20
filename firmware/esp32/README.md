# ESP32 firmware

PlatformIO project (Arduino framework). **Not built or flashed in this workspace**: PlatformIO is not
installed here and the board, sensors and actuator drivers are still TBD.

## Status

| Part | State |
|---|---|
| Telemetry format, sequence numbers, boot id, timestamp status | implemented (matches `docs/api.md`) |
| Heartbeat, command polling, acknowledgement | implemented |
| Non-blocking scheduling, watchdog, bounded Wi-Fi backoff | implemented |
| Safe state on boot, watchdog reset, comms loss, `safe_state` command | implemented (software only) |
| Device-side command validation (actuator id, range, expiry, enabled) | implemented |
| Sensor drivers | **mock only**. `UnconfiguredSensorDriver` reports `sensor_unavailable` |
| Actuator drivers | **null driver only**, which energises nothing |
| Serial transport | not implemented; Wi-Fi HTTP is the implemented transport |

## Build

1. Install PlatformIO (VS Code extension or `pip install platformio`).
2. Copy `include/secrets.example.h` to `include/secrets.h` and fill in the Wi-Fi details, backend URL and device token.
   `secrets.h` is git-ignored.
3. Set `board` in `platformio.ini` to the verified board.
4. `pio run -e esp32-mock` to build. `pio run -e esp32-mock -t upload` to flash. `pio device monitor` to watch the serial output.

`esp32-mock` sends mock values labelled `source: simulated`. To use it, register the device in the backend
config with `simulated: true`. `esp32-hardware` uses `UnconfiguredSensorDriver` until real drivers are written.

## Adding a real sensor

1. Record the model, interface, address/pin, electrical range and calibration reference in `hardware_config.h`
   and `config/system.yaml`.
2. Implement a `SensorDriver` subclass. Its `read()` must return a quality status and must never return
   invented values.
3. Instantiate it in `setup()` under `OOC_USE_MOCK_SENSORS == 0`.

## Actuators

Do not connect a pump or valve directly to a GPIO. Write an `ActuatorDriver` for the reviewed driver circuit.
Physically verify `safe_state`, then set `enabled = true` only after the backend config marks the actuator
`hardware_verified: true`. The software emergency stop does not replace a hardware E-stop.

## Troubleshooting

* `HTTP -1`: Wi-Fi is down or the backend URL is unreachable. Check that the laptop firewall allows port 8000.
* `HTTP 401`: the device token does not match `OOC_DEVICE_TOKENS`.
* `HTTP 404 unknown device`: the `OOC_DEVICE_ID` is missing from the backend config.
* `timestamp_status: unsynchronized`: NTP is unreachable. The backend uses its own receive time instead.
