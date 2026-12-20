import { Link } from "react-router-dom";
import { Badge, SourceBadge } from "../components/Badges";
import { Empty, ErrorBox, Loading } from "../components/States";
import { get } from "../services/api";
import { fmtNum, fmtTime, pct } from "../services/format";
import { usePoll } from "../services/usePoll";
import type { AnalyticsSummary, ModelRow } from "../types";

export default function AnalyticsPage() {
  const { data, error, loading } = usePoll(() => get<AnalyticsSummary>("/api/v1/analytics/summary"), 3000);
  const models = usePoll(() => get<ModelRow[]>("/api/v1/ml/models"), 10000);
  if (loading && !data) return <Loading what="analytics" />;
  if (!data) return <ErrorBox error={error} />;
  const ms = Object.values(data.measurements);
  return (
    <>
      <h1>AI / analytics</h1>
      <ErrorBox error={error} />
      <div className="panel">
        <h2>Model status</h2>
        <div className="row">
          <Badge color="blue" label={`${data.model_status.active_model} v${data.model_status.version}`} />
          <Badge color={data.model_status.trained ? "green" : "grey"} label={data.model_status.trained ? "trained" : "not trained (baseline)"} />
          <Badge color={data.model_status.validated ? "green" : "amber"} label={data.model_status.validated ? "validated" : "not validated"} />
        </div>
        <p className="small">{data.model_status.description}</p>
        <p className="small muted">
          The current demonstration uses baseline statistical analytics and rules. Models trained on uploaded datasets:{" "}
          {models.data?.length ?? 0} (see <Link to="/training">AI Training</Link>). They are advisory and never command actuators.
        </p>
        <span className="small muted">Updated {fmtTime(data.generated_at)}</span>
      </div>
      {ms.length === 0 && <Empty>No measurements configured.</Empty>}
      <div className="grid wide" style={{ marginTop: 12 }}>
        {ms.map((m) => (
          <div className="panel" key={m.measurement_key}>
            <div className="row"><h3>{m.display_name}</h3><span className="spacer" />{m.sources.map((s) => <SourceBadge key={s} source={s} />)}</div>
            <dl className="kv small">
              <dt>Window</dt><dd>{m.stats.window_s} s · {m.stats.count} valid readings</dd>
              <dt>Mean / range</dt><dd>{fmtNum(m.stats.mean, m.precision)} ({fmtNum(m.stats.minimum, m.precision)} – {fmtNum(m.stats.maximum, m.precision)}) {m.unit}</dd>
              <dt>Std dev</dt><dd>{fmtNum(m.stats.std, m.precision + 1)}</dd>
              <dt>Trend</dt><dd><Badge color="blue" label={m.stats.trend} /> {fmtNum(m.stats.slope_per_min, 3)} {m.unit}/min</dd>
              <dt>Completeness</dt><dd>{pct(m.stats.completeness)} (missing {pct(m.stats.missing_ratio)})</dd>
              <dt>Forecast +{m.prediction.horizon_s}s</dt><dd>{fmtNum(m.prediction.value, m.precision)} {m.unit} · data quality {pct(m.prediction.quality)}</dd>
              {m.target && (<><dt>Target</dt><dd>{m.target.target} ± {m.target.tolerance} {m.unit} <span className="muted">({m.target.basis})</span></dd></>)}
              <dt>Limits basis</dt><dd className="muted">{String(m.limits.basis)}</dd>
            </dl>
            <p className="small muted">{m.prediction.explanation}</p>
            {m.conditions.length === 0 ? <Badge value="ok" label="no anomalies" /> : m.conditions.map((c) => (
              <div key={c.code} className="small"><Badge value={c.severity} /> {c.message}</div>
            ))}
          </div>
        ))}
      </div>
    </>
  );
}
