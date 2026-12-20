import { useState } from "react";
import { Badge, ModeBadge, StateBadge } from "../components/Badges";
import { Empty, ErrorBox, Loading } from "../components/States";
import { ApiError, get, post } from "../services/api";
import { fmtNum, fmtTime } from "../services/format";
import { usePoll } from "../services/usePoll";
import type { Command, ControlStatus, Proposal } from "../types";

const SCENARIOS = ["normal", "gradual_drift", "sudden_spike", "sensor_disconnected", "stale_data", "noisy_sensor",
  "actuator_timeout", "device_offline"];

function useAction(refresh: () => void) {
  const [msg, setMsg] = useState<{ ok: boolean; text: string; violations?: string[] }>();
  const run = async (fn: () => Promise<unknown>, okText: string) => {
    setMsg(undefined);
    try {
      await fn();
      setMsg({ ok: true, text: okText });
    } catch (e) {
      const err = e as ApiError;
      setMsg({ ok: false, text: err.message, violations: err.violations });
    }
    refresh();
  };
  return { msg, run };
}

export function ProposalCard({ p, onApprove, onReject }: { p: Proposal; onApprove: () => void; onReject: () => void }) {
  return (
    <div className="panel" data-testid="proposal">
      <div className="row"><h3>Proposed adjustment</h3><Badge value={p.status} /><span className="small muted">created {fmtTime(p.created_at)} · expires {fmtTime(p.expires_at)}</span></div>
      <p><strong>{p.actuator_id}: {fmtNum(p.current_value, 2)} → {fmtNum(p.proposed_value, 2)}</strong></p>
      <p>{p.reason}</p>
      <p className="small"><strong>Expected effect:</strong> {p.expected_effect}</p>
      <p className="small muted"><strong>Uncertainty:</strong> {p.uncertainty}</p>
      <details className="small"><summary>Evidence and version</summary>
        <p className="muted">{p.rule_or_model_version}</p>
        <pre className="log">{JSON.stringify(p.evidence, null, 2)}</pre>
      </details>
      {p.status === "awaiting_approval" && (
        <div className="row" style={{ marginTop: 8 }}>
          <button className="primary" onClick={onApprove}>Approve and send</button>
          <button onClick={onReject}>Reject</button>
        </div>
      )}
    </div>
  );
}

