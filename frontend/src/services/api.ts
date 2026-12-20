/** Thin API client using the HttpOnly session cookie set by `POST /auth/login`.
 *
 * Every request sends `credentials: "include"`. The CSRF token returned by login (or by
 * `GET /auth/me` in a new tab) is kept in sessionStorage (per tab, gone when the tab closes)
 * and sent as `X-CSRF-Token` on every non-GET request. A 401 from any authenticated call notifies `onUnauthorized` listeners so
 * the app can return to the login screen.
 */

export class ApiError extends Error {
  status: number;
  violations: string[];
  /** Parsed JSON body of the error response, when there was one. */
  data: Record<string, unknown> | null;
  constructor(status: number, message: string, violations: string[] = [], data: Record<string, unknown> | null = null) {
    super(message);
    this.status = status;
    this.violations = violations;
    this.data = data;
  }
}

export interface Me {
  user_id: string;
  username: string;
  email: string;
  role: "admin" | "member";
  must_change_password: boolean;
  /** Only on `GET /auth/me` for cookie sessions. */
  csrf_token?: string;
}

export interface LoginResponse {
  token_type: string;
  csrf_token: string;
  expires_at: string;
  user: Me;
  must_change_password: boolean;
}

export interface PublicInfo {
  system: string;
  version: string;
  languages: string[];
  default_language: string;
  bootstrap_required: boolean;
  notice: string;
}

export const CSRF_HEADER = "X-CSRF-Token";
const CSRF_KEY = "ooc.csrf";

