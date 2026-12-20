/** Client-side mirror of `backend/app/simulation/validator.py`.
 *
 * The backend is authoritative; this copy gives instant feedback on the New Simulation page
 * and must stay in step with it: same violation codes, fields, params and order, and the
 * same strict ordering rule (Requirement 10.1):
 *
 *     min <= critical_low < warning_low < target < warning_high < critical_high <= max
 *
 * Pure functions, no I/O.
 */

export const PARAMETERS = ["ph", "temperature", "oxygen", "flow"] as const;
export type ParameterKey = (typeof PARAMETERS)[number];

/** Ordering chain (same as `SIM_PARAM_ORDER` in the backend schema). */
export const ORDER_FIELDS = [
  "min",
  "critical_low",
  "warning_low",
  "target",
  "warning_high",
  "critical_high",
  "max",
] as const;
export const REQUIRED_FIELDS = ["initial", ...ORDER_FIELDS] as const;
export const OPTIONAL_FIELDS = ["significant_change"] as const;
export const ALL_FIELDS = [...REQUIRED_FIELDS, ...OPTIONAL_FIELDS] as const;
export type SettingField = (typeof ALL_FIELDS)[number];

/** Adjacent links of the ordering chain and whether each link is strict. */
export const ORDER_LINKS: readonly [SettingField, SettingField, boolean][] = [
  ["min", "critical_low", false],
  ["critical_low", "warning_low", true],
  ["warning_low", "target", true],
  ["target", "warning_high", true],
  ["warning_high", "critical_high", true],
  ["critical_high", "max", false],
];

export const CONFIG_NOT_AVAILABLE = "config_not_available";
export const PARAMETER_MISSING = "parameter_missing";
export const UNKNOWN_PARAMETER = "unknown_parameter";
export const PARAMETER_NOT_CONFIGURED = "parameter_not_configured";
export const INVALID_PARAMETER_SETTINGS = "invalid_parameter_settings";
export const VALUE_MISSING = "value_missing";
export const NOT_A_NUMBER = "not_a_number";
export const NOT_FINITE = "not_finite";
export const NOT_POSITIVE = "not_positive";
export const ORDER_VIOLATION = "order_violation";
export const INITIAL_OUT_OF_RANGE = "initial_out_of_range";
export const OUTSIDE_HARD_BOUNDS = "outside_hard_bounds";

export const CODES = [
  CONFIG_NOT_AVAILABLE,
  PARAMETER_MISSING,
  UNKNOWN_PARAMETER,
  PARAMETER_NOT_CONFIGURED,
  INVALID_PARAMETER_SETTINGS,
  VALUE_MISSING,
  NOT_A_NUMBER,
  NOT_FINITE,
  NOT_POSITIVE,
  ORDER_VIOLATION,
  INITIAL_OUT_OF_RANGE,
  OUTSIDE_HARD_BOUNDS,
] as const;

/** One violated rule; same shape as the backend `Violation.to_dict()`. */
export interface Violation {
  parameter: string | null;
  field: string | null;
  code: string;
  params: Record<string, unknown>;
}

/** Hard bounds per parameter from the active configuration (`limits` in `/simulation/defaults`). */
export interface HardBounds {
  min: number | null;
  max: number | null;
}
/** `null` means the server has no simulation parameters configured. */
export type ValidatorConfig = Record<ParameterKey, HardBounds> | null;

/** Submitted settings: parameter -> field -> value (numbers, or anything the user typed). */
export type ParameterSettings = Record<string, Record<string, unknown>>;

// ---- pure ordering predicate -----------------------------------------------------

export function isNumber(v: unknown): v is number {
  return typeof v === "number";
}

export function isFiniteNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/** Ordering links that fail; only links with both ends finite numbers are evaluated. */
export function orderViolations(values: Partial<Record<string, unknown>>): [SettingField, SettingField, boolean][] {
  const failed: [SettingField, SettingField, boolean][] = [];
  for (const [loName, hiName, strict] of ORDER_LINKS) {
    const lo = values[loName];
    const hi = values[hiName];
    if (!(isFiniteNumber(lo) && isFiniteNumber(hi))) continue;
    const ok = strict ? lo < hi : lo <= hi;
    if (!ok) failed.push([loName, hiName, strict]);
  }
  return failed;
}

/** True iff every chain value is a finite number and the strict ordering holds. */
export function orderingHolds(values: Partial<Record<string, unknown>>): boolean {
  if (!ORDER_FIELDS.every((n) => isFiniteNumber(values[n]))) return false;
  return orderViolations(values).length === 0;
}

