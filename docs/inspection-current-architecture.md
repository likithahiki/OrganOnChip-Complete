# Current Architecture Inspection (Task 1.1)

Spec: `ooc-platform-enhancement`. This document records the state of `phase1-repo` before the
platform enhancement and maps each planned feature onto existing code. Documentation only; no
code was changed.

## 1. Backend routes

Entry point `backend/app/main.py`: `create_app()` builds the FastAPI app, adds CORS and a
correlation-id middleware, and mounts three routers:

- `router` — health/ready and the SPA catch-all that serves `frontend/dist`.
- `api` (`/api/v1/...`, `backend/app/api/routes.py`).
- `ml` (`/api/v1/ml/...`, `backend/app/api/ml_routes.py`).

A lifespan context creates and starts the `Container` (`backend/app/container.py`).

`routes.py` endpoint groups:

- health / ready, system status
- devices
- telemetry: ingest, latest, history
- config: get, validate, apply, targets, profile, versions
- alerts
- analytics summary
- predictions
- control: status, proposals, approve, reject, manual, emergency-stop, mode, trace,
  approval-mode, commands (device poll/ack)
- events search
- simulation scenario get/set (read by the external simulator)

`ml_routes.py`: datasets, train, jobs, models, model validation, predict.

Auth (`backend/app/api/deps.py`, `backend/app/config/settings.py`): token strings parsed from
`OOC_OPERATOR_TOKENS` / `OOC_DEVICE_TOKENS`. `require_operator` / `require_reader` return an
operator name, or `local-dev` when no tokens are configured. `require_device` checks the
`X-Device-Token` header. There is no user, session or role concept.

## 2. Database models and migration 0001

`backend/app/database/base.py`: SQLAlchemy engine; SQLite in WAL mode with `foreign_keys=ON`;
Alembic `upgrade()` helper run by the container at startup when `auto_migrate` is set.

`backend/app/database/models.py` defines a `UTCDateTime` type and these tables:

devices, sensor_definitions, telemetry, config_versions, experiment_profiles, predictions,
control_proposals, actuator_events, alerts, audit_events, system_events, runtime_state,
datasets, training_jobs, ml_models.

`backend/app/database/repositories.py` holds the query helpers.

Migrations: a single revision `backend/migrations/versions/0001_initial_schema.py` creates all
tables above. No table carries a `simulation_id` or user foreign key.

## 3. Decision, safety and control modules

- `backend/app/decision/engine.py`: `evaluate_rule` (rule → proposal) and `verify_response`
  (did the reading move after a command).
- `backend/app/decision/state_machine.py`: `ControlState` enum and `check_transition`.
- `backend/app/safety/interlocks.py`: `check_command`, `check_safe_state_command`.
- `backend/app/actuators/drivers.py`: actuator driver abstractions.
- `backend/app/services/control_service.py`: orchestrates sense → propose → approve →
  dispatch → verify; keeps an in-memory trace; persists `ControlProposal` and `ActuatorEvent`;
  owns emergency-stop and fault handling; exposes command poll/acknowledge used by devices.
- `backend/app/services/alerts.py`, `services/events.py` (`EventRecorder.system(...)` /
  `.audit(...)` writing `system_events` / `audit_events` plus structured logs).

The container runs two daemon loop threads: `analytics.tick` and `control.tick`.

## 4. ML training module

- `backend/app/ml/training.py`: scikit-learn pipeline producing classification, regression and
  clustering metrics and artifacts.
- `backend/app/ml/loaders.py`, `profiling.py`, `plots.py`, `images.py`, `storage.py`: dataset
  loading, profiling, plots and artifact storage.
- `backend/app/services/ml_service.py`: upload, background training jobs, model registry rows in
  `ml_models`, validation flag, predict.
- `backend/app/ai/baseline.py`, `ai/interface.py`: baseline predictor used by analytics.

There is no deployment status, rollback, candidate-vs-active comparison or forecasting.

## 5. Simulator plant

