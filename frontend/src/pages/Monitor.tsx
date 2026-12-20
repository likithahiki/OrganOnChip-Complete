import { useMemo, useState } from "react";
import { Icon, measurementIcon } from "../components/Icon";
import { ErrorBox, Loading } from "../components/States";
import { ApiError, get, post } from "../services/api";
import { usePoll } from "../services/usePoll";
import { useSystem } from "../state/SystemContext";
import type { Actuator, AlertRow, AnalyticsSummary, Command, ControlStatus, MeasurementSummary, Proposal, Reading, SystemStatus } from "../types";
import {
  ageSeconds, bucketSeries, chartRange, fmt, loopEnabled, loopOffMode, loopOnMode, minSpanFor, pct, proposalStatus,
  proposalText, round, shortAge, targetStep, vitalView,
} from "../monitor/status";

const BUCKETS = 120;
const WINDOW_MIN = 30;

function timeOf(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—";
}

// ---- vitals ------------------------------------------------------------------------------
export function VitalCard({ m, regulated }: { m: MeasurementSummary; regulated: boolean }) {
  const v = vitalView(m, regulated);
  const source = m.latest?.source;
  return (
    <article className="card vital" data-testid={`vital-${m.measurement_key}`}>
      <header className="vital-head">
        <div className="vital-title" title={m.display_name}><Icon name={measurementIcon(m.measurement_key, m.display_name)} className="lg" />
          <span className="vital-name">{m.display_name}</span></div>
      </header>
      <div className="vital-body">
        <span className={`vital-value ${v.dim ? "dim" : ""}`} aria-label={v.valueText}>{v.numberText}
          {v.value !== null && <span className="vital-unit"> {v.unit}</span>}</span>
        <span className={`vital-status ${v.tone}`}>{v.status}</span>
      </div>
      <div className="meter" aria-hidden>
        {v.scale && v.band && (
          <div className="band" style={{ left: `${pct(v.band.lo, v.scale.lo, v.scale.hi)}%`,
            width: `${pct(v.band.hi, v.scale.lo, v.scale.hi) - pct(v.band.lo, v.scale.lo, v.scale.hi)}%` }} />
        )}
        {v.scale && v.value !== null && <div className={`fill ${v.fillTone}`} style={{ width: `${pct(v.value, v.scale.lo, v.scale.hi)}%` }} />}
      </div>
      <div className="vital-foot">
        <span className="vital-target-line">
          <span className="vital-target">{v.targetText}</span>
          {regulated && <span className="vital-status secondary">Rule-regulated</span>}
        </span>
        <span className={`chip ${source === "live" ? "success" : source ? "sim" : "neutral"}`}>
          {source === "simulated" ? "SIMULATED" : source === "replay" ? "REPLAY" : source === "live" ? "LIVE" : "NO DATA"}
          {m.latest?.age_s !== undefined && m.latest?.age_s !== null ? ` · ${shortAge(m.latest.age_s)}` : ""}
        </span>
      </div>
    </article>
  );
}

// ---- closed-loop pipeline + trend ------------------------------------------------------------
function stepClass(index: number, c: ControlStatus): string {
  if (c.estop || c.state === "FAULT") return index === 4 ? "fault" : "";
  if (c.state === "AWAITING_APPROVAL" || c.state === "PROPOSAL_PENDING") return index === 3 ? "pending" : "";
  if (c.state === "ACTUATING") return index === 4 ? "active" : "";
  if (c.state === "VERIFYING") return index === 1 ? "active" : "";
  if (c.mode === "monitoring" || c.mode === "manual") return index === 1 ? "active" : "";
  return index === 3 ? "active" : "";
}

