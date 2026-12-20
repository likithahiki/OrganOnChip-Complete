/** Live Monitoring: the active simulation's four parameters, their status and full history.
 *
 * Polls `GET /simulation/active` every 2 s. Chart history is fetched once in full and then
 * incrementally (`since=`) and merged client-side (`simulation/live.ts`). When no simulation
 * is active the most recent one is shown read-only, or an empty state links to New Simulation.
 *
 * The polling loop and accumulated history do not depend on the language: a language change
 * only re-renders the labels (Requirement 7.8).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  CartesianGrid, Legend, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { useT } from "../i18n";
import type { TFunction } from "../i18n";
import {
  getActiveSimulation, getSimulation, getSimulationSeries, listMlModels, listSimulations,
} from "../services/api";
import type { MlModelSummary, ParameterSeries, SimulationRecord, SimulationSeries } from "../services/api";
import { classifyReading, formatElapsed, latestReading, latestTime, mergeSeries } from "../simulation/live";
import type { ParameterStatus } from "../simulation/live";
import { PARAMETERS } from "../simulation/validate";

/** Refresh interval while a simulation is active (Requirement 13.3: 2 s or faster). */
export const LIVE_POLL_MS = 2000;
/** Slower check for a newly started simulation while none is active. */
export const IDLE_POLL_MS = 5000;
const AI_POLL_MS = 30000;

const ACTIVE_STATUSES = new Set(["running", "paused"]);

const STATUS_TONE: Record<ParameterStatus, string> = {
  normal: "green", warning: "amber", critical: "red", no_data: "grey",
};

const COLORS = {
  simulated: "#6a4fc4", sensor: "#1f5fae", predicted: "#8a8f98", target: "#1e8e4f",
  initial: "#5b6472", warning: "#b7791f", critical: "#c0392b", adjustment: "#0f766e",
};

/** Language-invariant number text (Requirement 8.1). */
export function fmtValue(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return String(Number(v.toPrecision(6)));
}