export default function ControlPage() {
  const status = usePoll(() => get<ControlStatus>("/api/v1/control/status"), 1500);
  const commands = usePoll(() => get<Command[]>("/api/v1/control/commands", { limit: 30 }), 3000);
  const proposals = usePoll(() => get<Proposal[]>("/api/v1/control/proposals", { limit: 30 }), 3000);
  const scenario = usePoll(() => get<{ scenario: string }>("/api/v1/simulation/scenario"), 5000);
  const refresh = () => { status.refresh(); commands.refresh(); proposals.refresh(); scenario.refresh(); };
  const { msg, run } = useAction(refresh);
  const [manual, setManual] = useState<Record<string, string>>({});
  const s = status.data;
  if (status.loading && !s) return <Loading what="control status" />;
  if (!s) return <ErrorBox error={status.error} />;

  return (
    <>
      <h1>Control</h1>
      <ErrorBox error={status.error} />
      {msg && (
        <div className={`banner ${msg.ok ? "sim" : "danger"}`} role="status">
          {msg.text}
          {msg.violations?.length ? <ul>{msg.violations.map((v) => <li key={v}>{v}</li>)}</ul> : null}
        </div>
      )}
      <div className="grid wide">
        <div className="panel">
          <h2>State</h2>
          <div className="row"><ModeBadge mode={s.mode} /><StateBadge state={s.state} /></div>
          <div className="row" style={{ marginTop: 8 }}>
            <label className="inline">Mode
              <select value={s.mode} onChange={(e) => run(() => post("/api/v1/control/mode", { mode: e.target.value }), `Mode set to ${e.target.value}`)}>
                {s.allowed_modes.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </label>
            <button onClick={() => run(() => post("/api/v1/control/proposals"), "Rules evaluated")}>Evaluate rules now</button>
          </div>
          {s.state === "FAULT" && <button style={{ marginTop: 8 }} onClick={() => {
            const reason = window.prompt("Reason / what was checked before resetting the fault?");
            if (reason) run(() => post("/api/v1/control/fault/reset", { reason }), "Fault reset");
          }}>Reset fault…</button>}
          {s.estop && <button style={{ marginTop: 8 }} onClick={() => {
            const reason = window.prompt("Reason for resetting the emergency stop (what was verified)?");
            if (reason) run(() => post("/api/v1/control/emergency-stop/reset", { reason }), "Emergency stop reset");
          }}>Reset emergency stop…</button>}
          <p className="small muted">Approval {s.require_operator_approval ? "required" : "not required"} for rule proposals.</p>
          {s.live_control_blockers.length > 0 && (
            <details className="small"><summary>Physical automatic control is blocked ({s.live_control_blockers.length} reasons)</summary>
              <ul>{s.live_control_blockers.map((b) => <li key={b}>{b}</li>)}</ul></details>
          )}
          <h3 style={{ marginTop: 10 }}>Last decisions</h3>
          {Object.entries(s.last_decisions).map(([rule, d]) => (
            <div key={rule} className="small"><Badge color={d.action === "propose" ? "amber" : "grey"} label={d.action} /> <strong>{rule}</strong>: {d.reason}</div>
          ))}
        </div>
        <div className="panel">
          <h2>Simulator scenario</h2>
          <p className="small muted">Changes what the virtual ESP32 sends. SIMULATED only.</p>
          <div className="row">
            {SCENARIOS.map((sc) => (
              <button key={sc} className={scenario.data?.scenario === sc ? "primary" : ""}
                onClick={() => run(() => post("/api/v1/simulation/scenario", { scenario: sc }), `Scenario: ${sc}`)}>{sc.replace(/_/g, " ")}</button>
            ))}
          </div>
          {s.verify && <p className="small">Verifying {s.verify.measurement_key}: error before {fmtNum(s.verify.error_before, 2)}, due {fmtTime(s.verify.due_at)}</p>}
        </div>
      </div>

      {s.active_proposal ? (
        <ProposalCard p={s.active_proposal}
          onApprove={() => run(() => post("/api/v1/control/approve", { proposal_id: s.active_proposal!.id }), "Approved; command sent")}
          onReject={() => run(() => post("/api/v1/control/reject", { proposal_id: s.active_proposal!.id }), "Proposal rejected")} />
      ) : <div className="panel"><Empty>No proposal awaiting a decision.</Empty></div>}

      <div className="panel">
        <h2>Actuators</h2>
        <div className="table-wrap"><table>
          <thead><tr><th>Actuator</th><th>Current</th><th>Range / max step</th><th>Status</th><th>Manual setting</th></tr></thead>
          <tbody>
            {s.actuators.map((a) => (
              <tr key={a.actuator_id}>
                <td>{a.display_name}<div className="small muted">{a.actuator_id} · {a.model}</div></td>
                <td>{fmtNum(a.current_value, 2)} {a.command_units}</td>
                <td className="small">{a.allowed_min ?? "NOT CONFIGURED"} – {a.allowed_max ?? "NOT CONFIGURED"} · step {a.max_change_per_command ?? "—"}<div className="muted">{a.limits_basis}</div></td>
                <td className="row">
                  {a.simulated ? <Badge value="simulated" label="simulated" /> : <Badge color={a.hardware_verified ? "green" : "red"} label={a.hardware_verified ? "hw verified" : "hw NOT verified"} />}
                  {!a.enabled && <Badge value="disabled" />}{a.busy && <Badge value="sent" label="busy" />}
                </td>
                <td>
                  <div className="row">
                    <input type="number" style={{ width: 90 }} value={manual[a.actuator_id] ?? ""} onChange={(e) => setManual({ ...manual, [a.actuator_id]: e.target.value })} />
                    <button disabled={manual[a.actuator_id] === undefined || manual[a.actuator_id] === ""}
                      onClick={() => run(() => post("/api/v1/control/proposals", { actuator_id: a.actuator_id, value: Number(manual[a.actuator_id]), note: "manual dashboard command" }), "Manual command sent")}>Send</button>
                  </div>
                  <div className="small muted">Passes the same safety limits.</div>
                </td>
              </tr>
            ))}
          </tbody>
        </table></div>
      </div>

      <div className="panel">
        <h2>Command history</h2>
        {!commands.data?.length ? <Empty>No commands yet.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Command</th><th>By / approved</th><th>Ack</th><th>Result</th><th>Verification</th></tr></thead>
            <tbody>{commands.data.map((c) => (
              <tr key={c.id}>
                <td className="small">{fmtTime(c.created_at)}</td>
                <td>{c.command_type} {c.actuator_id} {fmtNum(c.previous_value, 2)} → {fmtNum(c.value, 2)} {c.units} {c.simulated && <Badge value="simulated" label="sim" />}</td>
                <td className="small">{c.requested_by}<br /><span className="muted">{c.approved_by ?? "—"}</span></td>
                <td className="small">{c.ack_status ?? "—"} {c.acknowledged_at ? fmtTime(c.acknowledged_at) : ""}<div className="muted">{c.ack_detail}</div></td>
                <td><Badge value={c.result} />{c.fault && <div className="small error">{c.fault}</div>}</td>
                <td className="small">{c.verification ? c.verification.message : "—"}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </div>

      <div className="panel">
        <h2>Proposal history</h2>
        {!proposals.data?.length ? <Empty>No proposals yet.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Proposal</th><th>Status</th><th>Decided by</th></tr></thead>
            <tbody>{proposals.data.map((p) => (
              <tr key={p.id}><td className="small">{fmtTime(p.created_at)}</td><td className="small">{p.reason}</td><td><Badge value={p.status} /></td><td className="small">{p.decided_by ?? "—"}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </div>

      <div className="panel">
        <h2>State history</h2>
        {s.history.map((h, i) => <div key={i} className="small"><span className="muted">{fmtTime(h.at)}</span> {h.from} → <strong>{h.to}</strong>: {h.reason}</div>)}
      </div>
    </>
  );
}
