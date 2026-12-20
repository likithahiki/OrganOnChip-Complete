import { useEffect, useRef, useState } from "react";
import { Badge } from "../components/Badges";
import { Empty, ErrorBox } from "../components/States";
import { ApiError, del, get, post, upload } from "../services/api";
import { fmtBytes, fmtDateTime, pct } from "../services/format";
import { usePoll } from "../services/usePoll";
import type { DatasetRow, JobRow, ModelRow } from "../types";

interface Formats { tabular: string[]; images: string[]; archives: string[]; compressed_single_file: string[]; refused: Record<string, string> }

export function UploadBox({ onUploaded }: { onUploaded: (d: DatasetRow) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [progress, setProgress] = useState<number>();
  const [error, setError] = useState<string>();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const formats = usePoll(() => get<Formats>("/api/v1/ml/formats"), 0);

  const send = async (file: File) => {
    setError(undefined);
    setProgress(0);
    const form = new FormData();
    form.append("file", file);
    if (name) form.append("name", name);
    form.append("description", description);
    try {
      const d = await upload<DatasetRow>("/api/v1/ml/datasets", form, setProgress);
      setName(""); setDescription("");
      onUploaded(d);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setProgress(undefined);
    }
  };
  return (
    <div className="panel">
      <h2>Upload a dataset</h2>
      <div className="row" style={{ marginBottom: 8 }}>
        <label>Name (optional)<input value={name} onChange={(e) => setName(e.target.value)} /></label>
        <label style={{ flex: 1 }}>Description / provenance<input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="source, acquisition date, labelling protocol…" /></label>
      </div>
      <div className={`dropzone ${over ? "over" : ""}`} onClick={() => input.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files[0]; if (f) send(f); }}
        data-testid="dropzone">
        <strong>Drop a file here or click to choose</strong>
        <div className="small muted">Tables, spreadsheets, statistics files, scientific arrays, flow-cytometry files, or a .zip/.tar of images
          (one folder per class, or with a labels CSV).</div>
        <input ref={input} type="file" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) send(f); e.target.value = ""; }} />
      </div>
      {progress !== undefined && <div style={{ marginTop: 8 }}><div className="progress"><div style={{ width: `${progress * 100}%` }} /></div><span className="small">uploading {pct(progress)}</span></div>}
      {error && <div className="error" style={{ marginTop: 8 }}>{error}</div>}
      {formats.data && (
        <details className="small" style={{ marginTop: 8 }}><summary>Supported formats</summary>
          <p><strong>Tabular / arrays:</strong> {formats.data.tabular.join(" ")}</p>
          <p><strong>Images (inside archives or array files):</strong> {formats.data.images.join(" ")}</p>
          <p><strong>Archives:</strong> {formats.data.archives.join(" ")} · single files may also be {formats.data.compressed_single_file.join(" ")}</p>
          <p className="muted"><strong>Refused for security</strong> (loading them can run arbitrary code): {Object.keys(formats.data.refused).join(" ")}. Export to CSV, Parquet, NPZ or HDF5 instead.</p>
        </details>
      )}
    </div>
  );
}

function DatasetProfile({ d }: { d: DatasetRow }) {
  const p = d.profile;
  if (!p) return null;
  return (
    <div className="small">
      {p.notes?.map((n: string) => <div key={n} className="muted">• {n}</div>)}
      {p.kind === "image" ? (
        <>
          <p>{p.images} images · {p.labeled ? `labels from ${p.label_source}` : "no labels (clustering only)"} · sizes {Object.keys(p.sample_dimensions).join(", ")}</p>
          {p.labeled && <table><thead><tr><th>Class</th><th>Images</th></tr></thead><tbody>
            {Object.entries(p.classes).map(([k, v]) => <tr key={k}><td>{k}</td><td>{String(v)}</td></tr>)}</tbody></table>}
        </>
      ) : (
        <>
          <p>{p.rows} rows × {p.column_count} columns{p.duplicate_rows ? ` · ${p.duplicate_rows} duplicate rows` : ""}</p>
          <div className="table-wrap"><table><thead><tr><th>Column</th><th>Type</th><th>Role</th><th>Missing</th><th>Unique</th><th>Summary</th></tr></thead>
            <tbody>{p.columns.map((c: any) => (
              <tr key={c.name}><td>{c.name}</td><td className="muted">{c.dtype}</td><td><Badge color={c.role === "numeric" ? "blue" : c.role === "categorical" ? "sim" : "grey"} label={c.role} /></td>
                <td>{pct(c.missing_pct)}</td><td>{c.unique}</td>
                <td className="muted">{c.role === "numeric" ? `${c.min?.toFixed?.(3) ?? c.min} – ${c.max?.toFixed?.(3) ?? c.max}` : (c.top_values ?? []).slice(0, 3).map((t: any) => `${t.value} (${t.count})`).join(", ")}</td></tr>
            ))}</tbody></table></div>
        </>
      )}
    </div>
  );
}

