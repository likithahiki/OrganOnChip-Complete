import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { Icon, measurementIcon, type IconName } from "../components/Icon";
import { ErrorBox, Loading } from "../components/States";
import { chartRange, minSpanFor, vitalView } from "../monitor/status";
import { ApiError, get, post } from "../services/api";
import { usePoll } from "../services/usePoll";
import { ChipStage } from "../sim/ChipStage";
import {
  LOOP, clock, decisionText, engineStatus, episodeSummary, groupEpisodes, inputParts, num, setpointSeries, signed,
  simColor, type Episode, type SimColor,
} from "../sim/model";
import { cancelRaf, prefersReducedMotion, raf } from "../sim/raf";
import { useSystem } from "../state/SystemContext";
import type { AnalyticsSummary, Command, ControlStatus, MeasurementSummary, Reading, TraceEntry } from "../types";
import { ApprovalCard, LoopToggle } from "./Monitor";

const SCENARIOS: { id: string; label: string; onRegulated?: boolean; note: string }[] = [
  { id: "normal", label: "Normal flow", note: "baseline values with sensor noise" },
  { id: "gradual_drift", label: "Oxygen dip / drift", note: "values drift slowly (dissolved oxygen falls)" },
  { id: "sudden_spike", label: "Sudden spike", onRegulated: true, note: "4 s spike on the regulated measurement" },
  { id: "noisy_sensor", label: "Noisy sensor", onRegulated: true, note: "8× noise on the regulated measurement" },
  { id: "sensor_disconnected", label: "Sensor disconnect", onRegulated: true, note: "regulated sensor stops giving valid data" },
  { id: "actuator_timeout", label: "Pump not responding", note: "commands are never acknowledged" },
];
const SPARK_S = 90;
const RESPONSE_MIN = 10;

interface TraceResp { entries: TraceEntry[]; offset: number }

// ---- live scrolling sparkline (real readings, animated between polls) ----------------------------
function Sparkline({ readings, color, minSpan, running, offset }: {
  readings: Reading[]; color: SimColor; minSpan: number; running: boolean; offset: number;
}) {
  const path = useRef<SVGPathElement>(null);
  const area = useRef<SVGPathElement>(null);
  const dot = useRef<SVGCircleElement>(null);
  const live = useRef({ readings, running, offset, frozen: Date.now() });
  live.current.readings = readings;
  live.current.running = running;
  live.current.offset = offset;
  useEffect(() => {
    let id = 0;
    const W = 200, H = 44;
    const draw = () => {
      const L = live.current;
      if (L.running) L.frozen = Date.now();
      const now = L.frozen + L.offset;
      const start = now - SPARK_S * 1000;
      const pts = L.readings.filter((r) => r.valid && r.value !== null)
        .map((r) => ({ t: new Date(r.ts).getTime(), v: r.value as number })).filter((p) => p.t >= start - 2000);
      const range = chartRange(pts.map((p) => p.v), [], minSpan);
      if (range && pts.length > 1) {
        const X = (t: number) => ((t - start) / (SPARK_S * 1000)) * W;
        const Y = (v: number) => H - 3 - ((v - range[0]) / (range[1] - range[0])) * (H - 6);
        let d = "";
        pts.forEach((p, i) => { d += `${i ? "L" : "M"} ${X(p.t).toFixed(1)} ${Y(p.v).toFixed(1)} `; });
        path.current?.setAttribute("d", d);
        const lastP = pts[pts.length - 1];
        area.current?.setAttribute("d", `${d} L ${X(lastP.t).toFixed(1)} ${H} L ${X(pts[0].t).toFixed(1)} ${H} Z`);
        dot.current?.setAttribute("cx", X(lastP.t).toFixed(1));
        dot.current?.setAttribute("cy", Y(lastP.v).toFixed(1));
        dot.current?.setAttribute("opacity", "1");
      } else {
        path.current?.setAttribute("d", "");
        area.current?.setAttribute("d", "");
        dot.current?.setAttribute("opacity", "0");
      }
      id = raf(draw);
    };
    id = raf(draw);
    return () => cancelRaf(id);
  }, [minSpan]);
  return (
    <svg viewBox="0 0 200 44" preserveAspectRatio="none" className="sim-spark" aria-hidden>
      <path ref={area} fill={color.main} opacity="0.12" />
      <path ref={path} fill="none" stroke={color.main} strokeWidth="2.2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
      <circle ref={dot} r="3.5" fill={color.main} stroke="#FFFFFF" strokeWidth="1.5" className="sim-blink" opacity="0" />
    </svg>
  );
}

