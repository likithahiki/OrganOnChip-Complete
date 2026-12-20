import { useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { SourceBadge } from "../components/Badges";
import { Empty, ErrorBox, Loading } from "../components/States";
import { get } from "../services/api";
import { usePoll } from "../services/usePoll";
import type { AnalyticsSummary, Reading } from "../types";

const RANGES: [string, number][] = [["5 min", 5], ["15 min", 15], ["1 h", 60], ["6 h", 360], ["24 h", 1440]];

/** Insert null points where the gap between readings exceeds `gapS`, so the line visibly breaks. */
export function withGaps(readings: Reading[], gapS: number) {
  const out: { t: number; value: number | null; source: string }[] = [];
  let prev: number | null = null;
  for (const r of readings) {
    const t = new Date(r.ts).getTime();
    if (prev !== null && (t - prev) / 1000 > gapS) out.push({ t: prev + 1, value: null, source: "gap" });
    out.push({ t, value: r.valid ? r.value : null, source: r.source });
    prev = t;
  }
  return out;
}

export default function TrendsPage() {
  const summary = usePoll(() => get<AnalyticsSummary>("/api/v1/analytics/summary"), 10000);
  const keys = Object.values(summary.data?.measurements ?? {});
  const [key, setKey] = useState<string>("");
  const [minutes, setMinutes] = useState(15);
  const selected = key || keys[0]?.measurement_key || "";
  const m = summary.data?.measurements[selected];
  const history = usePoll(
    () => (selected ? get<{ readings: Reading[]; truncated: boolean }>("/api/v1/telemetry/history", {
      measurement_key: selected, minutes, include_invalid: true, limit: 20000 }) : Promise.resolve({ readings: [], truncated: false })),
    3000, [selected, minutes]);
  const readings = history.data?.readings ?? [];
  const points = useMemo(() => withGaps(readings, Math.max(5, (m?.stale_after_seconds ?? 30))), [readings, m]);
  const simSpans = useMemo(() => {
    const spans: [number, number][] = [];
    let start: number | null = null;
    points.forEach((p, i) => {
      const sim = p.source === "simulated" || p.source === "replay";
      if (sim && start === null) start = p.t;
      if ((!sim || i === points.length - 1) && start !== null) { spans.push([start, p.t]); start = null; }
    });
    return spans;
  }, [points]);
  const invalid = readings.filter((r) => !r.valid).length;

  if (summary.loading && !summary.data) return <Loading what="measurements" />;
  return (
    <>
      <h1>Trends</h1>
      <ErrorBox error={history.error} />
      <div className="panel">
        <div className="row">
          <label className="inline">Measurement
            <select value={selected} onChange={(e) => setKey(e.target.value)}>
              {keys.map((k) => <option key={k.measurement_key} value={k.measurement_key}>{k.display_name} ({k.unit})</option>)}
            </select>
          </label>
          <label className="inline">Range
            <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {RANGES.map(([l, v]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          {Array.from(new Set(readings.map((r) => r.source))).map((s) => <SourceBadge key={s} source={s} />)}
          <span className="small muted">{readings.length} stored readings{invalid ? `, ${invalid} invalid (shown as gaps)` : ""}{history.data?.truncated ? " (truncated)" : ""}</span>
        </div>
        {readings.length === 0 ? <Empty>No stored readings in this range.</Empty> : (
          <div style={{ width: "100%", height: 380 }}>
            <ResponsiveContainer>
              <LineChart data={points} margin={{ top: 10, right: 20, bottom: 10, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" />
                <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} scale="time"
                  tickFormatter={(t) => new Date(t).toLocaleTimeString()} />
                <YAxis domain={["auto", "auto"]} unit={` ${m?.unit ?? ""}`} width={90} />
                <Tooltip labelFormatter={(t) => new Date(Number(t)).toLocaleString()}
                  formatter={(v: any) => (v === null ? "missing" : Number(v).toFixed(m?.precision ?? 2))} />
                {simSpans.map(([a, b], i) => <ReferenceArea key={i} x1={a} x2={b} fill="#efe9fb" fillOpacity={0.5} />)}
                {m?.target && <ReferenceLine y={m.target.target} stroke="#1e8e4f" strokeDasharray="6 3" label="target (demo)" />}
                {typeof m?.limits.warning_low === "number" && <ReferenceLine y={m.limits.warning_low as number} stroke="#b7791f" strokeDasharray="3 3" />}
                {typeof m?.limits.warning_high === "number" && <ReferenceLine y={m.limits.warning_high as number} stroke="#b7791f" strokeDasharray="3 3" />}
                <Line type="monotone" dataKey="value" stroke="#1f5fae" dot={false} isAnimationActive={false} connectNulls={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
        <p className="small muted">Shaded background = simulated/replayed data. Line breaks = missing, invalid or stale periods. Dashed lines = configured targets/limits and their basis is shown on the Analytics page.</p>
      </div>
    </>
  );
}