function Pipeline({ s, a }: { s: SystemStatus; a?: AnalyticsSummary }) {
  const c = s.control;
  const ms = Object.values(a?.measurements ?? {});
  const sensors = ms.flatMap((m) => m.sensors).filter((x) => x.enabled);
  const fresh = sensors.filter((x) => x.status === "fresh").length;
  const device = Object.values(s.devices)[0];
  const deviceAge = ageSeconds(device?.last_seen_at, s.server_time);
  const pump = c.actuators[0];
  const model = a?.model_status;
  const steps = [
    { n: 1, icon: "sensors" as const, name: "Sensors",
      info: sensors.length ? `${fresh} of ${sensors.length} reporting fresh data` : "none configured" },
    { n: 2, icon: "memory" as const, name: device?.simulated ? "Microcontroller (virtual)" : "Microcontroller",
      info: device ? `${device.display_name} · ${device.status.replace("_", " ")}${deviceAge !== null ? ` · ${shortAge(deviceAge)} ago` : ""}` : "no device configured" },
    { n: 3, icon: "psychology" as const, name: "Analysis & decision",
      info: c.state === "AWAITING_APPROVAL" ? "Proposal awaiting approval"
        : `${model ? `${model.active_model} (${model.trained ? "trained" : "not trained"})` : "baseline rules"} + rules` },
    { n: 4, icon: "tune" as const, name: pump ? pump.display_name : "Fluid control",
      info: pump ? `${fmt(pump.current_value, 2)} ${pump.command_units}${pump.simulated ? " · SIMULATED" : pump.hardware_verified ? "" : " · hardware NOT verified"}`
        : "no actuator configured" },
  ];
  return (
    <div className="pipeline">
      {steps.map((st) => (
        <div key={st.n} className={`step ${st.n === 4 ? "pump" : ""} ${stepClass(st.n, c)}`} data-testid={`step-${st.n}`}>
          <div className="step-top"><Icon name={st.icon} className="lg" /><span className="step-num">0{st.n}</span></div>
          <span className="step-name">{st.name}</span>
          <span className="step-info">{st.info}</span>
        </div>
      ))}
    </div>
  );
}

function linePath(values: (number | null)[], lo: number, hi: number, w: number, h: number): string {
  const step = w / Math.max(1, values.length - 1);
  let d = "";
  let pen = false;
  values.forEach((v, i) => {
    if (v === null) { pen = false; return; }
    const x = i * step;
    const y = h - ((v - lo) / (hi - lo || 1)) * h;
    d += `${pen ? "L" : "M"} ${x.toFixed(1)} ${y.toFixed(1)} `;
    pen = true;
  });
  return d.trim();
}

export function StabilityChart({ primary, secondary, choices, onSecondary }: {
  primary?: MeasurementSummary; secondary?: MeasurementSummary; choices: MeasurementSummary[]; onSecondary: (k: string) => void;
}) {
  const endMs = Date.now();
  const startMs = endMs - WINDOW_MIN * 60_000;
  const load = (m?: MeasurementSummary) => () => (m ? get<{ readings: Reading[] }>("/api/v1/telemetry/history", {
    measurement_key: m.measurement_key, minutes: WINDOW_MIN, limit: 20000 }) : Promise.resolve({ readings: [] as Reading[] }));
  const hp = usePoll(load(primary), 10000, [primary?.measurement_key]);
  const hs = usePoll(load(secondary), 10000, [secondary?.measurement_key]);
  const W = 560, H = 130;
  const pv = useMemo(() => bucketSeries(hp.data?.readings ?? [], startMs, endMs, BUCKETS), [hp.data]); // eslint-disable-line
  const sv = useMemo(() => bucketSeries(hs.data?.readings ?? [], startMs, endMs, BUCKETS), [hs.data]); // eslint-disable-line
  const t = primary?.target;
  const pr = primary ? chartRange(pv, t ? [t.target - 1.5 * t.tolerance, t.target + 1.5 * t.tolerance] : [], minSpanFor(primary)) : null;
  const sr = secondary ? chartRange(sv, secondary.target ? [secondary.target.target] : [], minSpanFor(secondary)) : null;
  const lastIdx = pv.map((v, i) => (v === null ? -1 : i)).reduce((a, b) => Math.max(a, b), -1);
  const y = (v: number, r: [number, number]) => H - ((v - r[0]) / (r[1] - r[0])) * H;
  const empty = !pv.some((v) => v !== null) && !sv.some((v) => v !== null);
  return (
    <div className="trend">
      <div className="card-head">
        <span className="step-name">{WINDOW_MIN}-minute microenvironment stability</span>
        <div className="legend">
          {primary && <span><span className="swatch" style={{ background: "var(--primary)" }} />{primary.display_name} ({primary.unit}){pr ? ` ${fmt(pr[0], primary.precision)}–${fmt(pr[1], primary.precision)}` : ""}</span>}
          {secondary && <span><span className="swatch" style={{ background: "var(--secondary)" }} />
            <select aria-label="Second trend series" value={secondary.measurement_key} onChange={(e) => onSecondary(e.target.value)}
              style={{ padding: "0 4px", fontSize: 12 }}>
              {choices.map((m) => <option key={m.measurement_key} value={m.measurement_key}>{m.display_name} ({m.unit})</option>)}
            </select>
            {sr ? ` ${fmt(sr[0], secondary.precision)}–${fmt(sr[1], secondary.precision)}` : ""}</span>}
        </div>
      </div>
      <div className="chart-box">
        {empty ? <div className="empty small">No stored readings in the last {WINDOW_MIN} minutes.</div> : (
          <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: 128, overflow: "visible" }} role="img"
            aria-label={`${WINDOW_MIN}-minute trend of ${primary?.display_name ?? ""}${secondary ? ` and ${secondary.display_name}` : ""}`}>
            {t && pr && (<>
              <rect x={0} y={y(t.target + t.tolerance, pr)} width={W} height={y(t.target - t.tolerance, pr) - y(t.target + t.tolerance, pr)}
                fill="#DBE5DD" opacity={0.55} rx={2} />
              <line x1={0} x2={W} y1={y(t.target + t.tolerance, pr)} y2={y(t.target + t.tolerance, pr)} stroke="#BFC9C1" strokeDasharray="4 4" />
              <line x1={0} x2={W} y1={y(t.target - t.tolerance, pr)} y2={y(t.target - t.tolerance, pr)} stroke="#BFC9C1" strokeDasharray="4 4" />
            </>)}
            {sr && <path d={linePath(sv, sr[0], sr[1], W, H)} fill="none" stroke="#904D00" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" />}
            {pr && <path d={linePath(pv, pr[0], pr[1], W, H)} fill="none" stroke="#0F5238" strokeWidth={2.5} strokeLinecap="round" strokeLinejoin="round" />}
            {pr && lastIdx >= 0 && <circle cx={(lastIdx * W) / (BUCKETS - 1)} cy={y(pv[lastIdx]!, pr)} r={4} fill="#0F5238" />}
          </svg>
        )}
        <div className="axis-labels"><span>-{WINDOW_MIN}m</span><span>-{WINDOW_MIN / 2}m</span>
          <span>Now ({new Date(endMs).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })})</span></div>
      </div>
      <span className="small muted">Each line uses its own vertical scale (ranges shown in the legend). Shaded band = target ± tolerance. Gaps = no valid data.</span>
    </div>
  );
}

