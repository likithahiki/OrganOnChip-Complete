# Traceability matrix

Source key: **P** = presentation, **S** = supplied software list, **MP** = master implementation prompt,
**U** = user request in Kiro chat, **EA** = engineering assumption (labelled).

| Requirement | Source | Implementation | Tests |
|---|---|---|---|
| FR-01 Sensor acquisition with id, measurement, value, unit, timestamp, quality, source | P workflow, MP §3 | `ingestion/schemas.py`, `ingestion/service.py`, `database/models.py: Telemetry` | `test_smoke_api.py::test_ingest_store_and_read_back` |
| FR-02 Microcontroller timestamps and transmits | P, S (Arduino/PlatformIO) | `firmware/esp32/src/main.cpp` (not compiled here) | n/a, PlatformIO not installed |
| FR-03 Validation, configured unit conversion, stale/invalid detection | MP §8 | `sensors/normalize.py`, `ingestion/service.py`, `analytics/anomaly.py` | `test_units.py::test_unit_conversion_only_when_configured`, `test_malformed_and_unknown_rejected`, `test_invalid_reading_kept_as_diagnostic` |
| Unsynchronised device clocks never authoritative | MP §7 | `IngestionService._effective_ts` | `test_unsynchronised_clock_uses_server_time` |
| Duplicate messages are idempotent | MP §8 | unique `(device_id, boot_id, sequence_number, sensor_id)` | `test_duplicate_is_idempotent` |
| FR-04 Replaceable analysis module, baseline first | P "AI model analyzes patterns", MP §9 A–C | `ai/interface.py`, `ai/baseline.py`, `analytics/` | `test_window_stats_trend`, `test_spike_and_warning_detection` |
| Stage D trained model only with supplied data | MP §9 D, **U** "upload data set to train the AI" | `ml/` (loaders, profiling, training, plots), `services/ml_service.py`, `api/ml_routes.py`, `frontend/src/pages/Training.tsx` | `test_ml_datasets.py` (formats, images, regression, clustering, security) |
| Upload "any type of dataset" | **U** | 40+ extensions incl. archives and image folders; pickle refused (EA: security) | `test_tabular_formats_profile` (10 formats), `test_numpy_and_hdf5_arrays`, `test_image_*` |
| Confusion matrix and UMAP figures like the attached images | **U** (attached charts) | `ml/plots.py`, `ml/training.py` | `test_tabular_classification_with_reference_style_outputs` |
| Trained models never control hardware | MP §9 | not wired to decision engine; `can_control_actuators: false` | `test_model_validation_requires_notes` |
| FR-05 Decision logic with bounds, rate limits, mode | P "decision logic", MP §10 | `decision/engine.py` | `test_decision_direction_and_clamp`, `test_rate_limit_after_rejection` |
| Low confidence, stale or missing data → no action + alert | MP §9 | `evaluate_rule` guards | `test_stale_data_blocks_control`, `test_decision_requires_quality_and_target` |
| FR-06 Actuator interface; simulation does not energise hardware | MP §3 | `actuators/drivers.py`, simulator, firmware `NullActuatorDriver` | `test_full_cycle_approve_ack_verify` |
| FR-07 Closed-loop verification, ack, timeout, fault | P closed loop, MP §10 | `ControlService._process_*` | `test_full_cycle_approve_ack_verify`, `test_unexpected_response_faults`, `test_actuator_timeout_faults` |
| State machine with listed states | MP §10 | `decision/state_machine.py` | `test_state_machine_rejects_illegal_transition` |
| FR-08 Dashboard pages | MP §12 | `frontend/src/pages/*` | `frontend/src/test/dashboard.test.tsx` |
| Monitor interface in the style of the supplied mock | **U** (organ-on-chip-monitor.html) | `pages/Monitor.tsx`, `monitor/status.ts`, `App.tsx`, `styles.css` | `frontend/src/test/monitor.test.tsx` |
| Tissue presets as configurable profiles, not hard-coded values | **U** mock + MP §2 | `profile_presets`, `POST /config/profile` | `test_config_edits.py::test_profile_preset_switch` |
| Animated simulator page in the style of the sensor-motion mock | **U** (sensor-motion-simulator.html) | `pages/Simulator.tsx`, `sim/ChipStage.tsx`, `sim/model.ts`, `docs/simulator.md` | `frontend/src/test/simulator.test.tsx` |
| Show what the feedback loop sent to the decision engine and what changed | **U** | feedback trace in `ControlService` (`/control/trace`), decision codes in `decision/engine.py` | `test_feedback_trace_records_inputs_decision_and_changes`, `test_trace_collapses_repeated_no_action_cycles` |
| Closed loop without a human step (simulation only) | **U** + MP §10 | `POST /control/approval-mode`, `ConfigManager.set_operator_approval` | `test_auto_approval_closes_the_loop_in_simulation`, `test_auto_approval_refused_for_physical_actuators` |
| Target steppers write audited config versions | **U** mock + MP §11 | `POST /config/targets`, `ConfigManager.set_targets` | `test_set_target_creates_audited_version`, `test_target_change_cancels_pending_proposal` |
| FR-09 Persistence of all record types | MP §11 | `database/models.py`, Alembic `0001` | all API tests |
| FR-10 Modes, E-stop, interlocks, audit | MP §10, §14 | `safety/interlocks.py`, `ControlService.emergency_stop` | `test_emergency_stop_cancels_and_blocks`, `test_manual_command_cannot_bypass_limits`, `test_monitoring_mode_never_actuates`, `test_audit_trail_records_operator_actions` |
| FR-11 Reconfiguration through config, validated | MP §6 | `config/schema.py`, `/config/validate`, `/config/apply`, Config page | `test_config_endpoints`, `test_demo_and_template_configs_valid` |
| No invented limits (limits require a basis) | MP §2 | `MeasurementDef._check_limits`, TBD template | `test_config_endpoints` (no_basis case) |
| FR-12 Reproducibility | MP §17 | README, `docs/setup-checklist.md` | laptop 2 not yet verified |
| Simulator with scenarios and seeds | MP §13 | `simulator/` | `tools/e2e_demo.py` |
| Docker Compose | S | `deployment/` | **not run** (Docker not installed) |
| Postman, load test | S | `postman/collection.json`, `tests/performance/locustfile.py` | not run in this session |
| Authentication for control | MP §14 | `api/deps.py` (bearer / device tokens) | EA: token auth suits the prototype; disabled when no tokens are set |
| SQLite default, swappable | S, MP §11 | `database/base.py`, repositories | EA: chosen because no team preference was given |
| Budget "around 5000cha" | P | recorded as unresolved in `hardware-matrix.md` | n/a |