export function getCsrfToken(): string {
  try {
    return window.sessionStorage.getItem(CSRF_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setCsrfToken(token: string | null): void {
  try {
    if (token) window.sessionStorage.setItem(CSRF_KEY, token);
    else window.sessionStorage.removeItem(CSRF_KEY);
  } catch {
    // Storage unavailable; writes will be refused by the backend until the next sign-in.
  }
}

type Listener = () => void;
const unauthorizedListeners = new Set<Listener>();

/** Subscribe to "session ended" (any 401). Returns an unsubscribe function. */
export function onUnauthorized(listener: Listener): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

function notifyUnauthorized() {
  setCsrfToken(null);
  unauthorizedListeners.forEach((l) => l());
}

function headers(method: string, json: boolean): Record<string, string> {
  const h: Record<string, string> = {};
  if (json) h["Content-Type"] = "application/json";
  if (method !== "GET") {
    const csrf = getCsrfToken();
    if (csrf) h[CSRF_HEADER] = csrf;
  }
  return h;
}

async function handle<T>(r: Response, notify401 = true): Promise<T> {
  if (r.ok) return (await r.json()) as T;
  let message = `${r.status} ${r.statusText}`;
  let violations: string[] = [];
  let data: Record<string, unknown> | null = null;
  try {
    const body = await r.json();
    data = body && typeof body === "object" ? body : null;
    const d = body.detail ?? body;
    if (typeof d === "string") message = d;
    else if (d?.message) {
      message = d.message;
      violations = d.violations ?? [];
    } else if (Array.isArray(d)) message = d.map((e: { msg?: string }) => e.msg).join("; ");
    else if (body.errors) message = body.errors.map((e: { loc: string; msg: string }) => `${e.loc}: ${e.msg}`).join("; ");
  } catch {
    /* not JSON */
  }
  if (r.status === 401 && notify401) notifyUnauthorized();
  throw new ApiError(r.status, message, violations, data);
}

async function send<T>(method: string, path: string, body?: unknown, notify401 = true): Promise<T> {
  const json = body !== undefined;
  const r = await fetch(path, {
    method,
    credentials: "include",
    headers: headers(method, json),
    body: json ? JSON.stringify(body) : undefined,
  });
  return handle<T>(r, notify401);
}

export async function get<T>(path: string, params?: Record<string, string | number | boolean | undefined | null>) {
  const q = new URLSearchParams();
  Object.entries(params ?? {}).forEach(([k, v]) => v !== undefined && v !== null && v !== "" && q.set(k, String(v)));
  const url = q.toString() ? `${path}?${q}` : path;
  return handle<T>(await fetch(url, { credentials: "include", headers: headers("GET", false) }));
}

export async function post<T>(path: string, body?: unknown) {
  return send<T>("POST", path, body);
}

export async function del<T>(path: string) {
  return send<T>("DELETE", path);
}

// ------------------------------------------------------------------ auth
/** Sign in. A 401 here means bad credentials, so it does not fire `onUnauthorized`. */
export async function login(identifier: string, password: string): Promise<LoginResponse> {
  const res = await send<LoginResponse>("POST", "/api/v1/auth/login", { identifier, password }, false);
  setCsrfToken(res.csrf_token);
  return res;
}

/** Revoke the session. The local CSRF token is cleared even if the request fails. */
export async function logout(): Promise<void> {
  try {
    await send("POST", "/api/v1/auth/logout", undefined, false);
  } finally {
    setCsrfToken(null);
  }
}

/** Current user. For cookie sessions the response carries the session's CSRF token, which is
 * stored so a new tab (empty sessionStorage) can still make writes. */
export async function getMe(): Promise<Me> {
  const { csrf_token, ...me } = await get<Me>("/api/v1/auth/me");
  if (csrf_token) setCsrfToken(csrf_token);
  return me;
}

export interface Preferences {
  /** Stored interface language, or null when the user has not chosen one yet. */
  language: string | null;
}

export function getPreferences(): Promise<Preferences> {
  return get<Preferences>("/api/v1/auth/preferences");
}

export function savePreferences(prefs: { language: string }): Promise<Preferences> {
  return send<Preferences>("PUT", "/api/v1/auth/preferences", prefs);
}

export function changePassword(current_password: string, new_password: string): Promise<{ changed: boolean; user: Me }> {
  return post("/api/v1/auth/change-password", { current_password, new_password });
}

export function getPublicInfo(): Promise<PublicInfo> {
  return get<PublicInfo>("/api/v1/public/info");
}

// ------------------------------------------------------------------ simulation
export type OxygenKind = "dissolved_oxygen" | "concentration" | "supply_rate";

/** One parameter's configured defaults from `GET /simulation/defaults`. */
export interface SimulationParameterDefaults {
  measurement_key: string | null;
  unit: string;
  initial: number | null;
  target: number | null;
  min: number | null;
  max: number | null;
  warning_low: number | null;
  warning_high: number | null;
  critical_low: number | null;
  critical_high: number | null;
  significant_change: number | null;
  limits: { min: number | null; max: number | null };
  validated: boolean;
  basis: string;
  oxygen_kind: OxygenKind | null;
  actuator_id: string | null;
}

export interface SimulationDefaults {
  configured: boolean;
  order: string[];
  parameters: Record<string, SimulationParameterDefaults>;
}

export interface SimulationViolation {
  parameter: string | null;
  field: string | null;
  code: string;
  params: Record<string, unknown>;
}

export interface SimulationPreset {
  id: string;
  name: string;
  settings: Record<string, Record<string, number | null>>;
  created_by: string;
  created_at: string | null;
}

export interface SimulationRecord {
  id: string;
  display_id: string;
  owner_id: string;
  owner_username: string | null;
  status: string;
  feedback_mode: "advisory" | "automatic";
  planned_duration_s: number | null;
  started_at: string | null;
  ended_at: string | null;
  termination_reason: string | null;
  final_values: unknown;
  parameters?: Record<string, Record<string, number | string | boolean | null>>;
}

export interface StartSimulationBody {
  settings: unknown;
  planned_duration_s?: number | null;
  feedback_mode?: "advisory" | "automatic";
}

export function getSimulationDefaults(): Promise<SimulationDefaults> {
  return get<SimulationDefaults>("/api/v1/simulation/defaults");
}

/** Authoritative validation; always 200 with the violation list. */
export function validateSimulation(settings: unknown): Promise<{ valid: boolean; errors: SimulationViolation[] }> {
  return post("/api/v1/simulation/validate", { settings });
}

export function listSimulationPresets(): Promise<SimulationPreset[]> {
  return get<SimulationPreset[]>("/api/v1/simulation/presets");
}

export function saveSimulationPreset(name: string, settings: unknown): Promise<SimulationPreset> {
  return post<SimulationPreset>("/api/v1/simulation/presets", { name, settings });
}

/** 201 with the new running simulation; 422 invalid settings; 409 another simulation active. */
export function startSimulation(body: StartSimulationBody): Promise<SimulationRecord> {
  return post<SimulationRecord>("/api/v1/simulation/start", body);
}

export function getActiveSimulation(): Promise<{ active: SimulationRecord | null }> {
  return get("/api/v1/simulation/active");
}

/** One simulation (with its parameter rows) by internal id or display id; 404 when unknown. */
export function getSimulation(id: string): Promise<SimulationRecord> {
  return get<SimulationRecord>(`/api/v1/simulation/${encodeURIComponent(id)}`);
}

/** Simulation summaries, newest first. */
export function listSimulations(params: { limit?: number; status?: string; owner_id?: string; q?: string } = {}):
Promise<SimulationRecord[]> {
  return get<SimulationRecord[]>("/api/v1/simulations", params);
}

export type SeriesLabel = "simulated" | "sensor" | "predicted";

export interface SeriesPoint {
  /** ISO-8601 timestamp. */
  t: string;
  v: number;
}

export interface LabelledSeries {
  label: SeriesLabel;
  total_points?: number;
  downsampled?: boolean;
  points: SeriesPoint[];
}

/** Adjustment or actuator-command marker on a parameter chart. */
export interface SeriesMarker {
  t: string | null;
  kind: "adjustment" | "actuator_command" | string;
  id: string | number;
  origin?: string | null;
  actuator_id?: string | null;
  previous_value?: number | null;
  requested_value?: number | null;
  applied_value?: number | null;
  outcome?: string | null;
  result?: string | null;
  reason?: string | null;
}

export interface ParameterSeries {
  measurement_key: string;
  unit: string | null;
  initial: number | null;
  target: { label?: string; value: number | null; band: { low: number | null; high: number | null } } | null;
  thresholds: {
    warning_low: number | null;
    warning_high: number | null;
    critical_low: number | null;
    critical_high: number | null;
  } | null;
  limits: { min: number | null; max: number | null } | null;
  series: Record<SeriesLabel, LabelledSeries>;
  adjustments: SeriesMarker[];
}

export interface SimulationSeries {
  simulation: { id: string; display_id: string; status: string; started_at: string | null; ended_at: string | null };
  since: string | null;
  max_points: number;
  parameters: Record<string, ParameterSeries>;
}

/** Per-parameter chart history; `since` returns only points/markers at or after that time. */
export function getSimulationSeries(id: string, params: { since?: string | null; max_points?: number } = {}):
Promise<SimulationSeries> {
  return get<SimulationSeries>(`/api/v1/simulation/${encodeURIComponent(id)}/series`, params);
}

/** Trained-model registry entry (subset of `GET /ml/models`). */
export interface MlModelSummary {
  id: string;
  name: string;
  version: number | string;
  validated: boolean;
  enabled?: boolean;
  /** Present once model deployment exists; absent on older backends. */
  deployment_status?: string | null;
}

export function listMlModels(): Promise<MlModelSummary[]> {
  return get<MlModelSummary[]>("/api/v1/ml/models");
}

/** Multipart upload with progress (XHR, because fetch has no upload progress). */
export function upload<T>(path: string, form: FormData, onProgress?: (fraction: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path);
    xhr.withCredentials = true;
    const csrf = getCsrfToken();
    if (csrf) xhr.setRequestHeader(CSRF_HEADER, csrf);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
    xhr.onload = () => {
      let body: any = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as T);
      else {
        if (xhr.status === 401) notifyUnauthorized();
        reject(new ApiError(xhr.status, body?.detail ?? xhr.statusText, [], body));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "network error during upload"));
    xhr.send(form);
  });
}
