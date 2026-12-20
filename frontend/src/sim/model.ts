/** Pure helpers for the animated simulator page: colours, chip geometry, loop status and
 *  grouping of the backend's feedback trace. No values are invented here. */
import type { Command, ControlStatus, TraceEntry } from "../types";

// ---- colours -----------------------------------------------------------------------------
export interface SimColor { main: string; container: string; on: string }

const NAMED: [RegExp, SimColor][] = [
  [/oxygen|\bo2\b|dissolved/i, { main: "#0284C7", container: "#E0F2FE", on: "#075985" }],   // cerulean
  [/flow/i, { main: "#D97706", container: "#FEF3C7", on: "#78350F" }],                      // amber
  [/(^|[_\s])ph($|[_\s])/i, { main: "#7C3AED", container: "#EDE9FE", on: "#4C1D95" }],      // violet
  [/temp/i, { main: "#E11D48", container: "#FFE4E6", on: "#881337" }],                      // rose
  [/glucose|nutrient|lactate|metabol/i, { main: "#15803D", container: "#DCFCE7", on: "#14532D" }],
  [/pressure/i, { main: "#0D9488", container: "#CCFBF1", on: "#134E4A" }],
];
const FALLBACK: SimColor[] = [
  { main: "#0D9488", container: "#CCFBF1", on: "#134E4A" },
  { main: "#4F46E5", container: "#E0E7FF", on: "#312E81" },
  { main: "#475569", container: "#E2E8F0", on: "#1E293B" },
];
export const LOOP = { command: "#16A34A", engine: "#0F5238", warning: "#D97706", error: "#DC2626", idle: "#94A3B8" };

export function simColor(key: string, name = "", index = 0): SimColor {
  const s = `${key} ${name}`;
  for (const [re, c] of NAMED) if (re.test(s)) return c;
  return FALLBACK[index % FALLBACK.length];
}

// ---- chip geometry (viewBox 0 0 920 340) ---------------------------------------------------
export type ChannelKind = "upper" | "lower" | "membrane" | "main";
interface Pt { x: number; y: number }

export function channelFor(key: string, index: number): ChannelKind {
  if (/flow/i.test(key)) return "main";
  if (/oxygen|o2/i.test(key)) return "upper";
  if (/(^|_)ph($|_)/i.test(key)) return "membrane";
  if (/temp|glucose|nutrient/i.test(key)) return "lower";
  return (["upper", "lower", "membrane", "main"] as ChannelKind[])[index % 4];
}

function bez(p0: Pt, p1: Pt, p2: Pt, p3: Pt, k: number): Pt {
  const u = 1 - k;
  return {
    x: u * u * u * p0.x + 3 * u * u * k * p1.x + 3 * u * k * k * p2.x + k * k * k * p3.x,
    y: u * u * u * p0.y + 3 * u * u * k * p1.y + 3 * u * k * k * p2.y + k * k * k * p3.y,
  };
}
const lerp = (a: Pt, b: Pt, k: number): Pt => ({ x: a.x + (b.x - a.x) * k, y: a.y + (b.y - a.y) * k });

const UPPER_IN: [Pt, Pt, Pt, Pt] = [{ x: 156, y: 168 }, { x: 215, y: 168 }, { x: 245, y: 128 }, { x: 304, y: 126 }];
const LOWER_IN: [Pt, Pt, Pt, Pt] = [{ x: 156, y: 202 }, { x: 215, y: 205 }, { x: 250, y: 175 }, { x: 326, y: 154 }];
const UPPER_OUT: [Pt, Pt, Pt, Pt] = [{ x: 638, y: 118 }, { x: 682, y: 118 }, { x: 705, y: 112 }, { x: 758, y: 122 }];
const LOWER_OUT: [Pt, Pt, Pt, Pt] = [{ x: 638, y: 154 }, { x: 688, y: 162 }, { x: 718, y: 168 }, { x: 766, y: 154 }];

/** Position of a fluid particle at fraction t (0..1) of its channel. */
export function channelPoint(kind: ChannelKind, t: number): Pt {
  const inlet = kind === "upper" || kind === "main" ? UPPER_IN : LOWER_IN;
  const outlet = kind === "upper" || kind === "main" ? UPPER_OUT : LOWER_OUT;
  const chip: [Pt, Pt] = kind === "upper" || kind === "main" ? [{ x: 326, y: 146 }, { x: 610, y: 114 }]
    : kind === "lower" ? [{ x: 348, y: 180 }, { x: 600, y: 150 }] : [{ x: 348, y: 168 }, { x: 600, y: 138 }];
  if (t < 0.34) return bez(...inlet, t / 0.34);
  if (t < 0.76) return lerp(chip[0], chip[1], (t - 0.34) / 0.42);
  return bez(...outlet, (t - 0.76) / 0.24);
}

/** Sensor feedback from the outlet down to the decision engine. */
export function returnPoint(t: number): Pt {
  return lerp({ x: 625, y: 182 }, { x: 625, y: 262 }, t);
}

