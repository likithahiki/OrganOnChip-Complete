# Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `npm : ... running scripts is disabled` | PowerShell execution policy. Use `npm.cmd` / `npx.cmd`. |
| Dashboard shows "Backend unreachable" | Backend is not running on :8000, or the Vite proxy points elsewhere (`OOC_BACKEND_URL`). |
| Device `never_seen` / `disconnected` | Simulator not running, wrong `--api`, or the device token does not match `OOC_DEVICE_TOKENS`. |
| `DATA_GAP` / `LOW_DATA_QUALITY` right after restarting the simulator | The data gap is genuine; it clears once the window contains contiguous readings. |
| No proposals appear | Mode is monitoring, rate limit (`min_interval_s`), value within tolerance, stale data, or FAULT / E-stop is active. See Control → Last decisions. |
| Proposal blocked | See the violations listed in the alert or event. Manual commands use the same limits. |
| FAULT after restart | A command was in flight when the backend stopped. Check the actuator, then reset the fault with a reason. |
| Upload refused (415) | Unsupported or pickle-based format. Export to CSV, Parquet, NPZ or HDF5. |
| Dataset `failed` | Open the dataset row to read the error. Common causes: corrupt file, no recognisable arrays (name them `X` and `y`), an archive with unsafe paths, or a size limit (`OOC_MAX_*`). |
| First training job is slow at "embedding" | UMAP/numba compile on the first use (~30 s). Later runs are faster. Choose `pca` for instant results. |
| `database is locked` | Another backend process is using the same SQLite file. Stop it, or use a separate `OOC_DATABASE_URL`. |
| Switch to PostgreSQL | `pip install psycopg[binary]`, set `OOC_DATABASE_URL=postgresql+psycopg://…`, restart (migrations run automatically). |