function TrainForm({ d, onStarted }: { d: DatasetRow; onStarted: (j: JobRow) => void }) {
  const p = d.profile ?? {};
  const columns: string[] = p.kind === "image" ? ["label", ...(p.label_columns ?? [])] : (p.columns ?? []).map((c: any) => c.name);
  const [target, setTarget] = useState<string>(p.suggested_target ?? "");
  const [task, setTask] = useState("auto");
  const [algorithm, setAlgorithm] = useState("auto");
  const [title, setTitle] = useState("Organ-on-a-Chip Cellular Phenotyping");
  const [classOrder, setClassOrder] = useState("");
  const [testSize, setTestSize] = useState(0.2);
  const [embedding, setEmbedding] = useState("auto");
  const [exclude, setExclude] = useState<string[]>([]);
  const [cv, setCv] = useState(0);
  const [error, setError] = useState<string>();
  useEffect(() => { setTarget(p.suggested_target ?? ""); setExclude([]); }, [d.id]); // eslint-disable-line
  const start = async () => {
    setError(undefined);
    try {
      const j = await post<JobRow>("/api/v1/ml/train", {
        dataset_id: d.id, target_column: target || null, task, algorithm, plot_title: title || null,
        class_order: classOrder ? classOrder.split(",").map((s) => s.trim()).filter(Boolean) : null,
        test_size: testSize, embedding, exclude_columns: exclude, cv_folds: cv, model_name: `${d.name} model`,
      });
      onStarted(j);
    } catch (e) {
      setError((e as ApiError).message);
    }
  };
  return (
    <div>
      <h3>Train a model</h3>
      <div className="row">
        <label>Target / label
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">(none: unsupervised clustering)</option>
            {Array.from(new Set(columns)).map((c) => <option key={c} value={c}>{c}</option>)}
          </select></label>
        <label>Task<select value={task} onChange={(e) => setTask(e.target.value)}>
          {["auto", "classification", "regression", "clustering"].map((t) => <option key={t}>{t}</option>)}</select></label>
        <label>Algorithm<select value={algorithm} onChange={(e) => setAlgorithm(e.target.value)}>
          {["auto", "random_forest", "extra_trees", "gradient_boosting", "logistic_regression", "linear_regression", "ridge", "svm", "knn", "mlp", "kmeans"].map((a) => <option key={a}>{a}</option>)}</select></label>
        <label>Test split<select value={testSize} onChange={(e) => setTestSize(Number(e.target.value))}>
          {[0.1, 0.2, 0.25, 0.3].map((v) => <option key={v} value={v}>{v * 100}%</option>)}</select></label>
        <label>Embedding<select value={embedding} onChange={(e) => setEmbedding(e.target.value)}>
          {["auto", "umap", "tsne", "pca", "none"].map((v) => <option key={v}>{v}</option>)}</select></label>
        <label>CV folds<select value={cv} onChange={(e) => setCv(Number(e.target.value))}>
          {[0, 3, 5, 10].map((v) => <option key={v} value={v}>{v || "off"}</option>)}</select></label>
      </div>
      <div className="row" style={{ marginTop: 8 }}>
        <label style={{ flex: 1 }}>Figure title<input value={title} onChange={(e) => setTitle(e.target.value)} /></label>
        <label style={{ flex: 1 }}>Class order (comma separated, optional)<input value={classOrder} onChange={(e) => setClassOrder(e.target.value)} placeholder="Ring, Trophozoite, Schizont, Gametocyte, Uninfected" /></label>
      </div>
      {p.kind !== "image" && columns.length > 1 && (
        <details className="small" style={{ marginTop: 8 }}><summary>Exclude columns ({exclude.length})</summary>
          <div className="row">{columns.filter((c) => c !== target).map((c) => (
            <label key={c} className="inline"><input type="checkbox" checked={exclude.includes(c)}
              onChange={(e) => setExclude(e.target.checked ? [...exclude, c] : exclude.filter((x) => x !== c))} />{c}</label>
          ))}</div></details>
      )}
      <div className="row" style={{ marginTop: 8 }}>
        <button className="primary" onClick={start}>Start training</button>
        {error && <span className="error">{error}</span>}
      </div>
    </div>
  );
}

function JobProgress({ jobId, onDone }: { jobId: string; onDone: (j: JobRow) => void }) {
  const job = usePoll(() => get<JobRow>(`/api/v1/ml/jobs/${jobId}`), 1000, [jobId]);
  const j = job.data;
  useEffect(() => { if (j && (j.status === "completed" || j.status === "failed")) onDone(j); }, [j?.status]); // eslint-disable-line
  if (!j) return null;
  return (
    <div className="panel">
      <div className="row"><h3>Training job</h3><Badge value={j.status} /><span className="small muted">{j.message}</span></div>
      <div className="progress"><div style={{ width: `${j.progress * 100}%` }} /></div>
      {j.error && <div className="error" style={{ marginTop: 6 }}>{j.error}</div>}
      <details className="small"><summary>log</summary><pre className="log">{j.log}</pre></details>
    </div>
  );
}