/** Command path from the decision engine back to the pump. */
export const FORWARD_PATH = "M 600 288 L 115 288 L 115 232";
export function forwardPoint(t: number): Pt {
  const a = 485, b = 56, d = t * (a + b);
  return d <= a ? { x: 600 - d, y: 288 } : { x: 115, y: 288 - (d - a) };
}

/** Particle speed factor from the pump setting within its configured range (0 = stopped). */
export function pumpSpeed(value: number | null | undefined, min: number | null, max: number | null): number {
  if (value === null || value === undefined) return 0;
  if (min === null || max === null || !(max > min)) return 1;
  if (value <= min) return 0;
  return 2.5 * Math.min(1, (value - min) / (max - min));
}

// ---- loop status ---------------------------------------------------------------------------
export type Tone = "success" | "warning" | "error" | "neutral";
export type ForwardMode = "idle" | "waiting" | "command" | "verifying" | "open" | "fault";

export function forwardMode(c: ControlStatus): ForwardMode {
  if (c.estop || c.state === "FAULT") return "fault";
  if (c.mode === "monitoring" || c.mode === "manual") return c.state === "ACTUATING" ? "command" : "open";
  if (c.state === "AWAITING_APPROVAL" || c.state === "PROPOSAL_PENDING") return "waiting";
  if (c.state === "ACTUATING") return "command";
  if (c.state === "VERIFYING") return "verifying";
  return "idle";
}

const CODE_TEXT: Record<string, [string, Tone, string]> = {
  WITHIN_TOLERANCE: ["WITHIN TOLERANCE", "success", "No change needed: within tolerance"],
  PROPOSE: ["CHANGE PROPOSED", "warning", "Change proposed"],
  RATE_LIMITED: ["WAITING · RATE LIMIT", "neutral", "Waiting: minimum time between adjustments"],
  STALE_DATA_BLOCKED_CONTROL: ["PAUSED · STALE DATA", "warning", "Paused: input data are stale"],
  INSUFFICIENT_DATA: ["COLLECTING DATA", "neutral", "Paused: not enough fresh readings"],
  LOW_DATA_QUALITY: ["PAUSED · DATA QUALITY", "warning", "Paused: data quality too low"],
  SENSOR_DISAGREEMENT_BLOCKED_CONTROL: ["PAUSED · SENSORS DISAGREE", "warning", "Paused: sensors disagree"],
  ACTUATOR_AT_LIMIT: ["PUMP AT LIMIT", "warning", "No change possible: pump at its limit"],
  ACTUATOR_STATE_UNKNOWN: ["PUMP STATE UNKNOWN", "warning", "Paused: pump setting unknown"],
  PREDICTION_UNAVAILABLE: ["NO FORECAST", "warning", "Paused: forecast unavailable"],
  LOW_PREDICTION_QUALITY: ["FORECAST TOO WEAK", "warning", "Paused: forecast quality too low"],
  NO_TARGET: ["NO TARGET SET", "neutral", "No target configured"],
  LIMITS_NOT_CONFIGURED: ["LIMITS NOT SET", "warning", "Pump limits not configured"],
  RULE_DISABLED: ["RULE DISABLED", "neutral", "Rule disabled"],
};

export function decisionText(code: string | undefined): [string, Tone] {
  const v = code ? CODE_TEXT[code] : undefined;
  return v ? [v[2], v[1]] : ["No action", "neutral"];
}

export function engineStatus(c: ControlStatus, fb?: TraceEntry): { text: string; tone: Tone } {
  if (c.estop) return { text: "EMERGENCY STOP", tone: "error" };
  if (c.state === "FAULT") return { text: "FAULT · LOOP STOPPED", tone: "error" };
  if (c.state === "AWAITING_APPROVAL" || c.state === "PROPOSAL_PENDING") return { text: "AWAITING APPROVAL", tone: "warning" };
  if (c.state === "ACTUATING") return { text: "SENDING COMMAND", tone: "success" };
  if (c.state === "VERIFYING") return { text: "VERIFYING RESPONSE", tone: "success" };
  if (c.mode === "monitoring") return { text: "MONITORING ONLY", tone: "neutral" };
  if (c.mode === "manual") return { text: "MANUAL CONTROL", tone: "neutral" };
  const v = fb?.output?.code ? CODE_TEXT[fb.output.code] : undefined;
  return v ? { text: v[0], tone: v[1] } : { text: "ANALYSING", tone: "neutral" };
}