export function SimVarCard({ m, color, readings, running, offset, regulated }: {
  m: MeasurementSummary; color: SimColor; readings: Reading[]; running: boolean; offset: number; regulated: boolean;
}) {
  const v = vitalView(m, regulated);
  const source = m.latest?.source;
  const marker = v.scale && v.value !== null ? Math.max(0, Math.min(100, ((v.value - v.scale.lo) / (v.scale.hi - v.scale.lo)) * 100)) : null;
  const band = v.scale && v.band ? [((v.band.lo - v.scale.lo) / (v.scale.hi - v.scale.lo)) * 100, ((v.band.hi - v.band.lo) / (v.scale.hi - v.scale.lo)) * 100] : null;
  return (
    <article className="card sim-var" style={{ borderTop: `3px solid ${color.main}` }} data-testid={`simvar-${m.measurement_key}`}>
      <header className="sim-var-head">
        <span className="sim-var-icon" style={{ background: color.container, color: color.on }}>
          <Icon name={measurementIcon(m.measurement_key, m.display_name)} />
        </span>
        <span className="sim-var-name" title={m.display_name}>{m.display_name}</span>
        <span className="sim-var-value" style={{ color: color.on }} aria-label={v.valueText}>{v.numberText}<small> {v.value !== null ? m.unit : ""}</small></span>
      </header>
      <div className="sim-spark-box" style={{ background: color.container }}>
        <Sparkline readings={readings} color={color} minSpan={minSpanFor(m)} running={running} offset={offset} />
      </div>
      <div className="sim-meter" aria-hidden>
        {band && <span className="band" style={{ left: `${band[0]}%`, width: `${band[1]}%`, background: color.container, borderColor: color.main }} />}
        {marker !== null && <span className="mark" style={{ left: `${marker}%`, background: color.main }} />}
      </div>
      <footer className="sim-var-foot">
        <span className="muted">{v.targetText}</span>
        <span className={`vital-status ${v.tone}`}>{v.status}</span>
      </footer>
      <div className="sim-var-foot">
        <span className="small" style={{ color: color.on }}>{regulated ? "In the closed loop" : `last ${SPARK_S}s`}</span>
        <span className={`chip ${source === "live" ? "success" : source ? "sim" : "neutral"}`}>
          {source === "simulated" ? "SIMULATED" : source === "replay" ? "REPLAY" : source === "live" ? "LIVE" : "NO DATA"}</span>
      </div>
    </article>
  );
}