/** Language-invariant `HH:MM:SS` for chart ticks. */
function fmtClock(ms: number): string {
  const d = new Date(ms);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function statusLabel(t: TFunction, s: ParameterStatus): string {
  return s === "no_data" ? t("live.noData") : t(`status.${s}`);
}

function simStateLabel(t: TFunction, status: string): string {
  const key = `simulation.states.${status}`;
  const text = t(key);
  return text === key ? status : text;
}

type AiState =
  | { kind: "loading" }
  | { kind: "unavailable" }
  | { kind: "models"; models: MlModelSummary[] };

export function aiStatusText(t: TFunction, ai: AiState): string {
  if (ai.kind === "loading") return t("common.loading");
  if (ai.kind === "unavailable") return t("live.ai.notAvailable");
  if (!ai.models.length) return t("live.ai.noModel");
  const active = ai.models.find((m) => m.deployment_status === "active");
  if (active) return t("live.ai.deployed", { model: `${active.name} v${active.version}` });
  return t("live.ai.noneDeployed", { count: ai.models.length });
}

interface ChartRow {
  t: number;
  simulated?: number;
  sensor?: number;
  predicted?: number;
  target?: number;
}

/** Merge the three labelled series into one time-ordered row set for Recharts. */
export function chartRows(p: ParameterSeries): ChartRow[] {
  const rows = new Map<number, ChartRow>();
  for (const label of ["simulated", "sensor", "predicted"] as const) {
    for (const pt of p.series[label]?.points ?? []) {
      const ms = Date.parse(pt.t);
      if (!Number.isFinite(ms)) continue;
      const row = rows.get(ms) ?? { t: ms };
      row[label] = pt.v;
      rows.set(ms, row);
    }
  }
  const target = p.target?.value;
  const out = [...rows.values()].sort((a, b) => a.t - b.t);
  if (typeof target === "number") for (const r of out) r.target = target;
  return out;
}

function ParameterCard({ name, p, t }: { name: string; p: ParameterSeries | undefined; t: TFunction }) {
  const latest = latestReading(p);
  const status = classifyReading(latest?.point.v, p?.thresholds);
  const unit = p?.unit ?? "";
  return (
    <section className="card stack" aria-label={t(`parameters.${name}`)} data-testid={`live-card-${name}`}>
      <div className="card-head">
        <h2>{t(`parameters.${name}`)}{unit ? ` (${unit})` : ""}</h2>
        <span className={`badge ${STATUS_TONE[status]}`} data-testid={`live-status-${name}`}>{statusLabel(t, status)}</span>
      </div>
      <dl className="kv small">
        <dt>{t("fields.initial")}</dt>
        <dd className="mono" data-testid={`live-initial-${name}`}>{fmtValue(p?.initial)}</dd>
        <dt>{t("fields.current")}</dt>
        <dd className="mono" data-testid={`live-current-${name}`}>{fmtValue(latest?.point.v)}</dd>
        <dt>{t("fields.target")}</dt>
        <dd className="mono" data-testid={`live-target-${name}`}>{fmtValue(p?.target?.value)}</dd>
      </dl>
      {latest?.label === "simulated" && <span className="badge sim">{t("live.simulatedBadge")}</span>}
    </section>
  );
}

function ParameterChart({ name, p, t }: { name: string; p: ParameterSeries | undefined; t: TFunction }) {
  const rows = useMemo(() => (p ? chartRows(p) : []), [p]);
  const th = p?.thresholds;
  const band = p?.target?.band;
  const unit = p?.unit ?? "";
  const hasPredicted = (p?.series.predicted?.points.length ?? 0) > 0;
  const hasSensor = (p?.series.sensor?.points.length ?? 0) > 0;
  const markers = (p?.adjustments ?? []).filter((m) => m.t && Number.isFinite(Date.parse(m.t)));
  const num = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v);
  return (
    <section className="panel" aria-label={t("live.chartTitle", { parameter: t(`parameters.${name}`) })}
      data-testid={`live-chart-${name}`}>
      <div className="card-head">
        <h2>{t("live.chartTitle", { parameter: t(`parameters.${name}`) })}</h2>
        <span className="badge sim">{t("live.simulatedBadge")}</span>
      </div>
      {rows.length === 0 ? <div className="empty">{t("live.noReadings")}</div> : (
        <div style={{ width: "100%", height: 300 }}>
          <ResponsiveContainer>
            <LineChart data={rows} margin={{ top: 10, right: 20, bottom: 10, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} scale="time" tickFormatter={fmtClock} />
              <YAxis domain={["auto", "auto"]} unit={unit ? ` ${unit}` : undefined} width={90} />
              <Tooltip labelFormatter={(v) => fmtClock(Number(v))} formatter={(v: unknown) => fmtValue(Number(v))} />
              <Legend />
              {num(band?.low) && num(band?.high) && (
                <ReferenceArea y1={band.low} y2={band.high} fill={COLORS.target} fillOpacity={0.08}
                  label={{ value: t("live.targetBand"), position: "insideTopLeft", fontSize: 11 }} />
              )}
              {num(p?.initial) && (
                <ReferenceLine y={p.initial} stroke={COLORS.initial} strokeDasharray="2 4"
                  label={{ value: t("live.initialLine"), position: "insideBottomLeft", fontSize: 11 }} />
              )}
              {num(th?.warning_low) && <ReferenceLine y={th.warning_low} stroke={COLORS.warning} strokeDasharray="4 3"
                label={{ value: t("live.warningLine"), position: "insideBottomRight", fontSize: 11 }} />}
              {num(th?.warning_high) && <ReferenceLine y={th.warning_high} stroke={COLORS.warning} strokeDasharray="4 3"
                label={{ value: t("live.warningLine"), position: "insideTopRight", fontSize: 11 }} />}
              {num(th?.critical_low) && <ReferenceLine y={th.critical_low} stroke={COLORS.critical}
                label={{ value: t("live.criticalLine"), position: "insideBottomRight", fontSize: 11 }} />}
              {num(th?.critical_high) && <ReferenceLine y={th.critical_high} stroke={COLORS.critical}
                label={{ value: t("live.criticalLine"), position: "insideTopRight", fontSize: 11 }} />}
              {markers.map((m) => (
                <ReferenceLine key={`${m.kind}:${m.id}`} x={Date.parse(m.t as string)} stroke={COLORS.adjustment}
                  strokeDasharray="1 3" label={{ value: t("live.adjustmentMarker"), position: "top", fontSize: 10 }} />
              ))}
              <Line type="monotone" dataKey="simulated" name={`${t("status.simulated")} (${t("live.simulatedBadge")})`}
                stroke={COLORS.simulated} dot={false} isAnimationActive={false} connectNulls />
              {hasSensor && <Line type="monotone" dataKey="sensor" name={t("status.sensor")} stroke={COLORS.sensor}
                dot={false} isAnimationActive={false} connectNulls />}
              {hasPredicted && <Line type="monotone" dataKey="predicted" name={t("status.predicted")} stroke={COLORS.predicted}
                strokeDasharray="5 4" dot={false} isAnimationActive={false} connectNulls />}
              {num(p?.target?.value) && <Line type="linear" dataKey="target" name={t("status.target")} stroke={COLORS.target}
                strokeDasharray="6 3" dot={false} isAnimationActive={false} connectNulls />}
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
      <p className="small muted">{t("live.markerHint", { count: markers.length })}</p>
    </section>
  );
}

interface LiveState {
  loaded: boolean;
  sim: SimulationRecord | null;
  live: boolean;
  series: SimulationSeries | null;
  error: boolean;
}

export default function LiveMonitoringPage({ newSimulationRoute = "/simulation/new" }: { newSimulationRoute?: string }) {
  const t = useT();
  const [state, setState] = useState<LiveState>({ loaded: false, sim: null, live: false, series: null, error: false });
  const [ai, setAi] = useState<AiState>({ kind: "loading" });
  const [now, setNow] = useState(() => Date.now());
  // Accumulated history lives in a ref so the loop never restarts on re-render or language change.
  const seriesRef = useRef<SimulationSeries | null>(null);
  const simRef = useRef<SimulationRecord | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    const run = async () => {
      let live = false;
      try {
        const { active } = await getActiveSimulation();
        let summary: SimulationRecord | null = active;
        if (!summary) summary = (await listSimulations({ limit: 1 }))[0] ?? null;
        live = !!summary && ACTIVE_STATUSES.has(summary.status);
        if (cancelled) return;

        if (!summary) {
          seriesRef.current = null;
          simRef.current = null;
        } else {
          const changed = simRef.current?.id !== summary.id;
          if (changed) {
            const full = await getSimulation(summary.id).catch(() => summary as SimulationRecord);
            const series = await getSimulationSeries(summary.id);
            if (cancelled) return;
            simRef.current = { ...summary, ...full };
            seriesRef.current = series;
          } else {
            simRef.current = { ...simRef.current, ...summary };
            const prev = seriesRef.current;
            const since = prev ? latestTime(prev) : null;
            // Ended simulations get one last incremental fetch per poll (cheap, catches the final points).
            const inc = await getSimulationSeries(summary.id, since ? { since } : {});
            if (cancelled) return;
            seriesRef.current = prev ? mergeSeries(prev, inc) : inc;
          }
        }
        setState({ loaded: true, sim: simRef.current, live, series: seriesRef.current, error: false });
      } catch {
        // Keep the last data received; show a refresh warning.
        if (!cancelled) setState((s) => ({ ...s, loaded: true, error: true }));
        live = !!simRef.current && ACTIVE_STATUSES.has(simRef.current.status);
      } finally {
        if (!cancelled) timer = setTimeout(run, live ? LIVE_POLL_MS : IDLE_POLL_MS);
      }
    };
    run();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const run = async () => {
      try {
        const models = await listMlModels();
        if (!cancelled) setAi({ kind: "models", models: Array.isArray(models) ? models : [] });
      } catch {
        if (!cancelled) setAi({ kind: "unavailable" });
      } finally {
        if (!cancelled) timer = setTimeout(run, AI_POLL_MS);
      }
    };
    run();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    if (!state.live) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [state.live]);

  if (!state.loaded) return <div className="empty">{t("common.loading")}</div>;

  const { sim, series } = state;
  if (!sim) {
    return (
      <>
        <h1>{t("live.title")}</h1>
        {state.error && <div className="strip warn" role="alert">{t("live.refreshError")}</div>}
        <div className="panel empty" data-testid="live-empty">
          <p>{t("live.empty")}</p>
          <Link to={newSimulationRoute} data-testid="live-empty-link">{t("live.emptyAction")}</Link>
        </div>
      </>
    );
  }

  const hasForecast = Object.values(series?.parameters ?? {}).some((p) => (p.series.predicted?.points.length ?? 0) > 0);

  return (
    <>
      <h1>{t("live.title")}</h1>
      <div className="strip sim" data-testid="live-sim-banner">
        <strong>{t("live.simulatedBadge")}</strong> <span>{t("live.simulatedBanner")}</span>
      </div>
      {!state.live && (
        <div className="strip warn" role="status" data-testid="live-readonly">
          {t("live.lastSimulation", { id: sim.display_id })}{" "}
          <Link to={newSimulationRoute}>{t("live.emptyAction")}</Link>
        </div>
      )}
      {state.error && <div className="strip warn" role="alert">{t("live.refreshError")}</div>}

      <div className="panel" style={{ marginTop: 12 }}>
        <dl className="kv small">
          <dt>{t("live.simulationId")}</dt>
          <dd className="mono" data-testid="live-sim-id">{sim.display_id}</dd>
          <dt>{t("live.state")}</dt>
          <dd data-testid="live-sim-state">{simStateLabel(t, sim.status)}</dd>
          <dt>{t("simulation.duration")}</dt>
          <dd className="mono" data-testid="live-duration">{formatElapsed(sim.started_at, sim.ended_at, now)}</dd>
          <dt>{t("live.aiStatus")}</dt>
          <dd data-testid="live-ai-status">
            {aiStatusText(t, ai)}
            {ai.kind === "models" && <> · {t(hasForecast ? "live.ai.forecastShown" : "live.ai.forecastNone")}</>}
          </dd>
          <dt>{t("live.feedbackStatus")}</dt>
          <dd data-testid="live-feedback-mode">
            {sim.feedback_mode === "automatic" ? t("simulation.autonomous") : t("simulation.advisory")}
          </dd>
        </dl>
      </div>

      <div className="grid" style={{ marginTop: 12 }}>
        {PARAMETERS.map((p) => <ParameterCard key={p} name={p} p={series?.parameters[p]} t={t} />)}
      </div>

      <div className="grid wide" style={{ marginTop: 12 }}>
        {PARAMETERS.map((p) => <ParameterChart key={p} name={p} p={series?.parameters[p]} t={t} />)}
      </div>
    </>
  );
}