// ---- validator -------------------------------------------------------------------

function asMapping(obj: unknown): Record<string, unknown> | null {
  return obj !== null && typeof obj === "object" && !Array.isArray(obj) ? (obj as Record<string, unknown>) : null;
}

/** Python type name of a JSON value, as the backend reports it in `not_a_number`. */
function pyTypeName(v: unknown): string {
  if (typeof v === "string") return "str";
  if (typeof v === "boolean") return "bool";
  if (Array.isArray(v)) return "list";
  if (v !== null && typeof v === "object") return "dict";
  return typeof v;
}

/** `str(float(v))` for a non-finite number. */
function pyFloatStr(v: number): string {
  if (Number.isNaN(v)) return "nan";
  return v > 0 ? "inf" : "-inf";
}

/** Validate settings against the configured hard bounds; [] when valid. */
export function validateSettings(settings: unknown, config: ValidatorConfig): Violation[] {
  const map = asMapping(settings);
  if (map === null) return [{ parameter: null, field: null, code: INVALID_PARAMETER_SETTINGS, params: {} }];

  const out: Violation[] = [];
  if (config === null) out.push({ parameter: null, field: null, code: CONFIG_NOT_AVAILABLE, params: {} });

  for (const name of PARAMETERS) {
    if (!Object.prototype.hasOwnProperty.call(map, name)) {
      out.push({ parameter: name, field: null, code: PARAMETER_MISSING, params: {} });
      continue;
    }
    out.push(...validateParameter(name, map[name], config ? config[name] ?? null : null));
  }

  const unknown = Object.keys(map).filter((k) => !(PARAMETERS as readonly string[]).includes(k)).sort();
  for (const name of unknown) out.push({ parameter: name, field: null, code: UNKNOWN_PARAMETER, params: {} });
  return out;
}

function validateParameter(name: string, raw: unknown, bounds: HardBounds | null): Violation[] {
  const out: Violation[] = [];
  const hardMin = bounds ? bounds.min : null;
  const hardMax = bounds ? bounds.max : null;
  if (bounds !== null && (hardMin === null || hardMax === null)) {
    const missing = ([["min", hardMin], ["max", hardMax]] as const).filter(([, v]) => v === null).map(([f]) => f);
    out.push({ parameter: name, field: null, code: PARAMETER_NOT_CONFIGURED, params: { missing_fields: missing } });
  }

  const valuesMap = asMapping(raw);
  if (valuesMap === null) {
    out.push({ parameter: name, field: null, code: INVALID_PARAMETER_SETTINGS, params: {} });
    return out;
  }

  const values: Partial<Record<SettingField, number>> = {};
  for (const f of ALL_FIELDS) {
    const v = valuesMap[f];
    if (v === undefined || v === null) {
      if ((REQUIRED_FIELDS as readonly string[]).includes(f)) {
        out.push({ parameter: name, field: f, code: VALUE_MISSING, params: {} });
      }
      continue;
    }
    if (!isNumber(v)) {
      out.push({ parameter: name, field: f, code: NOT_A_NUMBER, params: { type: pyTypeName(v) } });
      continue;
    }
    if (!Number.isFinite(v)) {
      out.push({ parameter: name, field: f, code: NOT_FINITE, params: { value: pyFloatStr(v) } });
      continue;
    }
    values[f] = v;
  }

  const sig = values.significant_change;
  if (sig !== undefined && sig <= 0) {
    out.push({ parameter: name, field: "significant_change", code: NOT_POSITIVE, params: { value: sig } });
  }

  for (const [loName, hiName, strict] of orderViolations(values)) {
    out.push({
      parameter: name,
      field: loName,
      code: ORDER_VIOLATION,
      params: { value: values[loName], other_field: hiName, other_value: values[hiName], relation: strict ? "<" : "<=" },
    });
  }

  const { initial, min: lo, max: hi } = values;
  if (initial !== undefined && lo !== undefined && hi !== undefined && !(lo <= initial && initial <= hi)) {
    out.push({ parameter: name, field: "initial", code: INITIAL_OUT_OF_RANGE, params: { value: initial, min: lo, max: hi } });
  }

  if (hardMin !== null && hardMax !== null) {
    for (const f of ["min", "max"] as const) {
      const v = values[f];
      if (v !== undefined && !(hardMin <= v && v <= hardMax)) {
        out.push({
          parameter: name,
          field: f,
          code: OUTSIDE_HARD_BOUNDS,
          params: { value: v, hard_min: hardMin, hard_max: hardMax },
        });
      }
    }
  }
  return out;
}