// ---- "this cycle": feedback in → decision → change -------------------------------------------------
function CycleCard({ c, fb, episode }: { c: ControlStatus; fb?: TraceEntry; episode?: Episode }) {
  const i = fb?.inputs;
  const p = i?.precision ?? 2;
  const [decision, tone] = decisionText(fb?.output?.code);
  const summary = episode ? episodeSummary(episode) : null;
  const rows: [string, string][] = i ? [
    [`${i.display_name} (mean of ${i.window_s}s)`, `${num(i.mean, p)} ${i.unit} · ${i.points ?? 0} readings`],
    ["Target", i.target !== null ? `${num(i.target, p)} ± ${i.tolerance} ${i.unit}` : "not configured"],
    ["Error (mean − target)", i.error !== null ? `${signed(i.error, p)} ${i.unit}` : "—"],
    ["Data quality / freshness", `${i.completeness !== null ? Math.round(i.completeness * 100) : "—"} % · last reading ${i.latest_age_s !== null ? `${i.latest_age_s.toFixed(0)} s` : "—"} ago`],
    ["Trend", i.slope_per_min !== null ? `${signed(i.slope_per_min, p)} ${i.unit}/min` : "—"],
    ["Forecast (baseline)", i.forecast !== null ? `${num(i.forecast, p)} ${i.unit} in ${i.forecast_horizon_s}s${i.forecast_used ? "" : " · not used by this rule"}` : "—"],
    [`${i.actuator_name} now`, `${num(i.actuator_value, 2)} ${i.actuator_units}`],
  ] : [];
  return (
    <article className="card stack" data-testid="cycle-card">
      <header className="card-head">
        <div><h2 style={{ margin: 0 }}>Closed loop, step by step</h2>
          <p className="card-sub">What the feedback sent to the decision engine, what it decided, and what changed</p></div>
        <span className="mono small muted">Cycle #{(c.cycle_count ?? 0).toLocaleString()} · every {c.loop_interval_s ?? "?"} s · {clock(c.last_cycle_at)}</span>
      </header>
      <div className="sim-steps">
        <section className="sim-step">
          <h3><span className="sim-step-n" style={{ background: "#0284C7" }}>1</span>Feedback sent to the decision engine</h3>
          {i ? (
            <dl className="kv small">{rows.map(([k, v]) => (<Fragment key={k}><dt>{k}</dt><dd className="mono">{v}</dd></Fragment>))}</dl>
          ) : <p className="small muted">Waiting for the first loop cycle (the loop runs in simulation and supervised modes).</p>}
        </section>
        <section className="sim-step">
          <h3><span className="sim-step-n" style={{ background: LOOP.engine }}>2</span>Decision</h3>
          {fb ? (<>
            <p className={`vital-status ${tone}`} style={{ margin: "0 0 4px" }}>{decision}</p>
            <p className="small" style={{ margin: 0 }}>{fb.output?.reason}</p>
            {fb.count > 1 && <p className="small muted" style={{ margin: "4px 0 0" }}>Same outcome for {fb.count} cycles since {clock(fb.at)}.</p>}
          </>) : <p className="small muted">—</p>}
        </section>
        <section className="sim-step">
          <h3><span className="sim-step-n" style={{ background: LOOP.command }}>3</span>Change made</h3>
          {summary && episode ? (<>
            <p className="mono small" style={{ margin: "0 0 4px" }}>{summary.change || "—"}</p>
            <p className={`vital-status ${summary.tone}`} style={{ margin: "0 0 6px" }}>{summary.status}</p>
            <ol className="sim-chain">{episode.entries.filter((e) => e.kind !== "feedback").map((e) => (
              <li key={e.id}><span className="mono muted">{clock(e.at)}</span> {e.text}</li>))}</ol>
          </>) : <p className="small muted">No change has been made yet. A change happens when the error leaves the tolerance band.</p>}
        </section>
      </div>
    </article>
  );
}

