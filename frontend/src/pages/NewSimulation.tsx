/** New Simulation: edit the four mandatory parameters, validate, save/load presets and start.
 *
 * Defaults, units, hard limits and provenance come from `GET /simulation/defaults`. The local
 * validator (`simulation/validate.ts`) mirrors the backend and gates START; the backend
 * (`POST /simulation/validate` and `/simulation/start`) stays authoritative.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useT } from "../i18n";
import type { TFunction } from "../i18n";
import {
  ApiError,
  getSimulationDefaults,
  listSimulationPresets,
  saveSimulationPreset,
  startSimulation,
  validateSimulation,
} from "../services/api";
import type { SimulationDefaults, SimulationParameterDefaults, SimulationPreset, SimulationRecord } from "../services/api";
import { ALL_FIELDS, PARAMETERS, validateSettings } from "../simulation/validate";
import type { ParameterKey, ParameterSettings, SettingField, ValidatorConfig, Violation } from "../simulation/validate";

export const MAX_PLANNED_DURATION_S = 7 * 24 * 3600;

type FormValues = Record<ParameterKey, Record<SettingField, string>>;
type FeedbackMode = "advisory" | "automatic";

/** Field -> translation key under `fields.`. */
const FIELD_KEYS: Record<SettingField, string> = {
  initial: "fields.initial",
  target: "fields.target",
  min: "fields.min",
  max: "fields.max",
  warning_low: "fields.warnLow",
  warning_high: "fields.warnHigh",
  critical_low: "fields.critLow",
  critical_high: "fields.critHigh",
  significant_change: "fields.significantChange",
};

/** Layout order of the inputs inside a parameter card. */
const FIELD_LAYOUT: SettingField[] = [
  "initial", "target", "min", "max", "warning_low", "warning_high", "critical_low", "critical_high", "significant_change",
];

const SERVER_ERROR_CODES = new Set([
  "invalid_settings", "simulation_active", "preset_name_exists", "invalid_preset_name", "invalid_feedback_mode",
  "invalid_planned_duration", "automatic_requires_simulated_actuators",
]);

function paramValues(src: Partial<Record<string, unknown>> | undefined): Record<SettingField, string> {
  const out = {} as Record<SettingField, string>;
  for (const f of ALL_FIELDS) {
    const v = src?.[f];
    out[f] = typeof v === "number" ? String(v) : "";
  }
  return out;
}

export function formFromDefaults(d: SimulationDefaults): FormValues {
  const out = {} as FormValues;
  for (const p of PARAMETERS) out[p] = paramValues(d.parameters[p] as unknown as Record<string, unknown>);
  return out;
}

/** Text input -> submitted value: empty -> null, finite number -> number, otherwise the raw text
 * (so the validators report `not_a_number` instead of silently dropping it). */
export function parseInput(text: string): number | string | null {
  const s = text.trim();
  if (s === "") return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : s;
}

export function settingsFromForm(form: FormValues): ParameterSettings {
  const out: ParameterSettings = {};
  for (const p of PARAMETERS) {
    const entry: Record<string, unknown> = {};
    for (const f of ALL_FIELDS) entry[f] = parseInput(form[p][f]);
    out[p] = entry;
  }
  return out;
}

export function validatorConfig(d: SimulationDefaults | undefined): ValidatorConfig {
  if (!d || !d.configured) return null;
  const out = {} as Record<ParameterKey, { min: number | null; max: number | null }>;
  for (const p of PARAMETERS) {
    const lim = d.parameters[p]?.limits;
    out[p] = { min: lim?.min ?? null, max: lim?.max ?? null };
  }
  return out;
}

/** Parameter label; oxygen names what is actually modelled (e.g. dissolved oxygen). */
export function parameterLabel(t: TFunction, name: string, d?: SimulationParameterDefaults): string {
  if (name === "oxygen") return t(`simulation.oxygenKind.${d?.oxygen_kind ?? "unknown"}`);
  if ((PARAMETERS as readonly string[]).includes(name)) return t(`parameters.${name}`);
  return name;
}