// ---- decisions log ----------------------------------------------------------------------------
function DecisionLog({ c, a }: { c: ControlStatus; a?: AnalyticsSummary }) {
  const proposals = usePoll(() => get<Proposal[]>("/api/v1/control/proposals", { limit: 6 }), 4000);
  const commands = usePoll(() => get<Command[]>("/api/v1/control/commands", { limit: 20 }), 4000);
  const last = Object.entries(c.last_decisions)[0];
  const byProposal = new Map((commands.data ?? []).filter((x) => x.proposal_id).map((x) => [x.proposal_id!, x]));
  return (
    <article className="card stack">
      <header className="card-head">
        <h3 style={{ margin: 0 }}>Recent decisions</h3>
        <span className="small muted">{c.require_operator_approval ? "Rule proposals · operator-approved" : "Rule proposals"}</span>
      </header>
      <ul className="log-list" data-testid="decision-log">
        {last && last[1].action !== "propose" && (
          <li><div className="what"><span className="when">{timeOf(last[1].at)}</span><span className="text muted">Latest check ({last[0]}): {last[1].reason}</span></div>
            <span className="status muted">No action</span></li>
        )}
        {(proposals.data ?? []).map((p) => {
          const act = c.actuators.find((x) => x.actuator_id === p.actuator_id);
          const m = p.measurement_key ? a?.measurements[p.measurement_key] : undefined;
          const [label, tone] = proposalStatus(p.status);
          const cmd = byProposal.get(p.id);
          return (
            <li key={p.id} title={cmd?.verification?.message ?? p.reason}>
              <div className="what"><span className="when">{timeOf(p.created_at)}</span>
                <span className="text">{proposalText(p, act?.display_name ?? p.actuator_id, act?.command_units ?? "", m?.display_name ?? p.measurement_key ?? "",
                  m?.unit ?? "", m?.precision ?? 2)}</span></div>
              <span className={`status vital-status ${tone}`}>{label}</span>
            </li>
          );
        })}
        {!proposals.data?.length && !last && <li><span className="muted">No decisions yet.</span></li>}
      </ul>
    </article>
  );
}