// ---- response chart: regulated measurement vs pump setpoint -----------------------------------------
function ResponseChart({ m, color, c, offset }: { m?: MeasurementSummary; color: SimColor; c: ControlStatus; offset: number }) {
  const hist = usePoll(() => (m ? get<{ readings: Reading[] }>("/api/v1/telemetry/history", {
    measurement_key: m.measurement_key, minutes: RESPONSE_MIN, limit: 5000 }) : Promise.resolve({ readings: [] as Reading[] })), 4000, [m?.measurement_key]);
  const cmds = usePoll(() => get<Command[]>("/api/v1/control/commands", { limit: 100 }), 4000);
  const pump = c.actuators[0];
  const W = 640, H = 190, PL = 46, PR = 52, PT = 10, PB = 22;
  const end = Date.now() + offset, start = end - RESPONSE_MIN * 60_000;
  const pts = (hist.data?.readings ?? []).filter((r) => r.valid && r.value !== null).map((r) => ({ t: new Date(r.ts).getTime(), v: r.value as number }));
  const t = m?.target;
  const range = m ? chartRange(pts.map((p) => p.v), t ? [t.target - 1.5 * t.tolerance, t.target + 1.5 * t.tolerance] : [], minSpanFor(m)) : null;
  const sp = setpointSeries((cmds.data ?? []).filter((x) => !pump || x.actuator_id === pump.actuator_id), pump?.current_value ?? null, start, end);
  const pLo = pump?.allowed_min ?? Math.min(...sp.points.map((p) => p.v), 0);
  const pHi = pump?.allowed_max ?? Math.max(...sp.points.map((p) => p.v), 1);
  const X = (ms: number) => PL + ((ms - start) / (end - start)) * (W - PL - PR);
  const Y = (v: number) => (range ? PT + (1 - (v - range[0]) / (range[1] - range[0])) * (H - PT - PB) : 0);
  const YP = (v: number) => PT + (1 - (v - pLo) / (pHi - pLo || 1)) * (H - PT - PB);
  let line = "";
  let prev = 0;
  pts.forEach((p) => { line += `${!line || p.t - prev > 15_000 ? "M" : "L"} ${X(p.t).toFixed(1)} ${Y(p.v).toFixed(1)} `; prev = p.t; });
  let step = "";
  sp.points.forEach((p, i) => { step += i === 0 ? `M ${X(p.t).toFixed(1)} ${YP(p.v).toFixed(1)} ` : `H ${X(p.t).toFixed(1)} V ${YP(p.v).toFixed(1)} `; });
  return (
    <article className="card stack" data-testid="response-chart">
      <header className="card-head">
        <div><h3 style={{ margin: 0 }}>Feedback response ({RESPONSE_MIN} min)</h3>
          <p className="card-sub">How each pump change (amber steps) moved {m?.display_name ?? "the regulated measurement"} (blue line)</p></div>
        <div className="legend">
          <span><span className="swatch" style={{ background: color.main }} />{m?.display_name} ({m?.unit}) {range ? `${num(range[0], 1)}–${num(range[1], 1)}` : ""}</span>
          <span><span className="swatch" style={{ background: "#D97706" }} />{pump?.display_name ?? "pump"} setpoint ({pump?.command_units}) {pLo}–{pHi}</span>
        </div>
      </header>
      <div className="chart-box">
        {!m || !range ? <div className="empty small">No readings in the last {RESPONSE_MIN} minutes.</div> : (
          <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: 200 }} role="img" aria-label="Regulated measurement and pump setpoint over time">
            {t && <rect x={PL} width={W - PL - PR} y={Y(t.target + t.tolerance)} height={Y(t.target - t.tolerance) - Y(t.target + t.tolerance)}
              fill={color.container} opacity="0.8" />}
            {t && <line x1={PL} x2={W - PR} y1={Y(t.target)} y2={Y(t.target)} stroke={color.main} strokeDasharray="4 4" opacity="0.6" />}
            {sp.changes.map((ch) => (
              <g key={ch.t}>
                <line x1={X(ch.t)} x2={X(ch.t)} y1={PT} y2={H - PB} stroke="#16A34A" strokeDasharray="3 3" opacity="0.7" />
                <text x={X(ch.t) + 3} y={PT + 10} fontSize="10" fill="#15803D" fontFamily="Space Mono, monospace">
                  {ch.prev !== null ? signed(ch.v - ch.prev, 1) : num(ch.v, 1)}</text>
              </g>
            ))}
            {step && <path d={step} fill="none" stroke="#D97706" strokeWidth="2.5" />}
            {line && <path d={line} fill="none" stroke={color.main} strokeWidth="2" strokeLinejoin="round" />}
            <text x={PL - 6} y={PT + 8} textAnchor="end" fontSize="10" fill={color.on} fontFamily="Space Mono, monospace">{num(range[1], 1)}</text>
            <text x={PL - 6} y={H - PB} textAnchor="end" fontSize="10" fill={color.on} fontFamily="Space Mono, monospace">{num(range[0], 1)}</text>
            <text x={W - PR + 6} y={PT + 8} fontSize="10" fill="#78350F" fontFamily="Space Mono, monospace">{pHi}</text>
            <text x={W - PR + 6} y={H - PB} fontSize="10" fill="#78350F" fontFamily="Space Mono, monospace">{pLo}</text>
            <text x={PL} y={H - 6} fontSize="10" fill="#707973" fontFamily="Space Mono, monospace">-{RESPONSE_MIN}m</text>
            <text x={W - PR} y={H - 6} textAnchor="end" fontSize="10" fill="#707973" fontFamily="Space Mono, monospace">now</text>
          </svg>
        )}
      </div>
      <span className="small muted">Shaded band = target ± tolerance. Green dashed lines = pump changes acknowledged by the device (value = size of the step).</span>
    </article>
  );
}

