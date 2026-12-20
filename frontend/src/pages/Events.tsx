import { useState } from "react";
import { Badge } from "../components/Badges";
import { Empty, ErrorBox } from "../components/States";
import { get, post } from "../services/api";
import { fmtDateTime } from "../services/format";
import { usePoll } from "../services/usePoll";
import type { AlertRow, EventRow } from "../types";

export default function EventsPage() {
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [alertFilter, setAlertFilter] = useState("active");
  const events = usePoll(() => get<EventRow[]>("/api/v1/events", { q, kind, limit: 300 }), 4000, [q, kind]);
  const alerts = usePoll(() => get<AlertRow[]>("/api/v1/alerts", { status: alertFilter || undefined, limit: 200 }), 4000, [alertFilter]);
  const act = async (id: number, what: "acknowledge" | "resolve") => { await post(`/api/v1/alerts/${id}/${what}`); alerts.refresh(); };
  return (
    <>
      <h1>Event log</h1>
      <ErrorBox error={events.error} />
      <div className="panel">
        <div className="row"><h2>Alerts</h2>
          <select value={alertFilter} onChange={(e) => setAlertFilter(e.target.value)}>
            <option value="active">active</option><option value="resolved">resolved</option><option value="">all</option>
          </select></div>
        {!alerts.data?.length ? <Empty>No alerts.</Empty> : (
          <div className="table-wrap"><table><thead><tr><th>Opened</th><th>Severity</th><th>Alert</th><th>Status</th><th></th></tr></thead>
            <tbody>{alerts.data.map((a) => (
              <tr key={a.id}><td className="small">{fmtDateTime(a.opened_at)}</td><td><Badge value={a.severity} /></td>
                <td>{a.message}<div className="small muted">{a.code} · {a.source} · ×{a.occurrences}</div></td>
                <td><Badge value={a.status} />{a.acknowledged_by && <div className="small muted">ack {a.acknowledged_by}</div>}</td>
                <td className="row">{a.status === "open" && <button onClick={() => act(a.id, "acknowledge")}>Acknowledge</button>}
                  {a.status !== "resolved" && <button onClick={() => act(a.id, "resolve")}>Resolve</button>}</td></tr>
            ))}</tbody></table></div>
        )}
      </div>
      <div className="panel">
        <div className="row">
          <h2>History</h2>
          <input placeholder="search…" value={q} onChange={(e) => setQ(e.target.value)} />
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">all</option><option value="system">system</option><option value="audit">operator actions</option>
          </select>
        </div>
        {!events.data?.length ? <Empty>No events.</Empty> : (
          <div className="table-wrap"><table><thead><tr><th>Time</th><th>Type</th><th>Message</th></tr></thead>
            <tbody>{events.data.map((e) => (
              <tr key={e.id}><td className="small">{fmtDateTime(e.timestamp)}</td>
                <td><Badge value={e.severity} label={e.kind === "audit" ? "operator" : e.severity} /><div className="small muted">{e.component}/{e.event_type}</div></td>
                <td>{e.message}{e.details && <details className="small"><summary>details</summary><pre className="log">{JSON.stringify(e.details, null, 2)}</pre></details>}</td></tr>
            ))}</tbody></table></div>
        )}
      </div>
    </>
  );
}