// ---- right column -------------------------------------------------------------------------------
export function ApprovalCard({ p, c, onDone }: { p: Proposal; c: ControlStatus; onDone: () => void }) {
  const [error, setError] = useState<{ msg: string; v: string[] }>();
  const act = c.actuators.find((x) => x.actuator_id === p.actuator_id);
  const run = async (path: string) => {
    setError(undefined);
    try { await post(path, { proposal_id: p.id }); } catch (e) { setError({ msg: (e as ApiError).message, v: (e as ApiError).violations }); }
    onDone();
  };
  return (
    <article className="card stack approval" data-testid="approval-card">
      <header className="card-head"><h3 style={{ margin: 0 }}>Proposed adjustment</h3><span className="chip warning">Awaiting approval</span></header>
      <div className="big">{fmt(p.current_value, 2)} → {fmt(p.proposed_value, 2)} <span className="small muted">{act?.command_units}</span></div>
      <p className="small" style={{ margin: 0 }}>{p.reason}</p>
      <p className="small muted" style={{ margin: 0 }}>{p.expected_effect}</p>
      {error && <div className="error small">{error.msg}{error.v.length ? `: ${error.v.join("; ")}` : ""}</div>}
      <div className="card-foot">
        <button onClick={() => run("/api/v1/control/reject")}>Reject</button>
        <span className="small muted">expires {timeOf(p.expires_at)}</span>
        <button className="primary" onClick={() => run("/api/v1/control/approve")}>Approve & send</button>
      </div>
    </article>
  );
}

export function LoopToggle({ c, onDone }: { c: ControlStatus; onDone: () => void }) {
  const [error, setError] = useState<{ msg: string; v: string[] }>();
  const [busy, setBusy] = useState(false);
  const on = loopEnabled(c);
  const locked = !!c.estop || c.state === "FAULT" || c.state === "ACTUATING" || c.state === "VERIFYING";
  const toggle = async () => {
    setBusy(true);
    setError(undefined);
    try { await post("/api/v1/control/mode", { mode: on ? loopOffMode(c) : loopOnMode(c) }); }
    catch (e) { setError({ msg: (e as ApiError).message, v: (e as ApiError).violations }); }
    finally { setBusy(false); onDone(); }
  };
  const desc = on
    ? `Decision rules check sensor feedback every ${c.loop_interval_s ?? "?"} s and propose ${c.actuators[0]?.display_name ?? "actuator"} changes. ${
        c.require_operator_approval ? "Each change needs operator approval." : "Changes are sent without approval."} Forecasts come from a baseline trend model, not a trained AI.`
    : `Rules are paused (${c.mode} mode). ${c.mode === "monitoring" ? "No actuator commands are sent." : "Pump changes only through the manual setpoint below."}`;
  return (
    <div className="card" data-testid="loop-toggle-card">
      <div className="toggle-card">
        <div className="col" style={{ gap: 4 }}>
          <span className="vital-title" style={{ fontSize: 16 }}>Closed-loop regulation</span>
          <span className="small muted" id="loop-desc">{desc}</span>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-describedby="loop-desc" aria-label="Closed-loop regulation"
          className="switch" onClick={toggle} disabled={busy || locked}>
          <span className="thumb" />
        </button>
      </div>
      {locked && <p className="small muted" style={{ margin: "8px 0 0" }}>Locked while {c.estop ? "the emergency stop is active" : c.state === "FAULT" ? "control is in FAULT" : "a command is in progress"}.</p>}
      {error && <div className="error small" style={{ marginTop: 8 }}>{error.msg}{error.v.length ? <ul>{error.v.map((x) => <li key={x}>{x}</li>)}</ul> : null}</div>}
    </div>
  );
}

function Stepper({ label, value, display, onStep, step, testid }: {
  label: string; value: number; display: string; onStep: (v: number) => void; step: number; testid: string;
}) {
  return (
    <div className="stepper">
      <button type="button" aria-label={`Decrease ${label}`} onClick={() => onStep(value - step)} data-testid={`${testid}-dec`}><Icon name="remove" /></button>
      <span className="val" data-testid={`${testid}-val`}>{display}</span>
      <button type="button" aria-label={`Increase ${label}`} onClick={() => onStep(value + step)} data-testid={`${testid}-inc`}><Icon name="add" /></button>
    </div>
  );
}