// ---- loop history -------------------------------------------------------------------------------------
const KIND_ICON: Record<string, [IconName, string]> = {
  feedback: ["hub", "#0284C7"], awaiting_approval: ["schedule", LOOP.warning], approval: ["check_circle", LOOP.command],
  rejected: ["cancel", "#64748B"], expired: ["schedule", "#64748B"], blocked: ["block", LOOP.warning],
  command: ["send", LOOP.command], ack: ["check_circle", LOOP.command], verification: ["check_circle", LOOP.command],
  fault: ["warning", LOOP.error], estop: ["emergency_home", LOOP.error], reset: ["restart_alt", "#64748B"],
};

export function LoopHistory({ entries }: { entries: TraceEntry[] }) {
  const episodes = groupEpisodes(entries).slice(0, 30);
  return (
    <article className="card stack" data-testid="loop-history">
      <header className="card-head">
        <div><h2 style={{ margin: 0 }}>Loop history: what the feedback changed</h2>
          <p className="card-sub">Newest first. Each change is one episode: feedback → decision → approval → command → device → verification.</p></div>
        <span className="small muted">since the backend started · full record in Control and Event log</span>
      </header>
      {!episodes.length && <p className="small muted">No loop cycles yet.</p>}
      <ul className="sim-history">
        {episodes.map((ep) => {
          if (!ep.proposalId) {
            const e = ep.entries[0];
            const [ic, col] = KIND_ICON[e.kind] ?? ["hub", "#64748B"];
            const [label, tone] = e.kind === "feedback" ? decisionText(e.output?.code) : [e.text, "neutral"];
            return (
              <li key={ep.key} className="sim-hist-row">
                <span className="sim-hist-icon" style={{ color: col }}><Icon name={ic} /></span>
                <div className="sim-hist-body">
                  <div className="row"><span className="mono small muted">{clock(e.at)}{e.count > 1 ? `–${clock(e.last_at)}` : ""}</span>
                    <span className={`vital-status ${tone}`}>{label}</span>
                    {e.count > 1 && <span className="chip neutral">×{e.count} cycles</span>}</div>
                  {e.kind === "feedback" ? <div className="small muted">{inputParts(e).join(" · ")}</div> : null}
                </div>
              </li>
            );
          }
          const s = episodeSummary(ep);
          const fb = ep.entries.find((x) => x.kind === "feedback");
          return (
            <li key={ep.key} className={`sim-episode tone-${s.tone}`}>
              <div className="row">
                <span className="mono small muted">{clock(ep.entries[0].at)}</span>
                <strong className="mono">{s.change || "proposed change"}</strong>
                <span className={`vital-status ${s.tone}`}>{s.status}</span>
              </div>
              {fb && <div className="small"><strong>Feedback sent:</strong> {inputParts(fb).join(" · ")}</div>}
              {fb?.output && <div className="small"><strong>Decision:</strong> {fb.output.reason}</div>}
              <ol className="sim-chain">
                {ep.entries.filter((x) => x.kind !== "feedback").map((e) => {
                  const [ic, col] = KIND_ICON[e.kind] ?? ["hub", "#64748B"];
                  return <li key={e.id}><span style={{ color: col }}><Icon name={ic} /></span><span className="mono muted">{clock(e.at)}</span> {e.text}</li>;
                })}
              </ol>
            </li>
          );
        })}
      </ul>
    </article>
  );
}

