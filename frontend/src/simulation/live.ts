/** Pure helpers for the Live Monitoring page (no I/O, no React). */
import type { ParameterSeries, SeriesLabel, SeriesMarker, SeriesPoint, SimulationSeries } from "../services/api";

/** Same cap as the backend downsampler (Requirement 13.4). */
export const MAX_POINTS = 2000;
export const SERIES_LABELS: readonly SeriesLabel[] = ["simulated", "sensor", "predicted"];

export type ParameterStatus = "normal" | "warning" | "critical" | "no_data";

export interface Thresholds {
  warning_low: number | null;
  warning_high: number | null;
  critical_low: number | null;
  critical_high: number | null;
}

/** CRITICAL at or beyond a critical threshold, WARNING at or beyond a warning threshold,
 * NORMAL strictly inside the warning thresholds; `no_data` without a finite reading. */
export function classifyReading(value: number | null | undefined, th: Thresholds | null | undefined): ParameterStatus {
  if (value === null || value === undefined || !Number.isFinite(value)) return "no_data";
  if (!th) return "normal";
  const le = (limit: number | null) => typeof limit === "number" && value <= limit;
  const ge = (limit: number | null) => typeof limit === "number" && value >= limit;
  if (le(th.critical_low) || ge(th.critical_high)) return "critical";
  if (le(th.warning_low) || ge(th.warning_high)) return "warning";
  return "normal";
}

const ms = (iso: string | null | undefined) => (iso ? Date.parse(iso) : Number.NaN);

/** Latest measured reading (simulated or sensor, never predicted) and its label. */
export function latestReading(p: ParameterSeries | undefined): { point: SeriesPoint; label: SeriesLabel } | null {
  if (!p) return null;
  let best: { point: SeriesPoint; label: SeriesLabel } | null = null;
  for (const label of ["simulated", "sensor"] as const) {
    const pts = p.series[label]?.points ?? [];
    const last = pts[pts.length - 1];
    if (last && (!best || ms(last.t) >= ms(best.point.t))) best = { point: last, label };
  }
  return best;
}

/** Bucketed min/max downsampling keeping first and last (mirrors `app/simulation/series.py`). */
export function downsample(points: SeriesPoint[], maxPoints = MAX_POINTS): SeriesPoint[] {
  const n = points.length;
  if (n <= maxPoints) return points.slice();
  const buckets = Math.floor((maxPoints - 2) / 2);
  const interior = n - 2;
  const out: SeriesPoint[] = [points[0]];
  for (let b = 0; b < buckets; b++) {
    const lo = 1 + Math.floor((b * interior) / buckets);
    const hi = 1 + Math.floor(((b + 1) * interior) / buckets);
    let iMin = lo;
    let iMax = lo;
    for (let i = lo + 1; i < hi; i++) {
      if (points[i].v < points[iMin].v) iMin = i;
      if (points[i].v > points[iMax].v) iMax = i;
    }
    out.push(points[Math.min(iMin, iMax)]);
    if (iMin !== iMax) out.push(points[Math.max(iMin, iMax)]);
  }
  out.push(points[n - 1]);
  return out;
}

/** Append points newer than the last kept point; downsample when over the cap. */
export function mergePoints(old: SeriesPoint[], add: SeriesPoint[], maxPoints = MAX_POINTS): SeriesPoint[] {
  if (!add.length) return old;
  const last = old.length ? ms(old[old.length - 1].t) : -Infinity;
  const fresh = add.filter((p) => ms(p.t) > last);
  if (!fresh.length) return old;
  const merged = old.concat(fresh);
  return merged.length > maxPoints ? downsample(merged, maxPoints) : merged;
}

const markerKey = (m: SeriesMarker) => `${m.kind}:${m.id}`;

/** Merge an incremental `since=` response into the accumulated history. */
export function mergeSeries(old: SimulationSeries, inc: SimulationSeries): SimulationSeries {
  const parameters: Record<string, ParameterSeries> = { ...old.parameters };
  for (const [name, p] of Object.entries(inc.parameters)) {
    const prev = old.parameters[name];
    if (!prev) {
      parameters[name] = p;
      continue;
    }
    const series = { ...prev.series };
    for (const label of SERIES_LABELS) {
      const a = prev.series[label] ?? { label, points: [] };
      const b = p.series[label];
      if (!b) continue;
      const points = mergePoints(a.points, b.points);
      if (points !== a.points) series[label] = { ...a, points };
    }
    const seen = new Set(prev.adjustments.map(markerKey));
    const added = p.adjustments.filter((m) => !seen.has(markerKey(m)));
    parameters[name] = {
      ...prev,
      // Configuration fields come from the newest response.
      unit: p.unit, initial: p.initial, target: p.target, thresholds: p.thresholds, limits: p.limits,
      series,
      adjustments: added.length ? prev.adjustments.concat(added) : prev.adjustments,
    };
  }
  return { ...old, simulation: inc.simulation, parameters };
}

/** Newest measured-reading or marker time, used as the next `since` (predictions excluded:
 * their time lies in the future). */
export function latestTime(s: SimulationSeries): string | null {
  let best: string | null = null;
  const consider = (t: string | null | undefined) => {
    if (t && (best === null || ms(t) > ms(best))) best = t;
  };
  for (const p of Object.values(s.parameters)) {
    for (const label of ["simulated", "sensor"] as const) {
      const pts = p.series[label]?.points ?? [];
      consider(pts[pts.length - 1]?.t);
    }
    for (const m of p.adjustments) consider(m.t);
  }
  return best;
}

/** Elapsed time as language-invariant `H:MM:SS`. */
export function formatElapsed(startIso: string | null | undefined, endIso: string | null | undefined, nowMs: number): string {
  const start = ms(startIso);
  if (!Number.isFinite(start)) return "—";
  const end = endIso ? ms(endIso) : nowMs;
  const total = Math.max(0, Math.floor(((Number.isFinite(end) ? end : nowMs) - start) / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}
