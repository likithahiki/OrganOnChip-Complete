/** Pure helpers that turn API data into what the Monitor page shows. No values are invented:
 *  anything not configured is reported as such. */
import type { ControlStatus, DeviceStatus, MeasurementSummary, Proposal } from "../types";

export type Tone = "success" | "warning" | "error" | "neutral" | "secondary" | "sim";

export interface VitalView {
  value: number | null;
  valueText: string;
  numberText: string;
  unit: string;
  dim: boolean;
  status: string;
  tone: Tone;
  targetText: string;
  scale: { lo: number; hi: number } | null;
  band: { lo: number; hi: number } | null;
  fillTone: Tone;
}

export function round(v: number, precision: number): number {
  const f = 10 ** precision;
  return Math.round(v * f) / f;
}

export function fmt(v: number | null | undefined, precision: number): string {
  return v === null || v === undefined || Number.isNaN(v) ? "—" : v.toFixed(precision);
}

const num = (x: unknown): number | null => (typeof x === "number" && Number.isFinite(x) ? x : null);

const TREND: Record<string, string> = { stable: "Stable", rising: "Rising", falling: "Falling", insufficient_data: "Collecting data" };

/** Vertical range for a chart line: never narrower than `minSpan`, so sensor noise is not magnified. */
export function chartRange(values: (number | null)[], extra: number[], minSpan: number): [number, number] | null {
  const nums = [...values.filter((v): v is number => v !== null), ...extra];
  if (!nums.length) return null;
  let lo = Math.min(...nums), hi = Math.max(...nums);
  if (hi - lo < minSpan) {
    const mid = (hi + lo) / 2;
    lo = mid - minSpan / 2;
    hi = mid + minSpan / 2;
  }
  const pad = (hi - lo) * 0.15;
  return [lo - pad, hi + pad];
}

/** Smallest span worth showing for a measurement: the target band, or 5 % of its level, or 10 display steps. */
export function minSpanFor(m: { precision: number; target: { tolerance: number } | null; stats: { mean: number | null } }): number {
  if (m.target) return 2 * m.target.tolerance;
  return Math.max(Math.abs(m.stats.mean ?? 0) * 0.05, 10 * 10 ** -m.precision);
}

export function vitalView(m: MeasurementSummary, regulated: boolean): VitalView {
  const p = m.precision;
  const latest = m.latest;
  const value = latest && latest.status !== "no_data" && latest.status !== "invalid" ? latest.value : null;
  const t = m.target;
  const L = m.limits ?? {};
  const wl = num(L.warning_low), wh = num(L.warning_high), cl = num(L.critical_low), ch = num(L.critical_high);

  let targetText = "No target set";
  let band: VitalView["band"] = null;
  let scale: VitalView["scale"] = null;
  if (t) {
    band = { lo: t.target - t.tolerance, hi: t.target + t.tolerance };
    targetText = `Target ${fmt(band.lo, p)}–${fmt(band.hi, p)} ${m.unit}`;
    scale = { lo: t.target - 3 * t.tolerance, hi: t.target + 3 * t.tolerance };
  } else if (wl !== null || wh !== null) {
    targetText = wl !== null && wh !== null ? `Limits ${fmt(wl, p)}–${fmt(wh, p)} ${m.unit}`
      : wl !== null ? `Warn below ${fmt(wl, p)} ${m.unit}` : `Warn above ${fmt(wh, p)} ${m.unit}`;
    const lo = cl ?? wl ?? (wh! - 2 * Math.abs(wh!) * 0.1);
    const hi = ch ?? wh ?? (wl! + 2 * Math.abs(wl!) * 0.1);
    const pad = (hi - lo) * 0.25 || 1;
    scale = { lo: lo - pad, hi: hi + pad };
    if (wl !== null && wh !== null) band = { lo: wl, hi: wh };
  } else if (m.stats.minimum !== null && m.stats.maximum !== null) {
    const span = Math.max(m.stats.maximum - m.stats.minimum, Math.abs(m.stats.mean ?? 1) * 0.02, 10 ** -p);
    scale = { lo: m.stats.minimum - span * 0.5, hi: m.stats.maximum + span * 0.5 };
  }

  const critical = m.conditions.some((c) => c.severity === "critical");
  const warningLimit = m.conditions.some((c) => c.code.startsWith("WARNING_"));
  let status: string, tone: Tone;
  if (!latest || m.freshness === "no_data") [status, tone] = ["No data", "neutral"];
  else if (m.freshness === "invalid") [status, tone] = ["Sensor fault", "error"];
  else if (m.freshness === "stale") [status, tone] = ["Stale", "warning"];
  else if (critical) [status, tone] = ["Critical", "error"];
  else if (t && value !== null) {
    const err = value - t.target;
    if (Math.abs(err) <= t.tolerance) [status, tone] = ["Within target", "success"];
    else [status, tone] = [err < 0 ? "Below target" : "Above target", "warning"];
  } else if (warningLimit) [status, tone] = ["Outside limits", "warning"];
  else if (wl !== null || wh !== null) [status, tone] = ["Within limits", "success"];
  else [status, tone] = [TREND[m.stats.trend] ?? "Monitored", "neutral"];

  const fillTone: Tone = tone === "error" ? "error" : tone === "warning" ? "warning"
    : tone === "neutral" && !t ? "neutral" : regulated ? "secondary" : "success";
  return {
    value, valueText: value === null ? "—" : `${fmt(value, p)} ${m.unit}`,
    numberText: value === null ? "—" : fmt(value, p), unit: m.unit,
    dim: value === null || m.freshness === "stale", status, tone, targetText, scale, band, fillTone,
  };
}