// ---- formatting ------------------------------------------------------------------------------
export const num = (v: number | null | undefined, p = 2) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : v.toFixed(p);
export const signed = (v: number | null | undefined, p = 2) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : "±"}${Math.abs(v).toFixed(p)}`;
export const clock = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—";

/** Short, human-readable list of what one loop cycle sent to the decision engine. */
export function inputParts(e: TraceEntry): string[] {
  const i = e.inputs;
  if (!i) return [];
  const p = i.precision ?? 2;
  const parts = [`${i.display_name} mean ${num(i.mean, p)} ${i.unit} over ${i.window_s}s (${i.points ?? 0} readings)`];
  if (i.target !== null && i.target !== undefined) parts.push(`target ${num(i.target, p)} ± ${i.tolerance} ${i.unit}`);
  if (i.error !== null && i.error !== undefined) parts.push(`error ${signed(i.error, p)} ${i.unit}`);
  if (i.completeness !== null && i.completeness !== undefined) parts.push(`data quality ${Math.round(i.completeness * 100)} %`);
  if (i.slope_per_min !== null && i.slope_per_min !== undefined) parts.push(`trend ${signed(i.slope_per_min, p)} ${i.unit}/min`);
  if (i.forecast !== null && i.forecast !== undefined)
    parts.push(`forecast ${num(i.forecast, p)} ${i.unit} in ${i.forecast_horizon_s ?? "?"}s${i.forecast_used ? "" : " (shown, not used by this rule)"}`);
  parts.push(`${i.actuator_name} at ${num(i.actuator_value, 2)} ${i.actuator_units}`);
  return parts;
}

// ---- episodes (one proposal and everything that followed it) -------------------------------
export interface Episode { key: string; proposalId: string | null; entries: TraceEntry[]; lastAt: string }

/** Group the newest-first trace into episodes; entries are chronological within an episode. */
export function groupEpisodes(entries: TraceEntry[]): Episode[] {
  const out: Episode[] = [];
  const byId = new Map<string, Episode>();
  for (const e of entries) {
    const pid = e.proposal_id ?? null;
    if (pid) {
      let ep = byId.get(pid);
      if (!ep) {
        ep = { key: pid, proposalId: pid, entries: [], lastAt: e.last_at };
        byId.set(pid, ep);
        out.push(ep);
      }
      ep.entries.unshift(e);
    } else {
      out.push({ key: `e${e.id}`, proposalId: null, entries: [e], lastAt: e.last_at });
    }
  }
  return out;
}

export function episodeSummary(ep: Episode): { change: string; status: string; tone: Tone | "secondary" } {
  const find = (k: string) => ep.entries.find((x) => x.kind === k);
  const fb = find("feedback"), cmd = find("command"), ack = find("ack"), ver = find("verification");
  let change = "";
  if (cmd) change = `${fb?.inputs?.actuator_name ?? cmd.actuator_id} ${num(cmd.previous_value, 2)} → ${num(cmd.value, 2)} ${cmd.units ?? ""}`;
  else if (fb?.output?.proposed_value !== null && fb?.output?.proposed_value !== undefined && fb.inputs)
    change = `${fb.inputs.actuator_name} ${num(fb.inputs.actuator_value, 2)} → ${num(fb.output.proposed_value, 2)} ${fb.inputs.actuator_units}`;
  if (ver) return { change, status: ver.passed ? "Response verified" : "Unexpected response", tone: ver.passed ? "success" : "error" };
  if (find("fault")) return { change, status: "Fault: loop stopped", tone: "error" };
  if (find("rejected")) return { change, status: "Rejected: no change", tone: "neutral" };
  if (find("expired")) return { change, status: "Expired: no change", tone: "neutral" };
  if (find("blocked")) return { change, status: "Blocked by safety interlock", tone: "warning" };
  if (ack) return { change, status: ack.status === "applied" ? "Applied, verifying" : "Rejected by device", tone: "secondary" };
  if (cmd) return { change, status: "Command sent", tone: "secondary" };
  if (find("awaiting_approval")) return { change, status: "Awaiting approval", tone: "warning" };
  return { change, status: "Proposed", tone: "warning" };
}

// ---- pump setpoint history from acknowledged commands --------------------------------------
export function setpointSeries(commands: Command[], current: number | null, startMs: number, endMs: number) {
  const changes = commands
    .filter((c) => c.acknowledged_at && c.ack_status === "applied")
    .map((c) => ({ t: new Date(c.acknowledged_at!).getTime(), v: (c.applied_value ?? c.value) as number, prev: c.previous_value }))
    .filter((c) => Number.isFinite(c.v))
    .sort((a, b) => a.t - b.t);
  const before = changes.filter((c) => c.t <= startMs);
  const inWindow = changes.filter((c) => c.t > startMs && c.t <= endMs);
  const v0 = before.length ? before[before.length - 1].v : inWindow.length && inWindow[0].prev !== null ? inWindow[0].prev : current;
  if (v0 === null || v0 === undefined) return { points: [] as { t: number; v: number }[], changes: inWindow };
  const points = [{ t: startMs, v: v0 }];
  for (const c of inWindow) points.push({ t: c.t, v: c.v });
  points.push({ t: endMs, v: inWindow.length ? inWindow[inWindow.length - 1].v : v0 });
  return { points, changes: inWindow };
}
