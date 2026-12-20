import { useEffect, useState } from "react";
import { Badge } from "../components/Badges";
import { ErrorBox, Loading } from "../components/States";
import { ApiError, get, post } from "../services/api";
import { fmtDateTime } from "../services/format";
import { usePoll } from "../services/usePoll";

interface ConfigResp {
  version_id: number; hash: string; config: any; warnings: string[]; live_control_blockers: string[]; raw_yaml: string;
}
interface Report { valid: boolean; errors: { loc: string; msg: string }[]; warnings: string[]; live_control_blockers: string[] }

export default function ConfigPage() {
  const cfg = usePoll(() => get<ConfigResp>("/api/v1/config"), 0);
  const versions = usePoll(() => get<any[]>("/api/v1/config/versions"), 0);
  const [text, setText] = useState("");
  const [report, setReport] = useState<Report>();
  const [msg, setMsg] = useState<string>();
  const [tab, setTab] = useState("inventory");
  useEffect(() => { if (cfg.data && !text) setText(cfg.data.raw_yaml); }, [cfg.data, text]);
  if (cfg.loading && !cfg.data) return <Loading what="configuration" />;
  const c = cfg.data?.config;
  const validate = async () => { setMsg(undefined); setReport(await post<Report>("/api/v1/config/validate", { yaml: text })); };
  const apply = async () => {
    setMsg(undefined);
    try {
      const r = await post<any>("/api/v1/config/apply", { yaml: text });
      setMsg(`Applied as version ${r.version_id}`);
      setReport(r);
      cfg.refresh(); versions.refresh();
    } catch (e) {
      setMsg((e as ApiError).message);
    }
  };
  return (
    <>
      <h1>Configuration</h1>
      <ErrorBox error={cfg.error} />
      {c && <p className="muted">{c.config_name} · version {cfg.data?.version_id} · hash {cfg.data?.hash.slice(0, 12)}</p>}
      {cfg.data?.warnings.map((w) => <div key={w} className="small"><Badge value="warning" /> {w}</div>)}
      <div className="tabs" style={{ marginTop: 10 }}>
        {["inventory", "editor", "versions"].map((t) => <button key={t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>{t}</button>)}
      </div>
      {tab === "inventory" && c && (
        <>
          <div className="panel"><h2>Devices</h2><table><thead><tr><th>ID</th><th>Board</th><th>Connection</th><th>Firmware</th><th>Heartbeat</th></tr></thead>
            <tbody>{c.devices.map((d: any) => <tr key={d.device_id}><td>{d.device_id} {d.simulated && <Badge value="simulated" label="virtual" />}</td><td>{d.board}</td><td>{d.connection_type}</td><td>{d.firmware_version}</td><td>{d.heartbeat_interval_s}s</td></tr>)}</tbody></table></div>
          <div className="panel"><h2>Sensors</h2><div className="table-wrap"><table><thead><tr><th>ID</th><th>Measurement</th><th>Unit</th><th>Model</th><th>Interface</th><th>Interval</th><th>Calibration</th><th>Enabled</th><th>Source</th></tr></thead>
            <tbody>{c.sensors.map((s: any) => <tr key={s.sensor_id}><td>{s.sensor_id}</td><td>{s.measurement_key}</td><td>{s.unit}</td><td>{s.model}</td><td>{s.interface}</td><td>{s.sampling_interval_s}s</td><td>{s.calibration_reference}</td><td>{s.enabled ? "yes" : "no"}</td><td>{s.source}</td></tr>)}</tbody></table></div></div>
          <div className="panel"><h2>Actuators</h2><div className="table-wrap"><table><thead><tr><th>ID</th><th>Type</th><th>Units</th><th>Range</th><th>Max step</th><th>Safe state</th><th>Verified</th></tr></thead>
            <tbody>{c.actuators.map((a: any) => <tr key={a.actuator_id}><td>{a.actuator_id}</td><td>{a.type}</td><td>{a.command_units}</td><td>{a.allowed_min ?? "—"} – {a.allowed_max ?? "—"}</td><td>{a.max_change_per_command ?? "—"}</td><td>{a.safe_state ?? "NOT CONFIGURED"}</td><td>hw {a.hardware_verified ? "✓" : "✗"} · safe {a.safe_state_verified ? "✓" : "✗"}</td></tr>)}</tbody></table></div></div>
          <div className="panel"><h2>Experiment profile</h2>
            <dl className="kv"><dt>Profile</dt><dd>{c.experiment_profile.name} v{c.experiment_profile.version} {c.experiment_profile.demo_only && <Badge value="warning" label="demo only" />}</dd>
              <dt>Owner</dt><dd>{c.experiment_profile.owner}</dd><dt>Approved by</dt><dd>{c.experiment_profile.approved_by ?? "not approved"}</dd>
              <dt>Targets</dt><dd>{Object.entries(c.experiment_profile.targets).map(([k, t]: any) => <div key={k}>{k}: {t.target} ± {t.tolerance} <span className="muted">({t.basis})</span></div>)}</dd>
              <dt>Allowed modes</dt><dd>{c.experiment_profile.allowed_modes.join(", ")}</dd></dl></div>
        </>
      )}
      {tab === "editor" && (
        <div className="panel">
          <p className="small muted">Edit the YAML, validate, then apply. Applying creates a new configuration version and is recorded in the audit log.</p>
          <textarea rows={28} value={text} onChange={(e) => { setText(e.target.value); setReport(undefined); }} spellCheck={false} />
          <div className="row" style={{ marginTop: 8 }}>
            <button onClick={validate}>Validate</button>
            <button className="primary" disabled={!report?.valid} onClick={apply}>Apply</button>
            <button onClick={() => { setText(cfg.data?.raw_yaml ?? ""); setReport(undefined); }}>Revert</button>
            {msg && <span>{msg}</span>}
          </div>
          {report && (
            <div style={{ marginTop: 8 }}>
              <Badge color={report.valid ? "green" : "red"} label={report.valid ? "valid" : "invalid"} />
              {report.errors.map((e, i) => <div key={i} className="small error">{e.loc}: {e.msg}</div>)}
              {report.warnings.map((w) => <div key={w} className="small">⚠ {w}</div>)}
            </div>
          )}
        </div>
      )}
      {tab === "versions" && (
        <div className="panel"><table><thead><tr><th>ID</th><th>Name</th><th>Source</th><th>By</th><th>When</th><th></th></tr></thead>
          <tbody>{versions.data?.map((v) => <tr key={v.id}><td>{v.id}</td><td>{v.name}</td><td className="small">{v.source}</td><td>{v.created_by}</td><td className="small">{fmtDateTime(v.created_at)}</td><td>{v.active && <Badge value="ok" label="active" />}</td></tr>)}</tbody></table></div>
      )}
    </>
  );
}