export function ModelResults({ m, onChanged }: { m: ModelRow; onChanged: () => void }) {
  const o = m.output ?? {};
  const [notes, setNotes] = useState(m.validation_notes ?? "");
  const [msg, setMsg] = useState<string>();
  const [predOut, setPredOut] = useState<any>();
  const [stamp] = useState(() => Date.now());
  const img = (n: string) => `/api/v1/ml/models/${m.id}/artifacts/${n}?t=${stamp}`;
  const validate = async (validated: boolean) => {
    setMsg(undefined);
    try { await post(`/api/v1/ml/models/${m.id}/validation`, { validated, notes }); onChanged(); }
    catch (e) { setMsg((e as ApiError).message); }
  };
  const predictFile = async (f: File) => {
    const form = new FormData();
    form.append("file", f);
    try { setPredOut(await upload(`/api/v1/ml/models/${m.id}/predict-file`, form)); }
    catch (e) { setPredOut({ error: (e as ApiError).message }); }
  };
  return (
    <div className="panel" data-testid="model-results">
      <div className="row"><h2>{m.name} v{m.version}</h2><Badge color="blue" label={m.task} /><Badge color="grey" label={m.algorithm} />
        <Badge color={m.validated ? "green" : "amber"} label={m.validated ? `validated by ${m.validated_by}` : "not validated"} />
        <Badge color="grey" label="advisory: never controls actuators" /></div>
      <p className="small muted">{o.evaluation_note}</p>
      <div className="row">
        {Object.entries(m.metrics).map(([k, v]) => (
          <div key={k} className="panel" style={{ padding: 8, margin: 0 }}><div className="small muted">{k.replace(/_/g, " ")}</div>
            <strong>{typeof v === "number" ? (Math.abs(v) <= 1 && !["k"].includes(k) ? v.toFixed(3) : v.toFixed(2)) : String(v)}</strong></div>
        ))}
      </div>
      <p className="small">{o.n_samples} samples ({o.n_train} train / {o.n_test} held-out test){o.timings ? ` · ${o.timings.total_s}s` : ""}</p>
      {o.notes?.length > 0 && <details className="small"><summary>Notes ({o.notes.length})</summary>{o.notes.map((n: string) => <div key={n}>• {n}</div>)}</details>}
      <div className="grid wide" style={{ marginTop: 10 }}>
        {m.artifacts.filter((a) => a.endsWith(".png")).map((a) => (
          <a key={a} href={img(a)} target="_blank" rel="noreferrer"><img className="figure" src={img(a)} alt={a} /></a>
        ))}
      </div>
      {o.per_class && (
        <div className="table-wrap" style={{ marginTop: 10 }}><table><thead><tr><th>Class</th><th>Precision</th><th>Recall</th><th>F1</th><th>Test support</th></tr></thead>
          <tbody>{o.per_class.map((r: any) => <tr key={r.class}><td>{r.class}</td><td>{r.precision.toFixed(3)}</td><td>{r.recall.toFixed(3)}</td><td>{r.f1.toFixed(3)}</td><td>{r.support}</td></tr>)}</tbody></table></div>
      )}
      {o.feature_importance?.length > 0 && (
        <details className="small"><summary>Top features</summary>{o.feature_importance.slice(0, 15).map((f: any) => <div key={f.feature}>{f.feature}: {f.importance.toFixed(4)}</div>)}</details>
      )}
      <h3 style={{ marginTop: 12 }}>Try the model</h3>
      <input type="file" onChange={(e) => { const f = e.target.files?.[0]; if (f) predictFile(f); e.target.value = ""; }} />
      <span className="small muted"> {m.dataset_kind === "image" ? "an image or a zip of images" : "a table with the same columns"}</span>
      {predOut?.error && <div className="error">{predOut.error}</div>}
      {predOut?.predictions && (
        <div className="table-wrap" style={{ maxHeight: 260, overflow: "auto" }}><table><thead><tr><th>Item</th><th>Prediction</th><th>Confidence</th><th>Provided label</th></tr></thead>
          <tbody>{predOut.predictions.slice(0, 200).map((r: any, i: number) => <tr key={i}><td>{String(r.item)}</td><td>{String(r.prediction)}</td><td>{r.confidence !== undefined ? pct(r.confidence) : "—"}</td><td>{r.provided_label ?? "—"}</td></tr>)}</tbody></table></div>
      )}
      <h3 style={{ marginTop: 12 }}>Validation record</h3>
      <textarea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Independent test data, reviewer, acceptance criteria…" />
      <div className="row" style={{ marginTop: 6 }}>
        <button onClick={() => validate(true)}>Mark validated</button>
        <button onClick={() => validate(false)}>Mark not validated</button>
        <button className="danger" onClick={async () => { if (window.confirm("Delete this model?")) { await del(`/api/v1/ml/models/${m.id}`); onChanged(); } }}>Delete model</button>
        {msg && <span className="error">{msg}</span>}
      </div>
    </div>
  );
}