function labelWithUnit(t: TFunction, name: string, d?: SimulationParameterDefaults): string {
  const label = parameterLabel(t, name, d);
  return d?.unit ? `${label} (${d.unit})` : label;
}

function fieldLabel(t: TFunction, field: string | null | undefined): string {
  if (!field) return "";
  const key = FIELD_KEYS[field as SettingField];
  return key ? t(key) : field;
}

function paramText(v: unknown): string {
  if (Array.isArray(v)) return v.map(String).join(", ");
  if (v === null || v === undefined) return "";
  return String(v);
}

/** Translate one violation code with its params. */
export function describeViolation(t: TFunction, v: Violation, defaults?: SimulationDefaults): string {
  const d = v.parameter ? defaults?.parameters[v.parameter] : undefined;
  const p = v.params ?? {};
  const params = {
    parameter: v.parameter ? parameterLabel(t, v.parameter, d) : t("simulation.form.settingsLabel"),
    field: fieldLabel(t, v.field),
    value: paramText(p.value),
    other: fieldLabel(t, paramText(p.other_field)),
    otherValue: paramText(p.other_value),
    relation: p.relation === "<=" ? "≤" : paramText(p.relation),
    min: paramText(p.min),
    max: paramText(p.max),
    hardMin: paramText(p.hard_min),
    hardMax: paramText(p.hard_max),
    type: paramText(p.type),
    missing: Array.isArray(p.missing_fields) ? p.missing_fields.map((f) => fieldLabel(t, String(f))).join(", ") : "",
    code: v.code,
  };
  const key = `validation.codes.${v.code}`;
  const text = t(key, params);
  return text === key ? t("validation.codes.unknown", params) : text;
}

/** Translate a backend error response; returns violations for 422 invalid settings. */
export function describeServerError(t: TFunction, e: unknown): { message: string; violations?: Violation[] } {
  if (!(e instanceof ApiError) || e.status === 0) return { message: t("simulation.errors.network") };
  const data = e.data ?? {};
  const code = typeof data.code === "string" ? data.code : undefined;
  const raw = (data.params && typeof data.params === "object" ? data.params : {}) as Record<string, unknown>;
  const params: Record<string, string> = {};
  for (const [k, v] of Object.entries(raw)) params[k] = paramText(v);
  if (code === "simulation_active") {
    params.id = paramText(raw.active_display_id ?? raw.active_simulation_id);
  }
  const violations = Array.isArray(data.errors) && data.errors.every((x) => x && typeof x === "object" && "code" in x)
    ? (data.errors as Violation[]) : undefined;
  if (code && SERVER_ERROR_CODES.has(code)) return { message: t(`simulation.errors.${code}`, params), violations };
  return { message: e.message || t("common.error"), violations };
}

function durationError(text: string): boolean {
  const s = text.trim();
  if (s === "") return false;
  const n = Number(s);
  return !Number.isInteger(n) || n <= 0 || n > MAX_PLANNED_DURATION_S;
}

