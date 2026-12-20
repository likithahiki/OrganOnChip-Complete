# Simulator (virtual ESP32)

`sensor_simulator/simulator.py` acts as the ESP32. It posts telemetry and heartbeats, polls for
actuator commands and acknowledges them, through the same HTTP endpoints the firmware uses. Every
reading it sends is labelled `source: simulated` (or `replay`). The backend refuses `live` data
from a device marked `simulated: true`.

The actuator simulator lives in the same process. A simple first-order plant model (`simulation.effects`
in `config/demo.yaml`) makes measurements respond to actuator changes, so the dashboard can show
the full command → acknowledgement → verification cycle.

```powershell
backend\.venv\Scripts\python -m simulator.sensor_simulator.simulator              # follows the dashboard scenario
backend\.venv\Scripts\python -m simulator.sensor_simulator.simulator --scenario gradual_drift --seed 1
backend\.venv\Scripts\python -m simulator.sensor_simulator.simulator --replay simulator\scenarios\replay_example.csv
```

| Scenario | Behaviour |
|---|---|
| normal | baseline + noise |
| gradual_drift | `drift_per_minute` accumulates (in the demo, dissolved oxygen falls) |
| sudden_spike | 4 s spike of `spike_magnitude` on the first/selected measurement |
| sensor_disconnected | first/selected sensor reports `sensor_unavailable` |
| stale_data | first/selected sensor stops reporting |
| noisy_sensor | 8× noise on the first/selected sensor |
| actuator_timeout | commands are never acknowledged → backend FAULT |
| device_offline | nothing is sent → DEVICE_DISCONNECTED alert |

A fixed `--seed` makes the generated values repeatable. A replay CSV makes the whole run repeatable.
