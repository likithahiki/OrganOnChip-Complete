# API

Interactive OpenAPI documentation: `http://<host>:8000/docs`. Operator writes need
`Authorization: Bearer <token>` when `OOC_OPERATOR_TOKENS` is set. Device endpoints need `X-Device-Token`
when `OOC_DEVICE_TOKENS` is set. Errors return `{"detail": ...}`. Interlock refusals return
`409 {"detail": {"message", "violations": [...]}}`.

## Health
| Method | Path | Purpose |
|---|---|---|
| GET | /health | backend process only |
| GET | /ready | database, background loops, device and sensor status (503 if not ready) |
| GET | /api/v1/system/status | dashboard overview |

## Device protocol (ESP32 and simulator)

`POST /api/v1/telemetry`
```json
{
  "device_id": "esp32-organ-chip-01", "firmware_version": "0.1.0", "boot_id": "a1b2c3d4",
  "sequence_number": 42, "device_timestamp": "2026-12-18T10:00:00Z",
  "timestamp_status": "synced | unsynchronized | missing",
  "operating_mode": "monitoring", "source": "live | simulated | replay",
  "readings": [{"sensor_id": "sensor-01", "measurement_key": "measurement_01", "value": 1.23,
                "unit": "TBD", "quality": "ok | suspect | invalid | sensor_unavailable | parse_error | out_of_range_electrical | comm_error",
                "detail": null}]
}
```
Response `200 {"status": "accepted" | "duplicate", "stored", "stored_invalid", "rejected": [...], "received_at", "timestamp_status"}`.
`422` means every reading was rejected or the schema is invalid. `404` means the device is unknown.
The idempotency key is `(device_id, boot_id, sequence_number)`. A resent message returns `duplicate`.
Invalid readings are stored as diagnostics (`valid=false`) and are never used as measurements.

`POST /api/v1/devices/{id}/heartbeat`:
`{firmware_version, boot_id, uptime_s, free_heap, rssi_dbm, clock_synced, operating_mode, safe_state_active, actuator_states}`

`GET /api/v1/devices/{id}/commands` returns
`{"commands": [{"command_id", "actuator_id", "command_type": "set|safe_state", "value", "units", "issued_at", "expires_at", "ttl_s", "simulated"}]}`

`POST /api/v1/devices/{id}/commands/{command_id}/ack` with
`{"status": "applied" | "rejected", "applied_value": 25.0, "detail": "..."}`.
`409` means the command was already finished or has expired.

## Telemetry, alerts, analytics
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/devices | connection state |
| GET | /api/v1/telemetry/latest | latest valid reading per measurement, with `stale` |
| GET | /api/v1/telemetry/history | `measurement_key, device_id, sensor_id, start, end, minutes, include_invalid, limit≤20000` |
| GET | /api/v1/alerts | `status=active|open|acknowledged|resolved` |
| POST | /api/v1/alerts/{id}/acknowledge, /resolve | operator |
| GET | /api/v1/analytics/summary | stats, conditions, forecast, model status |
| GET | /api/v1/predictions | stored baseline forecasts |
| GET | /api/v1/events | `q, kind=system|audit, before, limit` |

## Configuration
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/config | active config (no secrets), warnings, blockers, raw YAML |
| POST | /api/v1/config/validate | `{"yaml": "..."}`, validates without applying |
| POST | /api/v1/config/apply | operator; creates a new version |
| POST | /api/v1/config/targets | operator; `{"targets": {"<measurement_key>": {"target", "tolerance"?}}, "note"}`. Changes **existing** targets only, records the basis "set from dashboard by …", cancels open proposals, and clears `approved_by` on non-demo profiles |
| POST | /api/v1/config/profile | operator; `{"profile_id"}` makes one of `profile_presets` the active experiment profile |

Changes made through the API survive a backend restart as long as the YAML file has not been edited since it was
last loaded. If the file is edited, the file wins.
| GET | /api/v1/config/versions | history |

## Control
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/control/status | state, mode, active proposal or command, actuators, blockers |
| GET | /api/v1/control/proposals, /commands | history |
| GET | /api/v1/control/trace | feedback trace, newest first: `feedback` (inputs sent to the decision engine + decision code/reason), `awaiting_approval`, `approval`, `rejected`, `expired`, `blocked`, `command`, `ack`, `verification`, `fault`, `estop`, `reset`. In memory, last 400 entries; repeated identical no-action cycles are collapsed (`count`) |
| POST | /api/v1/control/approval-mode | operator; `{"require_operator_approval": bool}`. Off only when all enabled actuators are simulated; creates an audited config version |
| POST | /api/v1/control/proposals | no body: evaluate rules now. `{"actuator_id", "value", "note"}`: manual command, same interlocks |
| POST | /api/v1/control/approve, /reject | `{"proposal_id", "note"}` |
| POST | /api/v1/control/mode | `{"mode": "simulation|monitoring|manual|supervised_auto"}` |
| POST | /api/v1/control/emergency-stop | cancels proposals and commands, sends safe-state commands |
| POST | /api/v1/control/emergency-stop/reset, /fault/reset | `{"reason"}` |
| GET/POST | /api/v1/simulation/scenario | simulator scenario |

## ML (dataset upload and training)
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/ml/formats | supported and refused extensions |
| POST | /api/v1/ml/datasets | multipart `file`, `name`, `description` → 201; profiling runs in the background |
| GET/DELETE | /api/v1/ml/datasets/{id} | status `processing → ready | failed`, profile |
| POST | /api/v1/ml/train | `TrainingConfig` → 202 job |
| GET | /api/v1/ml/jobs/{id} | progress, log, model_id |
| GET/DELETE | /api/v1/ml/models/{id} | metrics, outputs |
| GET | /api/v1/ml/models/{id}/artifacts/{name} | `confusion_matrix.png, confusion_matrix_normalized.png, embedding.png, feature_importance.png, pred_vs_actual.png, metadata.json, embedding.json` |
| POST | /api/v1/ml/models/{id}/predict | `{"records": [{...}]}` (tabular) |
| POST | /api/v1/ml/models/{id}/predict-file | multipart image / zip / table |
| POST | /api/v1/ml/models/{id}/validation | `{"validated", "notes"}` (at least 10 characters of evidence to mark validated) |

`TrainingConfig`: `dataset_id, model_name, target_column, task (auto|classification|regression|clustering),
algorithm (auto|random_forest|extra_trees|gradient_boosting|logistic_regression|linear_regression|ridge|svm|knn|mlp|kmeans),
feature_columns, exclude_columns, test_size (0.05–0.5), random_seed, class_order, embedding (auto|umap|tsne|pca|none),
max_embedding_points, plot_title, balance_classes, image_size, n_clusters, cv_folds, max_rows`.