export function TargetsCard({ s, a, onDone }: { s: SystemStatus; a?: AnalyticsSummary; onDone: () => void }) {
  const c = s.control;
  const [draftT, setDraftT] = useState<Record<string, number>>({});
  const [draftA, setDraftA] = useState<Record<string, number>>({});
  const [result, setResult] = useState<{ ok: boolean; lines: string[] }>();
  const [busy, setBusy] = useState(false);
  const ms = Object.values(a?.measurements ?? {});
  const targeted = ms.filter((m) => m.target);
  const others = ms.filter((m) => !m.target);
  const actuators = c.actuators.filter((x) => x.enabled);
  const changedT = Object.entries(draftT).filter(([k, v]) => a?.measurements[k]?.target && Math.abs(v - a.measurements[k].target!.target) > 1e-9);
  const changedA = Object.entries(draftA).filter(([k, v]) => {
    const act = actuators.find((x) => x.actuator_id === k);
    return act && act.current_value !== null && Math.abs(v - act.current_value) > 1e-9;
  });
  const dirty = changedT.length + changedA.length > 0;

  const clampAct = (act: Actuator, v: number) => {
    let x = v;
    if (act.allowed_min !== null) x = Math.max(act.allowed_min, x);
    if (act.allowed_max !== null) x = Math.min(act.allowed_max, x);
    return round(x, 3);
  };
  const apply = async () => {
    setBusy(true);
    const lines: string[] = [];
    let ok = true;
    if (changedT.length) {
      try {
        await post("/api/v1/config/targets", { targets: Object.fromEntries(changedT.map(([k, v]) => [k, { target: v }])),
          note: "set on Monitor page" });
        lines.push(`Targets saved as a new configuration version (${changedT.map(([k, v]) => `${a?.measurements[k]?.display_name ?? k} ${v}`).join(", ")}).`);
        setDraftT({});
      } catch (e) { ok = false; lines.push(`Targets not saved: ${(e as ApiError).message}`); }
    }
    for (const [id, v] of changedA) {
      try {
        await post("/api/v1/control/proposals", { actuator_id: id, value: v, note: "manual setpoint from Monitor page" });
        lines.push(`${id}: setpoint ${v} sent (manual command, same safety limits).`);
        setDraftA((d) => { const n = { ...d }; delete n[id]; return n; });
      } catch (e) {
        ok = false;
        const err = e as ApiError;
        lines.push(`${id}: not sent: ${err.message}${err.violations.length ? ` (${err.violations.join("; ")})` : ""}`);
      }
    }
    setResult({ ok, lines });
    setBusy(false);
    onDone();
  };
  const basis = targeted[0]?.target?.basis;
  return (
    <article className="card stack" data-testid="targets-card">
      <header className="card-head">
        <div><h2 style={{ margin: 0 }}>Target parameters</h2><p className="card-sub">Bounds and setpoints for the active profile</p></div>
        <span className="chip variant">{s.profile?.name ?? "No profile"}</span>
      </header>
      <div className="col" style={{ gap: 16 }}>
        {targeted.map((m) => {
          const t = m.target!;
          const v = draftT[m.measurement_key] ?? t.target;
          const step = targetStep(t.tolerance, m.precision);
          return (
            <div key={m.measurement_key} className={`param ${draftT[m.measurement_key] !== undefined && v !== t.target ? "changed" : ""}`}>
              <div className="col" style={{ gap: 0 }}>
                <span className="param-name">{m.display_name} target</span>
                <span className="small muted">± {t.tolerance} {m.unit} tolerance · step {step}</span>
              </div>
              <Stepper label={`${m.display_name} target`} value={v} step={step} testid={`target-${m.measurement_key}`}
                display={`${fmt(v, m.precision)} ${m.unit}`} onStep={(x) => setDraftT({ ...draftT, [m.measurement_key]: round(x, m.precision) })} />
            </div>
          );
        })}
        {actuators.map((act) => {
          const cur = act.current_value;
          const v = draftA[act.actuator_id] ?? cur;
          const step = act.max_change_per_command ? Math.max(0.5, round(act.max_change_per_command / 5, 1)) : 1;
          return (
            <div key={act.actuator_id} className={`param ${draftA[act.actuator_id] !== undefined && v !== cur ? "changed" : ""}`}>
              <div className="col" style={{ gap: 0 }}>
                <span className="param-name">{act.display_name} setpoint</span>
                <span className="small muted">range {act.allowed_min ?? "?"}–{act.allowed_max ?? "?"} · max step {act.max_change_per_command ?? "?"} {act.command_units}{act.simulated ? " · SIMULATED" : ""}</span>
              </div>
              {v === null ? <span className="muted small">setting unknown</span> : (
                <Stepper label={`${act.display_name} setpoint`} value={v} step={step} testid={`setpoint-${act.actuator_id}`}
                  display={`${fmt(v, 2)} ${act.command_units}`} onStep={(x) => setDraftA({ ...draftA, [act.actuator_id]: clampAct(act, x) })} />
              )}
            </div>
          );
        })}
        {!targeted.length && !actuators.length && <p className="muted small">No targets or enabled actuators in this profile.</p>}
      </div>
      {others.length > 0 && (
        <div className="readout"><span className="muted">{others.map((m) => m.display_name).join(" & ")}</span>
          <span className="mono">{others.map((m) => `${m.latest && m.freshness !== "no_data" ? fmt(m.latest.value, m.precision) : "—"} ${m.unit}`).join(" · ")}</span></div>
      )}
      {basis && <div className="readout"><span className="muted">Target basis</span><span>{basis}</span></div>}
      {result && <div className={`small ${result.ok ? "" : "error"}`} role="status">{result.lines.map((l) => <div key={l}>{l}</div>)}</div>}
      <footer className="card-foot">
        <button type="button" disabled={!dirty || busy} onClick={() => { setDraftT({}); setDraftA({}); setResult(undefined); }}>Reset</button>
        <button type="button" className="primary" disabled={!dirty || busy} onClick={apply}>Apply changes</button>
      </footer>
    </article>
  );
}

