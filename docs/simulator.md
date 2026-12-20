# Closed-loop simulator page

The **Simulator** tab (next to Monitor) animates the running system. It is a view of real backend data,
not a separate toy model. Every number comes from the API, and every reading is labelled SIMULATED
because it comes from the virtual ESP32.

| Part | What drives it |
|---|---|
| Variable cards (colour per measurement: oxygen cerulean, flow amber, pH violet, temperature rose) | Last 90 s of stored readings (`/telemetry/history`), animated between polls, plus target band and status |
| Fluid particles in the chip | Speed follows the pump's **current setting** within its allowed range. At 0 (e.g. after an E-stop) they stop |
| Packets from the outlet to the decision engine | Sensor feedback reaching the decision engine. Dimmed in open loop (monitoring/manual) |
| Conduit from the engine to the pump | Grey dashes when no change is needed, amber while a proposal waits for approval, green packets while a command travels, red on FAULT or E-stop |
| Green "change" packet with a label (e.g. `+4.32 uL/min`) | A new command in the feedback trace |
| Decision engine label and callout | The latest loop cycle: the inputs it received and the decision it made |
| "Closed loop, step by step" | (1) feedback sent to the decision engine, (2) decision, (3) change made, including approval, device acknowledgement and verification |
| Feedback response chart | Regulated measurement (10 min) against the pump setpoint steps from acknowledged commands |
| Loop history | `/api/v1/control/trace`, grouped into episodes (one proposal and everything that followed it) |

## Controls

* **Disturbance** buttons set the simulator scenario (`/simulation/scenario`): normal, drift, spike, noisy sensor,
  sensor disconnect, pump not responding. Spike, noise and disconnect are applied to the regulated measurement.
* **Operator approval** switch (`POST /api/v1/control/approval-mode`). With approval off, a proposal that passes
  the safety interlocks is sent automatically, so the loop closes without a human step. The backend only allows
  this while every enabled actuator is simulated. The change is a new, audited configuration version.
* **Pause animation** freezes only the drawing. The backend keeps running.

## What "sent to the AI system" means here

Each loop cycle, the control service sends the decision engine:

* the regulated measurement's mean over the observation window, the number of readings and the data quality
* the target and tolerance from the active experiment profile, and the error (mean − target)
* the trend and the baseline forecast (shown for context, used only if a rule sets `use_prediction`)
* the current actuator setting and the time since the last adjustment

The engine returns no action (with a reason code such as `WITHIN_TOLERANCE`, `RATE_LIMITED` or
`STALE_DATA_BLOCKED_CONTROL`) or a proposed setting. The decision engine is a transparent rule plus a
baseline trend forecast. It is not a trained AI model, and models from the AI Training page are not part of the loop.

The trace is kept in memory: the last 400 entries, with identical "no action" cycles collapsed into one row
with a count. It is cleared when the backend restarts. The permanent record is in the proposals, the
actuator commands and the audit log.
