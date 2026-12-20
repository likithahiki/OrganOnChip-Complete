export interface Actuator {
  actuator_id: string;
  display_name: string;
  device_id: string;
  type: string;
  model: string;
  command_units: string;
  current_value: number | null;
  simulated: boolean;
  enabled: boolean;
  hardware_verified: boolean;
  safe_state: number | null;
  safe_state_verified: boolean;
  allowed_min: number | null;
  allowed_max: number | null;
  max_change_per_command: number | null;
  timeout_s: number;
  busy: boolean;
  limits_basis: string;
}

export interface Proposal {
  id: string;
  rule_id: string | null;
  measurement_key: string | null;
  actuator_id: string;
  current_value: number | null;
  proposed_value: number;
  reason: string;
  expected_effect: string;
  uncertainty: string;
  evidence: Record<string, any>;
  rule_or_model_version: string;
  mode: string;
  status: string;
  created_at: string;
  expires_at: string | null;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
}

export interface Command {
  id: string;
  actuator_id: string;
  device_id: string;
  proposal_id: string | null;
  command_type: string;
  value: number | null;
  previous_value: number | null;
  units: string;
  requested_by: string;
  approved_by: string | null;
  simulated: boolean;
  created_at: string;
  sent_at: string | null;
  acknowledged_at: string | null;
  ack_status: string | null;
  applied_value: number | null;
  ack_detail: string | null;
  result: string;
  fault: string | null;
  verification: Record<string, any> | null;
}

export interface ControlStatus {
  mode: string;
  state: string;
  estop: { reason: string; by: string; at: string } | null;
  fault: { reason: string; at: string } | null;
  require_operator_approval: boolean;
  automatic_control_enabled: boolean;
  allowed_modes: string[];
  live_control_blockers: string[];
  active_proposal: Proposal | null;
  active_command: Command | null;
  verify: Record<string, any> | null;
  last_decisions: Record<string, { action: string; reason: string; at: string }>;
  actuators: Actuator[];
  history: { from: string; to: string; reason: string; at: string }[];
  cycle_count?: number;
  last_cycle_at?: string | null;
  loop_interval_s?: number;
  rules?: { rule_id: string; measurement_key: string; actuator_id: string; enabled: boolean; use_prediction: boolean; basis: string }[];
}

export interface TraceInputs {
  measurement_key: string;
  display_name: string;
  unit: string;
  precision: number;
  mean: number | null;
  latest: number | null;
  points: number | null;
  window_s: number;
  completeness: number | null;
  latest_age_s: number | null;
  slope_per_min: number | null;
  target: number | null;
  tolerance: number | null;
  error: number | null;
  forecast: number | null;
  forecast_horizon_s: number | null;
  forecast_model: string | null;
  forecast_quality: number | null;
  forecast_used: boolean;
  actuator_id: string;
  actuator_name: string;
  actuator_value: number | null;
  actuator_units: string;
  seconds_since_last_action: number | null;
}

/** One step of the closed loop as recorded by the backend (GET /api/v1/control/trace). */
export interface TraceEntry {
  id: number;
  kind: "feedback" | "awaiting_approval" | "approval" | "rejected" | "expired" | "blocked" | "command" | "ack"
    | "verification" | "fault" | "estop" | "reset" | string;
  at: string;
  last_at: string;
  count: number;
  text: string;
  rule_id?: string | null;
  proposal_id?: string | null;
  command_id?: string;
  inputs?: TraceInputs;
  output?: { action: string; code: string; reason: string; proposed_value: number | null; step: number | null };
  previous_value?: number | null;
  value?: number | null;
  units?: string;
  actuator_id?: string;
  approved_by?: string | null;
  requested_by?: string;
  command_type?: string;
  simulated?: boolean;
  passed?: boolean;
  error_before?: number | null;
  error_after?: number | null;
  observed_mean?: number | null;
  unit?: string;
  message?: string;
  status?: string;
  applied_value?: number | null;
  actor?: string;
  violations?: string[];
}