function AlertsCard() {
  const alerts = usePoll(() => get<AlertRow[]>("/api/v1/alerts", { status: "active", limit: 5 }), 4000);
  const rows = alerts.data ?? [];
  return (
    <article className="card stack">
      <header className="card-head"><h3 style={{ margin: 0 }}>Active alerts</h3><span className="small muted">{rows.length ? `${rows.length} shown` : "none"}</span></header>
      {rows.length === 0 ? <span className="small muted">No active alerts.</span> : (
        <ul className="log-list">{rows.map((r) => (
          <li key={r.id}><span className="text small">{r.message}</span>
            <span className={`status vital-status ${r.severity === "critical" ? "error" : r.severity === "warning" ? "warning" : "neutral"}`}>{r.severity}</span></li>
        ))}</ul>
      )}
    </article>
  );
}

// ---- page -------------------------------------------------------------------------------------------
export default function MonitorPage() {
  const system = useSystem();
  const analytics = usePoll(() => get<AnalyticsSummary>("/api/v1/analytics/summary"), 2000);
  const [secondaryKey, setSecondaryKey] = useState<string>();
  const s = system.data;
  const a = analytics.data;
  if (!s) return system.loading ? <Loading what="system status" /> : <ErrorBox error={system.error} />;
  const c = s.control;
  const ms = Object.values(a?.measurements ?? {});
  const regulatedKeys = new Set((c.rules ?? []).filter((r) => r.enabled).map((r) => r.measurement_key));
  const primary = ms.find((m) => regulatedKeys.has(m.measurement_key)) ?? ms.find((m) => m.target) ?? ms[0];
  const choices = ms.filter((m) => m.measurement_key !== primary?.measurement_key);
  const secondary = choices.find((m) => m.measurement_key === secondaryKey) ?? choices.find((m) => /flow/i.test(m.measurement_key)) ?? choices[0];
  const refresh = () => { system.refresh(); analytics.refresh(); };
  return (
    <>
      <ErrorBox error={analytics.error} />
      <section aria-label="Live microenvironment sensors" className="vitals">
        {a ? ms.map((m) => <VitalCard key={m.measurement_key} m={m} regulated={regulatedKeys.has(m.measurement_key)} />)
          : <Loading what="sensor readings" />}
        {a && ms.length === 0 && <div className="card empty">No measurements configured.</div>}
      </section>
      <div className="split">
        <div className="col">
          <article className="card stack">
            <header className="card-head">
              <div><h2 style={{ margin: 0 }}>Closed-loop system</h2>
                <p className="card-sub">Sense → validate → analyse → decide → {c.require_operator_approval ? "approve → " : ""}actuate → verify</p></div>
              <span className="mono small muted" data-testid="cycle-count">Cycle #{(c.cycle_count ?? 0).toLocaleString()}</span>
            </header>
            <Pipeline s={s} a={a} />
            <StabilityChart primary={primary} secondary={secondary} choices={choices} onSecondary={setSecondaryKey} />
          </article>
          <DecisionLog c={c} a={a} />
        </div>
        <aside className="col">
          {c.active_proposal?.status === "awaiting_approval" && <ApprovalCard p={c.active_proposal} c={c} onDone={refresh} />}
          <LoopToggle c={c} onDone={refresh} />
          <TargetsCard s={s} a={a} onDone={refresh} />
          <AlertsCard />
        </aside>
      </div>
    </>
  );
}