export default function TrainingPage() {
  const datasets = usePoll(() => get<DatasetRow[]>("/api/v1/ml/datasets"), 3000);
  const models = usePoll(() => get<ModelRow[]>("/api/v1/ml/models"), 5000);
  const [selected, setSelected] = useState<string>();
  const [jobId, setJobId] = useState<string>();
  const [modelId, setModelId] = useState<string>();
  const ds = datasets.data?.find((d) => d.id === selected);
  const model = models.data?.find((m) => m.id === modelId);
  return (
    <>
      <h1>AI training (datasets)</h1>
      <p className="muted small">Upload your own data to train a classification, regression or clustering model. Results use a held-out test split.
        Trained models are recorded with their dataset hash and are advisory only: they never drive pumps or valves.</p>
      <ErrorBox error={datasets.error} />
      <UploadBox onUploaded={(d) => { setSelected(d.id); datasets.refresh(); }} />
      <div className="panel">
        <h2>Datasets</h2>
        {!datasets.data?.length ? <Empty>No datasets uploaded yet.</Empty> : (
          <div className="table-wrap"><table><thead><tr><th>Name</th><th>File</th><th>Kind</th><th>Size</th><th>Status</th><th>Uploaded</th><th></th></tr></thead>
            <tbody>{datasets.data.map((d) => (
              <tr key={d.id} style={{ background: d.id === selected ? "#eef4fc" : undefined }}>
                <td><a href="#" onClick={(e) => { e.preventDefault(); setSelected(d.id); }}>{d.name}</a></td>
                <td className="small">{d.original_filename}</td><td>{d.kind ?? "—"}</td><td>{fmtBytes(d.size_bytes)}</td>
                <td><Badge value={d.status} />{d.error && <div className="small error">{d.error}</div>}</td>
                <td className="small">{fmtDateTime(d.created_at)}</td>
                <td><button onClick={async () => { if (window.confirm(`Delete dataset ${d.name}?`)) { try { await del(`/api/v1/ml/datasets/${d.id}`); } catch (e) { alert((e as Error).message); } datasets.refresh(); } }}>Delete</button></td>
              </tr>
            ))}</tbody></table></div>
        )}
      </div>
      {ds && (
        <div className="panel">
          <div className="row"><h2>{ds.name}</h2><Badge value={ds.status} /><span className="small muted">sha256 {ds.sha256.slice(0, 16)}…</span></div>
          {ds.description && <p className="small">{ds.description}</p>}
          {ds.status === "processing" && <p className="muted">Reading and profiling the file…</p>}
          {ds.status === "ready" && (<><DatasetProfile d={ds} /><hr /><TrainForm d={ds} onStarted={(j) => setJobId(j.id)} /></>)}
        </div>
      )}
      {jobId && <JobProgress jobId={jobId} onDone={(j) => { models.refresh(); if (j.model_id) setModelId(j.model_id); }} />}
      {model && <ModelResults key={model.id} m={model} onChanged={() => { models.refresh(); setModelId(undefined); }} />}
      <div className="panel">
        <h2>Trained models</h2>
        {!models.data?.length ? <Empty>No trained models yet.</Empty> : (
          <div className="table-wrap"><table><thead><tr><th>Model</th><th>Task</th><th>Algorithm</th><th>Key metric</th><th>Validated</th><th>Created</th></tr></thead>
            <tbody>{models.data.map((m) => {
              const key = m.metrics.f1_macro ?? m.metrics.r2 ?? m.metrics.silhouette;
              const label = m.metrics.f1_macro !== undefined ? "F1 macro" : m.metrics.r2 !== undefined ? "R²" : "silhouette";
              return (
                <tr key={m.id}><td><a href="#" onClick={(e) => { e.preventDefault(); setModelId(m.id); }}>{m.name} v{m.version}</a></td>
                  <td>{m.task}</td><td>{m.algorithm}</td><td>{key !== undefined ? `${label} ${key.toFixed(3)}` : "—"}</td>
                  <td><Badge color={m.validated ? "green" : "amber"} label={m.validated ? "yes" : "no"} /></td><td className="small">{fmtDateTime(m.created_at)}</td></tr>
              );
            })}</tbody></table></div>
        )}
      </div>
    </>
  );
}