`simulator/sensor_simulator/simulator.py` is a standalone process acting as a virtual ESP32.
`Plant` models each measurement as baseline + drift + first-order response to actuator effects.
The process reads the dashboard-selected scenario from `GET /api/v1/simulation/scenario`, posts
telemetry, sends heartbeats, and polls and acknowledges commands over the same HTTP API as the
firmware. `tools/launch.py` starts it as a subprocess unless `--no-sim` is passed.

## 6. Frontend pages and routing

React 19 + React Router 7 + Recharts; Vitest for tests.

- `frontend/src/App.tsx`: fixed `NAV` array and routes for Monitor, Simulator, Overview,
  Sensors, Trends, Analytics, Training, Control, Config, Events.
- Simulator page uses the animated `sim/ChipStage.tsx` and `sim/model.ts`.
- `services/api.ts`: thin fetch client; stores an operator token in `localStorage` and sends it
  as a bearer header.
- `state/SystemContext.tsx`: polls `/api/v1/system/status`.
- Tests in `frontend/src/test`.
- No login, no i18n; all visible text is hard-coded English.

## 7. Config schema

- `backend/app/config/schema.py`: Pydantic `SystemConfig` with measurements, sensors,
  actuators, control rules, experiment profile and a `simulation` section (plant
  `measurements` and `effects`).
- `config/loader.py`, `config/validate.py`: load and validate YAML config.
- `services/config_manager.py`: versioned, audited config changes stored in `config_versions`.

Missing for the enhancement: a `simulation_parameters` block and per-actuator
`safe_state_policy`.

## 8. Launcher and tools

- `start.cmd` → `tools/launch.py`: ensures venv and packages, builds the dashboard if stale,
  validates config, starts uvicorn, waits for `/health`, starts the simulator subprocess
  (skipped with `--no-sim`), writes `data/logs/running.json`, opens a browser. Detects an
  already-running instance via `GET /api/v1/system/status` containing `Organ-on-Chip`.
- `tools/check_site.py`: loads the site like a browser and checks bundles, fonts and live
  readings. No authentication.
- `tools/package_zips.py`: builds `backend.zip` and `frontend.zip` into `../dist`, excluding
  `.kiro`, `.venv`, `node_modules`, `data`, etc.

## 9. Feature → code mapping

| Feature | Planned new module | Extends / reuses existing module | Approach | Impact on code, tests, APIs, start.cmd |
| --- | --- | --- | --- | --- |
| Auth, roles, sessions, login history | `services/auth_service.py`, `auth/policy.py`, `api/auth_routes.py`, `app/cli.py` | replaces `api/deps.py` dependencies; extends `main.py` middleware, `config/settings.py`, `container.py` (env bootstrap) | new + replace | All `/api/v1` routes except a public set require a session; existing tests need a session fixture; actor changes from `local-dev` to username; `OOC_OPERATOR_TOKENS` ignored with warning; device tokens unchanged; new tables users, user_preferences, sessions, auth_events; launcher offers admin bootstrap |
| i18n (en/te/hi) | `frontend/src/i18n/` (provider, `useT`, locale JSON) | every page; `main.tsx` font imports; `user_preferences` | new + extend | All JSX strings move to keys; new `@fontsource` deps; key-parity and raw-text scan tests |
| New Simulation config + validation | `services/simulation_service.py`, `simulation/validator.py`, `api/simulation_routes.py`, `pages/NewSimulation.tsx` | `config/schema.py` (`simulation_parameters`, `safe_state_policy`) | new + extend | New `/simulation*` endpoints; new tables simulations, simulation_parameters, presets; existing scenario endpoint kept for external sim |
| Backend-hosted simulation engine | `simulation/engine.py` | reuses `simulator.Plant` unchanged, `IngestionService.ingest`, `ControlService` poll/ack; extends `container.py` loop | new + reuse | `start.cmd` no longer starts the external simulator by default; `--external-sim` keeps it available |
| Live monitoring, adjustments, pause/resume/stop, e-stop | `pages/LiveMonitoring.tsx` | extends `control_service.py`, `simulation_service.py`; reuses `emergency_stop` | new + extend | New adjustment endpoints (428 confirmation gate); new table parameter_adjustments |
| AI transparency, comparison, deploy/rollback, forecasting | `services/model_registry.py`, `ml/comparison.py`, `ml/forecasting.py`, `api/model_routes.py`, `pages/AiModel.tsx` | reuses `ml/training.py`; extends `ml_models`, `predictions` | new + extend | New model endpoints; new table ai_evaluations; added columns on ml_models and predictions; Training page folded into AI Model page |
| Closed loop + safety authority | `SafetySupervisor` (on `check_command`) | extends `decision/engine.py` (classify, graded levels, deadband), `control_service.py` (retry/verify, safe-state policy); reuses `interlocks.py`, `state_machine.py` | extend | Control tests updated for graded decisions; emergency stop path calls no AI/decision code |
| Persistent event log + history + export | `services/event_log.py`, `pages/EventHistory.tsx` | extends `EventRecorder` to mirror into `event_logs` | new + extend | New `/event-log` and CSV export endpoints; new append-only table with UPDATE/DELETE triggers |
| Simplified navigation | — | replaces `App.tsx` NAV and routing | replace | Login gate, 7 entries, old routes redirect; navigation tests updated |
| DB + migration | `migrations/versions/0002_platform_enhancement.py` | `database/models.py` | new | All new tables plus nullable `simulation_id` etc. on existing tables; existing rows preserved |
| Launcher / tools / tests | — | extends `tools/launch.py` (host engine, `/health` detection, bootstrap offer, DB backup), `tools/check_site.py` (login); keeps `tools/package_zips.py` | extend | `start.cmd` flags change (`--external-sim`); site check signs in |

