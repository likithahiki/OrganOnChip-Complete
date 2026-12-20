# Implementation report (2026-12-18)

Environment: Windows, Python 3.13.7 (venv), Node 24.16.0, npm 11.13.0, Git 2.56.0.
Not available on this laptop: Docker, PlatformIO/Arduino CLI, k6. No Phase-1 repository was present
(the workspace was empty), so the structure follows master prompt §5.

## Tests actually executed

| Command | Result |
|---|---|
| `python -m app.config.validate ..\config\demo.yaml` | VALID, with demo warnings and physical-control blockers listed |
| `python -m pytest tests -q` (backend) | **53 passed** (unit, API, closed loop, fault injection, dataset formats and security) |
| `npx tsc -b` | exit 0 |
| `npx vitest --run` | **8 passed** |
| `npx vite build` | built (bundle 748 kB, size warning only) |
| `tools/run_e2e.py --port 8030 --dataset data/demo_phenotypes.zip` (real backend + simulator processes, fresh DB) | **16/16 checks passed** |

Clean end-to-end run: drift made dissolved oxygen fall. Analytics raised RAPID_CHANGE and WARNING_LOW,
and the rule proposed "perfusion pump 20 → 24.03 uL/min" (DO mean 56.0 %, 4.0 below the 60 ± 4 demo
target). After operator approval the simulated actuator acknowledged, and verification found the error
within tolerance (+0.088). The actuator-timeout scenario produced a FAULT, and new commands were refused.
The emergency stop and the audit trail worked. The synthetic image dataset (1,509 images, 5 classes) was
profiled and trained: accuracy 0.990, macro-F1 0.930, UMAP embedding. Figures are in `data/e2e_figures/`.

An earlier run scored 15/16 because the demo alert thresholds were wider than the drift. They were
tightened (`warning_low: 56`, `max_rate_per_minute: 2`), and the rate check now needs at least 60 s of
data. That run also showed a FAULT from an "unexpected response", but only because two demo scripts were
driving the same backend at once. The FAULT handling itself was correct.

## Status

**Complete and running:** config schema and validation · ingestion (validation, idempotency, quality,
timestamps) · SQLite storage with Alembic migration · analytics stages A–C · decision engine · interlocks ·
state machine · simulated actuator loop with verification · E-stop · audit and event log · simulator
(8 scenarios, seed, replay) · dashboard (8 pages) · dataset upload and training module · Postman collection ·
docs.

**Partial:** token authentication (no user accounts or roles) · ESP32 firmware (written, **not compiled**,
mock and null drivers only, no serial transport) · Docker files (**not built or run**) · Locust script
(**not run**).

**Blocked on team input:** real sensor/actuator drivers, limits, targets and safe states
(`docs/hardware-matrix.md`) · two-laptop verification · budget currency ("around 5000cha").

## Assumptions (engineering)
SQLite default · HTTP polling transport · React/Vite frontend · pickle-format uploads refused · trained models
are advisory and never drive actuators · image features are hand-crafted (no pretrained network).


## Update: Monitor interface (FluidLife mock)

The dashboard was restyled to match the supplied `organ-on-chip-monitor` mock (colour tokens; Sora / Public Sans /
Space Mono; card layout; closed-loop pipeline; 30-minute stability chart; target steppers; closed-loop switch).
The new **Monitor** page is the start page. All values come from the API.

| Mock element | Implementation |
|---|---|
| Liver / Cardiac / Lung pills with fixed targets | Pills list `profile_presets` from the YAML (`POST /config/profile`). The demo has two placeholder profiles. No tissue values are built in |
| "MCU 120ms" | Time since the device was last heard from (latency is not measured) |
| "AI Loop Active" | Loop status from the control state: active (simulated) / awaiting approval / manual / monitoring / fault / E-stop |
| "Python AI adjusts pump flow automatically" | The switch toggles simulation/supervised_auto ↔ manual. The text states that rules propose changes, approval is required, and the forecast is a baseline model |
| Target steppers + Apply | Targets → `POST /config/targets` (new audited config version). Pump setpoint → manual command through the same interlocks |
| "Recent AI decisions" | Real proposals, their outcome (verified, rejected, blocked…) and the latest "no action" reason |
| Not in the mock, added | SIMULATED labels, approval card, emergency stop, active alerts |

Tests: backend 59 passed, frontend 22 passed, `tsc` and `vite build` OK. Screenshots of the running system
(backend + simulator, headless Edge) are in `data/ui_run_8060`: 1440 px normal operation, 1440 px with a
proposal awaiting approval, and a ~515 px narrow layout where all cards stack into one column.
`tools/ui_screenshot.py` regenerates them. On narrow screens the approval card appears below the
Recent decisions list rather than at the top. The header loop chip still shows "Awaiting approval".