export function pct(v: number, lo: number, hi: number): number {
  if (!(hi > lo)) return 0;
  return Math.max(0, Math.min(100, ((v - lo) / (hi - lo)) * 100));
}

export function ageSeconds(iso: string | null | undefined, serverNow: string | null | undefined): number | null {
  if (!iso) return null;
  const now = serverNow ? new Date(serverNow).getTime() : Date.now();
  return Math.max(0, (now - new Date(iso).getTime()) / 1000);
}

export function shortAge(s: number | null): string {
  if (s === null) return "never";
  if (s < 60) return `${s.toFixed(0)} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
}

export function deviceTone(d?: DeviceStatus): Tone {
  if (!d) return "neutral";
  if (d.status === "connected") return d.simulated ? "sim" : "success";
  if (d.status === "disconnected") return "error";
  return "neutral";
}

export function loopChip(c?: ControlStatus): { text: string; tone: Tone } {
  if (!c) return { text: "Connecting…", tone: "neutral" };
  if (c.estop) return { text: "Emergency stop", tone: "error" };
  if (c.state === "FAULT") return { text: "Fault: loop stopped", tone: "error" };
  if (c.state === "AWAITING_APPROVAL" || c.state === "PROPOSAL_PENDING") return { text: "Awaiting approval", tone: "warning" };
  if (c.state === "ACTUATING") return { text: "Sending command", tone: "success" };
  if (c.state === "VERIFYING") return { text: "Verifying response", tone: "success" };
  if (c.mode === "simulation") return { text: "Closed loop active (simulated)", tone: "success" };
  if (c.mode === "supervised_auto") return { text: "Closed loop active", tone: "success" };
  if (c.mode === "manual") return { text: "Manual control", tone: "warning" };
  if (c.mode === "monitoring") return { text: "Monitoring only", tone: "neutral" };
  return { text: c.state, tone: "neutral" };
}

export function loopEnabled(c?: ControlStatus): boolean {
  return !!c && (c.mode === "simulation" || c.mode === "supervised_auto");
}

/** Mode to switch to when the operator turns the closed loop on. */
export function loopOnMode(c: ControlStatus): string {
  const allSimulated = c.actuators.length > 0 && c.actuators.every((a) => a.simulated);
  if (allSimulated && c.allowed_modes.includes("simulation")) return "simulation";
  return "supervised_auto";
}

export function loopOffMode(c: ControlStatus): string {
  return c.allowed_modes.includes("manual") ? "manual" : "monitoring";
}

const PROPOSAL_STATUS: Record<string, [string, Tone]> = {
  verified: ["Verified", "success"],
  verification_failed: ["Unexpected response", "error"],
  failed: ["Failed", "error"],
  awaiting_approval: ["Awaiting approval", "warning"],
  pending: ["Pending", "warning"],
  approved: ["Approved", "secondary"],
  dispatched: ["Sent", "secondary"],
  rejected: ["Rejected", "neutral"],
  blocked: ["Blocked by interlock", "warning"],
  expired: ["Expired", "neutral"],
  cancelled: ["Cancelled", "neutral"],
};

export function proposalStatus(status: string): [string, Tone] {
  return PROPOSAL_STATUS[status] ?? [status.replace(/_/g, " "), "neutral"];
}

export function proposalText(p: Proposal, actuatorName: string, units: string, mName: string, mUnit: string, precision: number): string {
  const err = typeof p.evidence?.error === "number" ? p.evidence.error : null;
  const change = `${actuatorName} ${fmt(p.current_value, 2)} → ${fmt(p.proposed_value, 2)} ${units}`;
  if (err === null) return change;
  return `${change}: ${mName} ${fmt(Math.abs(err), precision)} ${mUnit} ${err < 0 ? "below" : "above"} target`;
}

/** Average readings into fixed buckets so 30 min at 1 Hz draws smoothly; empty buckets stay null (gaps). */
export function bucketSeries(readings: { ts: string; value: number | null; valid: boolean }[], startMs: number,
  endMs: number, buckets: number): (number | null)[] {
  const out: { sum: number; n: number }[] = Array.from({ length: buckets }, () => ({ sum: 0, n: 0 }));
  const width = (endMs - startMs) / buckets;
  for (const r of readings) {
    if (!r.valid || r.value === null) continue;
    const i = Math.floor((new Date(r.ts).getTime() - startMs) / width);
    if (i >= 0 && i < buckets) { out[i].sum += r.value; out[i].n += 1; }
  }
  return out.map((b) => (b.n ? b.sum / b.n : null));
}

/** Step size for a target stepper: about a quarter of the tolerance, at the measurement's precision. */
export function targetStep(tolerance: number, precision: number): number {
  const raw = tolerance / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const nice = [1, 2, 5, 10].map((k) => k * mag).find((k) => k >= raw) ?? raw;
  return Math.max(nice, 10 ** -precision);
}