## 10. Verification notes

Spot-checked against the code with grep (no tests run):

| Claim | Evidence | Result |
| --- | --- | --- |
| Routers `router`, `api`, `ml` mounted | `main.py` `app.include_router(...)` ×3 | confirmed |
| Correlation-id middleware | `main.py:70` `@app.middleware("http")` `correlation` (function middleware, not `add_middleware`) | confirmed |
| CORS | `main.py:67` `CORSMiddleware`, `allow_credentials=False` | confirmed; must change to allow cookies if cross-origin |
| Emergency stop, approval-mode routes | `routes.py` `/control/emergency-stop`, `/control/emergency-stop/reset`, `/control/approval-mode` | confirmed; `/reset` route not listed in design.md |
| Scenario get/set | `routes.py` `GET`/`POST /simulation/scenario` | confirmed |
| `local-dev` fallback, `require_operator/reader/device` | `api/deps.py` | confirmed (also `auth_enabled`, `get_container`) |
| 15 tables in models.py | `__tablename__` list matches section 2 exactly | confirmed |
| Single migration `0001_initial_schema.py` | `backend/migrations/versions/` | confirmed |
| `Plant` in `simulator/sensor_simulator/simulator.py` | `class Plant`, plus `class Simulator` | confirmed |
| `evaluate_rule`, `verify_response` | `decision/engine.py` (also a `Decision` class) | confirmed |
| `ControlState`, `check_transition` | `decision/state_machine.py` (also `InvalidTransition`, `idle_state_for_mode`) | confirmed |
| `check_command`, `check_safe_state_command` | `safety/interlocks.py` | confirmed |
| Loops `analytics.tick`, `control.tick`; `auto_migrate` | `container.py` `_spawn(...)` | confirmed |
| App routes | `App.tsx` routes `/`, `/simulator`, `/overview`, `/sensors`, `/trends`, `/analytics`, `/training`, `/control`, `/config`, `/events`; `const NAV` at line 23 | confirmed |
| `start.cmd` → `tools/launch.py %*` | `start.cmd` | confirmed |
| Launcher flags | `launch.py` argparse: `--port`, `--lan`, `--no-sim`, `--no-browser`, `--rebuild`, `--config` | confirmed; `--external-sim` does not exist yet (planned) |
| Instance detection, `/health`, `running.json` | `launch.py:130` `"Organ-on-Chip" in r.text`, `:179` `/health`, `:315` `running.json` | confirmed |

Discrepancies with design.md: none that are wrong. Omissions: design.md does not list
`POST /control/emergency-stop/reset`; the correlation-id middleware is a function middleware;
CORS currently has `allow_credentials=False`, which matters for the planned cookie sessions.