// ---- operator approval switch -----------------------------------------------------------------------
function ApprovalModeCard({ c, onDone }: { c: ControlStatus; onDone: () => void }) {
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const allSimulated = c.actuators.filter((a) => a.enabled).every((a) => a.simulated);
  const required = c.require_operator_approval;
  const locked = c.state === "ACTUATING" || c.state === "VERIFYING" || (required && !allSimulated);
  const toggle = async () => {
    setBusy(true);
    setError(undefined);
    try { await post("/api/v1/control/approval-mode", { require_operator_approval: !required }); }
    catch (e) { setError((e as ApiError).message); }
    finally { setBusy(false); onDone(); }
  };
  return (
    <div className="card" data-testid="approval-mode-card">
      <div className="toggle-card">
        <div className="col" style={{ gap: 4 }}>
          <span className="vital-title" style={{ fontSize: 16 }}>Operator approval</span>
          <span className="small muted" id="approval-desc">{required
            ? "Each proposed pump change waits for Approve. Switch off to watch the loop close by itself."
            : "Off: proposed changes are sent automatically after the safety checks (allowed because every actuator is simulated)."}</span>
        </div>
        <button type="button" role="switch" aria-checked={required} aria-label="Operator approval" aria-describedby="approval-desc"
          className="switch" onClick={toggle} disabled={busy || locked}><span className="thumb" /></button>
      </div>
      {required && !allSimulated && <p className="small muted" style={{ margin: "8px 0 0" }}>Locked on: physical actuators always need approval.</p>}
      {error && <div className="error small" style={{ marginTop: 8 }}>{error}</div>}
    </div>
  );
}