export interface ProfileInfo {
  profile_id: string;
  name: string;
  version?: string;
  owner?: string;
  approved_by?: string | null;
  demo_only: boolean;
}

export interface DeviceStatus {
  device_id: string;
  display_name: string;
  simulated: boolean;
  board: string;
  connection_type: string;
  status: string;
  last_seen_at: string | null;
  firmware_version: string;
  clock_synced: boolean | null;
  reported_mode: string | null;
}

export interface SystemStatus {
  system: string;
  version: string;
  config_name: string;
  config_version_id: number;
  demo_only: boolean;
  profile?: ProfileInfo;
  profile_presets?: ProfileInfo[];
  simulation_disclaimer: string | null;
  data_sources: string[];
  database: { ok: boolean; backend: string; telemetry_rows: number };
  auth_enabled: boolean;
  control: ControlStatus;
  devices: Record<string, DeviceStatus>;
  alerts: Record<string, number>;
  analytics_generated_at: string | null;
  server_time: string;
}

export interface SensorView {
  sensor_id: string;
  display_name: string;
  enabled: boolean;
  model: string;
  configured_source: string;
  status: string;
  value: number | null;
  quality: string | null;
  source: string | null;
  ts: string | null;
  age_s: number | null;
  detail: string | null;
}

export interface MeasurementSummary {
  measurement_key: string;
  display_name: string;
  unit: string;
  precision: number;
  stale_after_seconds: number;
  freshness: string;
  latest: SensorView | null;
  sources: string[];
  stats: {
    count: number; mean: number | null; minimum: number | null; maximum: number | null; std: number | null;
    latest: number | null; latest_age_s: number | null; slope_per_min: number | null; completeness: number;
    missing_ratio: number; trend: string; window_s: number;
  };
  prediction: {
    model_id: string; model_version: string; value: number | null; horizon_s: number; quality: number;
    explanation: string; trained: boolean; validated: boolean;
  };
  conditions: { code: string; severity: string; message: string }[];
  sensors: SensorView[];
  limits: Record<string, number | string | null>;
  target: { target: number; tolerance: number; basis: string } | null;
}

export interface AnalyticsSummary {
  generated_at: string | null;
  measurements: Record<string, MeasurementSummary>;
  devices: Record<string, DeviceStatus>;
  model_status: { active_model: string; version: string; trained: boolean; validated: boolean; description: string };
}

export interface Reading {
  id: number;
  sensor_id: string;
  measurement_key: string;
  value: number | null;
  unit: string;
  ts: string;
  quality: string;
  valid: boolean;
  source: string;
  timestamp_status: string;
}

export interface AlertRow {
  id: number;
  severity: string;
  code: string;
  message: string;
  source: string;
  status: string;
  occurrences: number;
  opened_at: string;
  last_seen_at: string;
  acknowledged_by: string | null;
  resolved_at: string | null;
}

export interface EventRow {
  kind: string;
  id: string;
  timestamp: string;
  component: string;
  event_type: string;
  severity: string;
  message: string;
  actor: string | null;
  details: Record<string, any> | null;
}

export interface DatasetRow {
  id: string;
  name: string;
  description: string;
  original_filename: string;
  file_format: string;
  kind: string | null;
  size_bytes: number;
  sha256: string;
  status: string;
  error: string | null;
  profile: any;
  created_by: string;
  created_at: string;
}

export interface JobRow {
  id: string;
  dataset_id: string;
  status: string;
  progress: number;
  message: string;
  log: string;
  config: Record<string, any>;
  model_id: string | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface ModelRow {
  id: string;
  name: string;
  version: number;
  task: string;
  algorithm: string;
  dataset_id: string;
  dataset_kind: string;
  input_features: string[];
  output: any;
  metrics: Record<string, number>;
  created_at: string;
  validated: boolean;
  validated_by: string | null;
  validation_notes: string | null;
  artifacts: string[];
  can_control_actuators: boolean;
}
