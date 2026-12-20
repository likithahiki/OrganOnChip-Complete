import { Badge, SourceBadge } from "../components/Badges";
import { Empty, ErrorBox, Loading } from "../components/States";
import { get } from "../services/api";
import { fmtAge, fmtNum } from "../services/format";
import { usePoll } from "../services/usePoll";
import type { AnalyticsSummary } from "../types";

export default function SensorsPage() {
  const { data, error, loading } = usePoll(() => get<AnalyticsSummary>("/api/v1/analytics/summary"), 2000);
  if (loading && !data) return <Loading what="sensors" />;
  const ms = Object.values(data?.measurements ?? {});
  return (
    <>
      <h1>Sensor panel</h1>
      <ErrorBox error={error} />
      {ms.length === 0 && <Empty>No measurements configured.</Empty>}
      <div className="grid">
        {ms.flatMap((m) =>
          m.sensors.map((s) => (
            <div key={s.sensor_id} className={`panel sensor-card ${s.status}`} data-testid="sensor-card">
              <div className="row"><strong>{m.display_name}</strong><span className="spacer" /><SourceBadge source={s.source} /></div>
              <div className="value">
                {s.status === "fresh" || s.status === "stale" ? fmtNum(s.value, m.precision) : "—"} <span className="small muted">{m.unit}</span>
              </div>
              <div className="row">
                <Badge value={s.status} /> {s.quality && s.quality !== "ok" && <Badge value={s.quality} />}
                <span className="small muted">updated {fmtAge(s.age_s)}</span>
              </div>
              <dl className="kv small" style={{ marginTop: 8 }}>
                <dt>Sensor</dt><dd>{s.display_name} ({s.sensor_id})</dd>
                <dt>Model</dt><dd>{s.model}</dd>
                <dt>Enabled</dt><dd>{s.enabled ? "yes" : "no"}</dd>
                <dt>Stale after</dt><dd>{m.stale_after_seconds} s</dd>
                {s.detail && (<><dt>Detail</dt><dd>{s.detail}</dd></>)}
              </dl>
            </div>
          )),
        )}
      </div>
    </>
  );
}