// ---- page -------------------------------------------------------------------------------------------------
export default function SimulatorPage() {
  const system = useSystem();
  const analytics = usePoll(() => get<AnalyticsSummary>("/api/v1/analytics/summary"), 2000);
  const trace = usePoll<TraceResp>(async () => {
    const t0 = Date.now();
    const r = await get<{ entries: TraceEntry[]; server_time: string }>("/api/v1/control/trace", { limit: 160 });
    return { entries: r.entries, offset: new Date(r.server_time).getTime() - (t0 + Date.now()) / 2 };
  }, 2000);
  const recent = usePoll(() => get<{ readings: Reading[] }>("/api/v1/telemetry/history", { minutes: 2, limit: 5000 }), 2500);
  const scenario = usePoll(() => get<{ scenario: string }>("/api/v1/simulation/scenario"), 4000);
  const [running, setRunning] = useState(() => !prefersReducedMotion());
  const [scnError, setScnError] = useState<string>();
  const s = system.data;
  const a = analytics.data;
  const entries = trace.data?.entries ?? [];
  const offset = trace.data?.offset ?? 0;
  const byKey = useMemo(() => {
    const map = new Map<string, Reading[]>();
    for (const r of recent.data?.readings ?? []) {
      const list = map.get(r.measurement_key) ?? [];
      list.push(r);
      map.set(r.measurement_key, list);
    }
    return map;
  }, [recent.data]);
  if (!s) return system.loading ? <Loading what="system status" /> : <ErrorBox error={system.error} />;
  const c = s.control;
  const ms = Object.values(a?.measurements ?? {});
  const colors = ms.map((m, i) => simColor(m.measurement_key, m.display_name, i));
  const regulated = new Set((c.rules ?? []).filter((r) => r.enabled).map((r) => r.measurement_key));
  const primaryIdx = Math.max(0, ms.findIndex((m) => regulated.has(m.measurement_key)));
  const primary = ms[primaryIdx];
  const fb = entries.find((e) => e.kind === "feedback");
  const lastCommand = entries.find((e) => e.kind === "command");
  const latestEpisode = groupEpisodes(entries).find((ep) => ep.proposalId);
  const engine = engineStatus(c, fb);
  const refresh = () => { system.refresh(); trace.refresh(); analytics.refresh(); };
  const setScenario = async (id: string, onRegulated?: boolean) => {
    setScnError(undefined);
    try { await post("/api/v1/simulation/scenario", { scenario: id, target_measurement: onRegulated && primary ? primary.measurement_key : null }); }
    catch (e) { setScnError((e as ApiError).message); }
    scenario.refresh();
  };
  const activeScenario = SCENARIOS.find((x) => x.id === scenario.data?.scenario);
  return (
    <div className={`sim-page ${running ? "" : "sim-paused"}`}>
      <section className="sim-hero">
        <div className="sim-hero-top">
          <div>
            <h1 className="sim-hero-title"><Icon name="animation" className="lg" /> Closed-loop simulator</h1>
            <p className="sim-hero-sub">Animated view of the running system. Particles move with the real pump setting, packets show sensor
              feedback going to the decision engine and commands going back to the pump. All values are SIMULATED.</p>
          </div>
          <div className="row">
            <button type="button" className="sim-hero-btn" onClick={() => setRunning(!running)} aria-pressed={!running}>
              <Icon name={running ? "pause" : "play_arrow"} />{running ? "Pause animation" : "Resume animation"}</button>
            <span className={`chip ${engine.tone === "success" ? "success" : engine.tone === "warning" ? "warning" : engine.tone === "error" ? "error" : "neutral"}`}
              role="status" data-testid="sim-engine-chip"><span className={`dot ${engine.tone === "neutral" ? "" : engine.tone}`} />{engine.text}</span>
          </div>
        </div>
        <nav className="sim-scenarios" aria-label="Simulator scenarios">
          <span className="sim-scn-label">Disturbance:</span>
          {SCENARIOS.map((x) => (
            <button key={x.id} type="button" className={`sim-scn ${scenario.data?.scenario === x.id ? "active" : ""}`}
              aria-pressed={scenario.data?.scenario === x.id} title={x.note} onClick={() => setScenario(x.id, x.onRegulated)}>{x.label}</button>
          ))}
        </nav>
        <p className="sim-hero-note">{activeScenario ? `${activeScenario.label}: ${activeScenario.note}` : "Scenario: " + (scenario.data?.scenario ?? "—")}
          {" · the scenario changes what the virtual ESP32 sends; the loop reacts to it like real data"}{scnError ? ` · ${scnError}` : ""}</p>
      </section>

      <ErrorBox error={analytics.error ?? trace.error} />

      <section className="sim-vars" aria-label="Simulated variables">
        {a ? ms.map((m, i) => (
          <SimVarCard key={m.measurement_key} m={m} color={colors[i]} readings={byKey.get(m.measurement_key) ?? []}
            running={running} offset={offset} regulated={regulated.has(m.measurement_key)} />
        )) : <Loading what="sensor readings" />}
      </section>

      <article className="card stack">
        <header className="card-head">
          <div><h2 style={{ margin: 0 }}>Microfluidic motion</h2>
            <p className="card-sub">Pump → inlet → tissue chip on the heater plate → outlet sensors → decision engine → back to the pump</p></div>
          <div className="legend">
            {ms.map((m, i) => <span key={m.measurement_key}><span className="sim-dot" style={{ background: colors[i].main }} />{m.display_name}</span>)}
            <span><span className="sim-dot" style={{ background: LOOP.command }} />command to pump</span>
          </div>
        </header>
        <div className="sim-stage">
          <ChipStage measurements={ms} control={c} feedback={fb} lastCommand={lastCommand} running={running} />
        </div>
        <footer className="sim-stage-foot">
          <span className={`vital-status ${engine.tone}`}>{engine.text}</span>
          <span className="small">{fb ? fb.output?.reason : "Waiting for the first loop cycle."}</span>
        </footer>
      </article>

      <div className="split">
        <div className="col">
          <CycleCard c={c} fb={fb} episode={latestEpisode} />
          <ResponseChart m={primary} color={colors[primaryIdx] ?? simColor("x")} c={c} offset={offset} />
        </div>
        <aside className="col">
          {c.active_proposal?.status === "awaiting_approval" && <ApprovalCard p={c.active_proposal} c={c} onDone={refresh} />}
          <ApprovalModeCard c={c} onDone={refresh} />
          <LoopToggle c={c} onDone={refresh} />
          <div className="card small muted">
            The decision engine uses transparent rules with a baseline trend forecast, not a trained AI model. Models from
            AI training are advisory and are not part of this loop. Targets and limits here are demo placeholders.
          </div>
        </aside>
      </div>

      <LoopHistory entries={entries} />
    </div>
  );
}