export default function NewSimulationPage({ liveRoute }: { liveRoute?: string }) {
  const t = useT();
  const navigate = useNavigate();
  const [defaults, setDefaults] = useState<SimulationDefaults>();
  const [loadError, setLoadError] = useState(false);
  const [form, setForm] = useState<FormValues>();
  const [feedbackMode, setFeedbackMode] = useState<FeedbackMode>("advisory");
  const [duration, setDuration] = useState("");
  const [presets, setPresets] = useState<SimulationPreset[]>([]);
  const [presetId, setPresetId] = useState("");
  const [presetName, setPresetName] = useState("");
  const [serverResult, setServerResult] = useState<{ valid: boolean; violations: Violation[] }>();
  const [message, setMessage] = useState<{ tone: "ok" | "error"; text: string }>();
  const [busy, setBusy] = useState<"validate" | "preset" | "start" | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [started, setStarted] = useState<SimulationRecord>();

  const loadPresets = useCallback(() => {
    listSimulationPresets().then(setPresets).catch(() => undefined);
  }, []);

  useEffect(() => {
    let live = true;
    getSimulationDefaults()
      .then((d) => {
        if (!live) return;
        setDefaults(d);
        setForm(formFromDefaults(d));
      })
      .catch(() => live && setLoadError(true));
    loadPresets();
    return () => {
      live = false;
    };
  }, [loadPresets]);

  const config = useMemo(() => validatorConfig(defaults), [defaults]);
  const settings = useMemo(() => (form ? settingsFromForm(form) : undefined), [form]);
  const localViolations = useMemo(() => (settings ? validateSettings(settings, config) : []), [settings, config]);
  const badDuration = durationError(duration);

  const edited = () => {
    setServerResult(undefined);
    setMessage(undefined);
  };
  const setField = (p: ParameterKey, f: SettingField, value: string) => {
    edited();
    setForm((cur) => (cur ? { ...cur, [p]: { ...cur[p], [f]: value } } : cur));
  };
  const restore = (p?: ParameterKey) => {
    if (!defaults) return;
    edited();
    const fresh = formFromDefaults(defaults);
    setForm((cur) => (p && cur ? { ...cur, [p]: fresh[p] } : fresh));
  };

  if (loadError) {
    return (<><h1>{t("simulation.newTitle")}</h1><div className="strip danger" role="alert">{t("simulation.form.loadError")}</div></>);
  }
  if (!defaults || !form || !settings) return <div className="empty">{t("common.loading")}</div>;

  const shown = serverResult ? serverResult.violations : localViolations;
  const invalidFields = new Set(shown.map((v) => `${v.parameter}.${v.field}`));
  const generalViolations = shown.filter((v) => !v.parameter || !(PARAMETERS as readonly string[]).includes(v.parameter));
  const anyProvisional = PARAMETERS.some((p) => defaults.parameters[p] && !defaults.parameters[p].validated);
  const canStart = defaults.configured && localViolations.length === 0 && !badDuration && busy === null;

  const runValidate = async () => {
    setBusy("validate");
    setMessage(undefined);
    try {
      const r = await validateSimulation(settings);
      setServerResult({ valid: r.valid, violations: r.errors });
      setMessage({ tone: r.valid ? "ok" : "error", text: t(r.valid ? "simulation.form.serverValid" : "simulation.form.serverInvalid") });
    } catch (e) {
      setMessage({ tone: "error", text: describeServerError(t, e).message });
    } finally {
      setBusy(null);
    }
  };

  const savePreset = async () => {
    const name = presetName.trim();
    if (!name) {
      setMessage({ tone: "error", text: t("simulation.form.presetNameRequired") });
      return;
    }
    setBusy("preset");
    setMessage(undefined);
    try {
      const saved = await saveSimulationPreset(name, settings);
      setMessage({ tone: "ok", text: t("simulation.form.presetSaved", { name: saved.name }) });
      setPresetName("");
      loadPresets();
    } catch (e) {
      const err = describeServerError(t, e);
      if (err.violations) setServerResult({ valid: false, violations: err.violations });
      setMessage({ tone: "error", text: err.message });
    } finally {
      setBusy(null);
    }
  };

  const loadPreset = () => {
    const preset = presets.find((p) => p.id === presetId);
    if (!preset) return;
    edited();
    const next = {} as FormValues;
    for (const p of PARAMETERS) next[p] = paramValues(preset.settings?.[p] ?? undefined);
    setForm(next);
    setMessage({ tone: "ok", text: t("simulation.form.presetLoaded", { name: preset.name }) });
  };

  const start = async () => {
    setConfirming(false);
    setBusy("start");
    setMessage(undefined);
    try {
      const sim = await startSimulation({
        settings,
        feedback_mode: feedbackMode,
        planned_duration_s: duration.trim() ? Number(duration.trim()) : null,
      });
      if (liveRoute) {
        navigate(liveRoute, { state: { simulationId: sim.id, displayId: sim.display_id } });
        return;
      }
      setStarted(sim);
    } catch (e) {
      const err = describeServerError(t, e);
      if (err.violations) setServerResult({ valid: false, violations: err.violations });
      setMessage({ tone: "error", text: err.message });
    } finally {
      setBusy(null);
    }
  };

  if (started) {
    return (
      <>
        <h1>{t("simulation.newTitle")}</h1>
        <div className="strip sim" role="status" data-testid="sim-started">
          {t("simulation.form.started", { id: started.display_id })}
        </div>
      </>
    );
  }

  return (
    <>
      <h1>{t("simulation.newTitle")}</h1>
      <p className="muted">{t("simulation.form.subtitle")}</p>
      {!defaults.configured && <div className="strip danger" role="alert">{t("simulation.form.notConfigured")}</div>}
      {anyProvisional && (
        <div className="strip warn" data-testid="provisional-banner">{t("simulation.form.provisionalBanner")}</div>
      )}

      <div className="panel">
        <div className="card-head">
          <h2>{t("simulation.form.presets")}</h2>
          <button type="button" className="small" onClick={() => restore()} disabled={busy !== null}>
            {t("simulation.form.restoreAll")}
          </button>
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <label className="row small">
            {t("simulation.loadPreset")}
            <select value={presetId} onChange={(e) => setPresetId(e.target.value)} aria-label={t("simulation.loadPreset")}>
              <option value="">{presets.length ? t("simulation.form.selectPreset") : t("simulation.form.noPresets")}</option>
              {presets.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </label>
          <button type="button" onClick={loadPreset} disabled={!presetId || busy !== null}>{t("simulation.loadPreset")}</button>
          <span className="spacer" />
          <label className="row small">
            {t("simulation.presetName")}
            <input value={presetName} maxLength={120} onChange={(e) => setPresetName(e.target.value)}
              aria-label={t("simulation.presetName")} />
          </label>
          <button type="button" onClick={savePreset} disabled={busy !== null || localViolations.length > 0}>
            {t("simulation.savePreset")}
          </button>
        </div>
      </div>

      <div className="grid wide" style={{ marginTop: 12 }}>
        {PARAMETERS.map((p) => {
          const d = defaults.parameters[p];
          const pv = shown.filter((v) => v.parameter === p);
          return (
            <section key={p} className="card stack" aria-label={labelWithUnit(t, p, d)} data-testid={`param-${p}`}>
              <div className="card-head">
                <h2>{labelWithUnit(t, p, d)}</h2>
                <button type="button" className="small" onClick={() => restore(p)} disabled={busy !== null}>
                  {t("simulation.form.restoreParameter")}
                </button>
              </div>
              {d && !d.validated && (
                <div className="col" style={{ gap: 2 }}>
                  <span className="badge amber" data-testid={`provisional-${p}`}>{t("simulation.form.provisional")}</span>
                  <span className="small muted">{t("simulation.form.basis", { basis: d.basis })}</span>
                </div>
              )}
              <div className="small muted">
                {t("simulation.form.unitReadOnly")}: <span className="mono" data-testid={`unit-${p}`}>{d?.unit ?? "—"}</span>
                {" · "}
                {t("simulation.form.hardLimits", {
                  min: d?.limits.min ?? t("simulation.form.notSet"),
                  max: d?.limits.max ?? t("simulation.form.notSet"),
                })}
              </div>
              <div className="sim-fields">
                {FIELD_LAYOUT.map((f) => {
                  const invalid = invalidFields.has(`${p}.${f}`);
                  return (
                    <label key={f} className="sim-field small">
                      <span>{t(FIELD_KEYS[f])}</span>
                      <input inputMode="decimal" value={form[p][f]} aria-invalid={invalid || undefined}
                        className={invalid ? "invalid" : undefined} data-testid={`input-${p}-${f}`}
                        onChange={(e) => setField(p, f, e.target.value)} />
                    </label>
                  );
                })}
              </div>
              {pv.length > 0 && (
                <ul className="violations small error" data-testid={`violations-${p}`}>
                  {pv.map((v, i) => <li key={i}>{describeViolation(t, v, defaults)}</li>)}
                </ul>
              )}
            </section>
          );
        })}
      </div>

      <div className="panel" style={{ marginTop: 12 }}>
        <div className="row">
          <label className="row small">
            {t("simulation.feedbackMode")}
            <select value={feedbackMode} onChange={(e) => setFeedbackMode(e.target.value as FeedbackMode)}
              aria-label={t("simulation.feedbackMode")}>
              <option value="advisory">{t("simulation.advisory")}</option>
              <option value="automatic">{t("simulation.autonomous")}</option>
            </select>
          </label>
          <label className="row small">
            {t("simulation.plannedDuration")}
            <input inputMode="numeric" value={duration} placeholder={t("simulation.form.plannedDurationHint")}
              aria-invalid={badDuration || undefined} aria-label={t("simulation.plannedDuration")}
              onChange={(e) => { edited(); setDuration(e.target.value); }} />
          </label>
          {badDuration && <span className="small error">{t("simulation.form.durationInvalid", { max: MAX_PLANNED_DURATION_S })}</span>}
        </div>
        {generalViolations.length > 0 && (
          <ul className="violations small error">
            {generalViolations.map((v, i) => <li key={i}>{describeViolation(t, v, defaults)}</li>)}
          </ul>
        )}
        <div className="row" style={{ marginTop: 8 }}>
          <button type="button" onClick={runValidate} disabled={busy !== null}>
            {busy === "validate" ? t("simulation.form.validating") : t("simulation.validate")}
          </button>
          <button type="button" className="primary" disabled={!canStart} onClick={() => setConfirming(true)}
            data-testid="start-simulation">
            {busy === "start" ? t("simulation.form.starting") : t("simulation.start")}
          </button>
          {localViolations.length > 0 && (
            <span className="small error" data-testid="local-error-count">
              {t("simulation.form.localErrors", { count: localViolations.length })}
            </span>
          )}
          {message && (
            <span className={`small ${message.tone === "error" ? "error" : ""}`} role={message.tone === "error" ? "alert" : "status"}
              data-testid="sim-message">{message.text}</span>
          )}
        </div>
      </div>

      {confirming && (
        <div className="dialog-backdrop">
          <div className="panel dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-start-title">
            <h2 id="confirm-start-title">{t("simulation.form.confirmTitle")}</h2>
            <p className="small muted">{t("simulation.form.confirmBody")}</p>
            <div className="table-wrap">
              <table className="small">
                <thead>
                  <tr>
                    <th>{t("simulation.form.parameter")}</th>
                    {FIELD_LAYOUT.map((f) => <th key={f}>{t(FIELD_KEYS[f])}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {PARAMETERS.map((p) => (
                    <tr key={p}>
                      <td>{labelWithUnit(t, p, defaults.parameters[p])}</td>
                      {FIELD_LAYOUT.map((f) => <td key={f} className="mono">{paramText(settings[p][f]) || "—"}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <dl className="kv small">
              <dt>{t("simulation.feedbackMode")}</dt>
              <dd>{t(feedbackMode === "automatic" ? "simulation.autonomous" : "simulation.advisory")}</dd>
              <dt>{t("simulation.plannedDuration")}</dt>
              <dd className="mono">{duration.trim() || "—"}</dd>
            </dl>
            {anyProvisional && <div className="strip warn small">{t("simulation.form.provisionalBanner")}</div>}
            <div className="row" style={{ marginTop: 8, justifyContent: "flex-end" }}>
              <button type="button" onClick={() => setConfirming(false)}>{t("common.cancel")}</button>
              <button type="button" className="primary" onClick={start} data-testid="confirm-start">{t("common.confirm")}</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
