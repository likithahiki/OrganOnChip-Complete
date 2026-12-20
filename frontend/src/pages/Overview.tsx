import { Link } from "react-router-dom";
import { Badge, ModeBadge, SourceBadge, StateBadge } from "../components/Badges";
import { Empty, Loading } from "../components/States";
import { get } from "../services/api";
import { fmtAge, fmtDateTime, fmtNum } from "../services/format";
import { usePoll } from "../services/usePoll";
import { useSystem } from "../state/SystemContext";
import type { AlertRow, AnalyticsSummary } from "../types";

export default function OverviewPage() {
  const { data: s, loading } = useSystem();
  const alerts = usePoll(() => get<AlertRow[]>("/api/v1/alerts", { status: "active", limit: 10 }), 3000);
  const analytics = usePoll(() => get<AnalyticsSummary>("/api/v1/analytics/summary"), 3000);
  if (loading && !s) return <Loading what="system status" />;
  if (!s) return <Empty>Backend unavailable.</Empty>;
  const measurements = Object.values(analytics.data?.measurements ?? {});
  const fresh = measurements.filter((m) => m.freshness === "fresh").length;
  return (
    <>
      <h1>System overview</h1>
      <div className="grid">
        <div className="panel">
          <h3>Backend</h3>
          <Badge value="ok" label="process online" /> <span className="muted small">v{s.version}</span>
          <p className="small muted">Database: {s.database.backend} {s.database.ok ? "✓" : "✗"} · {s.database.telemetry_rows} readings stored</p>
        </div>
        <div className="panel">
          <h3>Devices</h3>
          {Object.values(s.devices).length === 0 && <span className="muted">not yet evaluated</span>}
          {Object.values(s.devices).map((d) => (
            <div key={d.device_id} className="row">
              <Badge value={d.status} /> {d.display_name}
              {d.simulated && <Badge value="simulated" label="virtual" />}
              <span className="muted small">last seen {fmtDateTime(d.last_seen_at)}</span>
            </div>
          ))}
        </div>
        <div className="panel">
          <h3>Sensors</h3>
          <div className="big">{fresh} / {measurements.length}</div>
          <span className="muted small">measurements with fresh valid data</span>
          <div className="row" style={{ marginTop: 6 }}>{s.data_sources.map((x) => <SourceBadge key={x} source={x} />)}</div>
        </div>
        <div className="panel">
          <h3>Control</h3>
          <div className="row"><ModeBadge mode={s.control.mode} /><StateBadge state={s.control.state} /></div>
          <p className="small muted">
            {s.control.require_operator_approval ? "Operator approval required." : "No approval required."}{" "}
            Physical automatic control: {s.control.live_control_blockers.length ? "blocked" : "allowed"}.
          </p>
          {s.control.active_proposal && <Link to="/control">Proposal awaiting decision →</Link>}
        </div>
        <div className="panel">
          <h3>Active alerts</h3>
          <div className="row">
            <Badge value="critical" label={`${s.alerts.critical ?? 0} critical`} />
            <Badge value="warning" label={`${s.alerts.warning ?? 0} warning`} />
            <Badge value="info" label={`${s.alerts.info ?? 0} info`} />
          </div>
        </div>
      </div>

      <div className="grid wide" style={{ marginTop: 12 }}>
        <div className="panel">
          <h2>Latest measurements</h2>
          {measurements.length === 0 ? <Empty>No measurements configured.</Empty> : (
            <table>
              <thead><tr><th>Measurement</th><th>Value</th><th>Source</th><th>Status</th><th>Updated</th></tr></thead>
              <tbody>
                {measurements.map((m) => (
                  <tr key={m.measurement_key}>
                    <td>{m.display_name}</td>
                    <td>{m.latest && m.freshness !== "no_data" ? `${fmtNum(m.latest.value, m.precision)} ${m.unit}` : "—"}</td>
                    <td><SourceBadge source={m.latest?.source} /></td>
                    <td><Badge value={m.freshness} /></td>
                    <td className="small muted">{fmtAge(m.latest?.age_s)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <div className="panel">
          <h2>Active alerts</h2>
          {!alerts.data?.length ? <Empty>No active alerts.</Empty> : (
            <table>
              <tbody>
                {alerts.data.map((a) => (
                  <tr key={a.id}><td><Badge value={a.severity} /></td><td>{a.message}<div className="small muted">{a.code} · {a.source}</div></td></tr>
                ))}
              </tbody>
            </table>
          )}
          <Link to="/events">Event log →</Link>
        </div>
      </div>
      <p className="small muted">
        Research prototype for microfluidic monitoring and supervised control. It is not a medical device and makes no
        claim of biological efficacy.
      </p>
    </>
  );
}
