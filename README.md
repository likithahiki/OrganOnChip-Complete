# Organ-on-Chip System: Growing Life in Fluid

A sensor-driven, AI-assisted microfluidic **monitoring and supervised-control prototype**. It implements the
loop sense → validate → process → predict → decide → (approve) → actuate → verify → record, end to end, with
a simulator standing in for the ESP32 until the real hardware is specified. It also includes a separate
**AI Training** module: you upload your own dataset (tables, spreadsheets, scientific arrays, cytometry files
or zipped image folders) and train a classifier, regressor or clustering model. Results come with a
confusion matrix and a UMAP embedding plot.

> Research prototype. It is not a medical device and is not clinically validated. Simulated data are always
> labelled SIMULATED. No sensor ranges, biological targets or actuator limits are built in. The demo profile
> uses labelled placeholders, and the live template leaves them `TBD`.

## Layout

```
backend/     FastAPI service: ingestion, analytics, baseline AI, decision engine, safety, control, ML training
frontend/    React + TypeScript dashboard (Vite)
simulator/   virtual ESP32 (telemetry + actuator responses + fault scenarios), replay CSVs
firmware/    ESP32 PlatformIO project (mock sensors, null actuator driver, safe state, watchdog)
config/      demo.yaml (simulation, placeholder values) and system.example.yaml (live template, all TBD)
deployment/  Dockerfiles and compose.yaml
postman/     API collection
tests/       performance (Locust)
tools/       synthetic demo image dataset, scripted end-to-end demo
docs/        architecture, API, hardware matrix, safety, traceability, setup checklist, demo script, report
```

## Start it (one click)

**Windows:** open the project folder in File Explorer and double-click **`start.cmd`**.
A console window opens and the dashboard opens in your browser at **http://127.0.0.1:8000**.
Keep that window open while you use the dashboard. Press **Ctrl+C** in it (or close it) to stop.

The first run creates the Python environment, installs packages and builds the dashboard, which takes a few
minutes and needs internet. Later starts take a few seconds. Requirements: Python 3.10–3.13 (tested 3.13.7)
and Node.js 20+ (tested 24.16). Node is only needed when the dashboard must be (re)built.

| Command (in the project folder) | What it does |
|---|---|
| `start.cmd` | backend + simulator, local only, opens the browser |
| `start.cmd --lan` | also reachable from phones/laptops on the same Wi-Fi; prints the address and an operator token |
| `start.cmd --no-sim` | backend only (a real ESP32 provides data) |
| `start.cmd --port 8100` | use another port |
| `start.cmd --rebuild` | force a fresh dashboard build |
| `backend\.venv\Scripts\python tools\check_site.py` | checks a running dashboard (page, scripts, API, device, live data) |

Only one copy runs per project folder. Running `start.cmd` again just opens the running dashboard.

macOS/Linux: `./start.sh` with the same options.

### If you cannot see the dashboard

| What you see | Fix |
|---|---|
| A black window that closes immediately | Open a Command Prompt in the project folder and run `start.cmd` there to read the message |
| "Python 3.10 - 3.13 was not found" | Install Python 3.13 from python.org with "Add python.exe to PATH" ticked |
| "Node.js is not installed" | Install Node.js LTS from nodejs.org, then run `start.cmd` again |
| Browser: "This site can't be reached" | The start window is not running, or it shows a PROBLEM message. Start it again |
| Page says "dashboard has not been built" | Run `start.cmd` (it builds automatically) or `cd frontend`, `npm.cmd install`, `npm.cmd run build` |
| Opened `frontend\index.html` directly and see a blank page | That file is source code, not the app. Use http://127.0.0.1:8000 |
| Using `npm run dev` (port 5173) and see "Backend unreachable" | The backend must also be running (`start.cmd --no-browser` in another window) |
| Other devices cannot open the `--lan` address | Use the Wi-Fi address printed first, not a VMware/VPN one. Set the PC's network to **Private** and allow Python in the Windows Firewall prompt. Both devices must be on the same network, and guest/campus Wi-Fi often blocks device-to-device traffic |
| "running scripts is disabled" in PowerShell | Use `start.cmd` and `npm.cmd`, which are not affected |
| Start window: "already running" | It opens the running instance. Close the other start window first to restart |

Logs are in `data/logs/` (`backend.log`, `simulator.log`, and `*.previous.log` from the last run).

## Manual start (developers)

Requirements: Python 3.10+ (tested with 3.13.7), Node 20+ (tested with 24.16), Git.

```powershell
# 1. backend
cd backend
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m app.config.validate ..\config\demo.yaml
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2. simulator (second terminal, from the repository root)
backend\.venv\Scripts\python -m simulator.sensor_simulator.simulator

# 3a. dashboard, development server (third terminal)
cd frontend
npm.cmd install
npm.cmd run dev            # http://localhost:5173

# 3b. or build once and let the backend serve it at http://127.0.0.1:8000
npm.cmd run build
```

If PowerShell blocks `npm` ("running scripts is disabled"), use `npm.cmd` as shown above.

The database (SQLite, `data/organ_on_chip.db`) and migrations are created automatically on startup. The API
docs are at http://127.0.0.1:8000/docs.

### macOS / Linux
Use `python3 -m venv .venv`, `.venv/bin/python …` and `npm` in place of the Windows paths.

### Docker
```bash
docker compose -f deployment/compose.yaml --profile sim up --build    # http://localhost:8000
docker compose -f deployment/compose.yaml down                        # data stays in volume ooc-data
```
Docker is not installed on the development laptop, so the compose setup has **not been run yet**. USB-serial
passthrough to an ESP32 is not configured. Use the Wi-Fi HTTP transport, or run the backend on the host.

## Tests

```powershell
cd backend;  .venv\Scripts\python -m pytest -q          # unit, API, closed loop, fault injection, datasets
cd frontend; npm.cmd test                               # Vitest
backend\.venv\Scripts\python tools\make_demo_dataset.py                             # synthetic images (optional)
backend\.venv\Scripts\python tools\run_e2e.py --dataset data\demo_phenotypes.zip     # starts its own backend + simulator on :8010
backend\.venv\Scripts\locust -f tests\performance\locustfile.py --host http://127.0.0.1:8000 --headless -u 20 -r 5 -t 60s
```
The Postman collection is `postman/collection.json` (variable `baseUrl`).

## Simulator page (animated closed loop)

The **Simulator** tab shows the running system as an animated organ-on-chip. Fluid particles move with the
real pump setting. Coloured packets carry sensor feedback to the decision engine, and green packets carry commands
back to the pump. Panels show, cycle by cycle, what the feedback sent to the decision engine (mean, target,
error, data quality, forecast, pump setting), what it decided, and what changed (approval → command → device
acknowledgement → verification). Use the **Disturbance** buttons to push the system. To watch the loop close
without a human step, switch **Operator approval** off. That is only possible while all actuators are simulated.
Details: `docs/simulator.md`.

## Training on your own data (AI Training page)

1. Open **AI Training (datasets)** and drop a file. Supported:
   `.csv .tsv .txt .dat .psv` (delimiter auto-detected, also `.gz/.bz2/.xz`), `.xlsx .xlsm .xls .ods`,
   `.json .jsonl .ndjson`, `.parquet .feather .arrow`, `.h5 .hdf5 .npy .npz .mat`, `.sav .zsav .por .dta
   .sas7bdat .xpt`, `.xml`, `.fcs` (flow cytometry), and `.zip/.tar(.gz)` archives of any of these. Image
   archives use one folder per class or a labels CSV. Image stacks inside `.npz/.h5/.mat` also work.
   Pickle-based files (`.pkl .joblib .pt .pth .ckpt`) are refused because loading them can execute code.
2. Check the profile. It lists inferred column roles, missing values and classes.
3. Choose the target column (or none for clustering), the algorithm, the class order and the figure title. Then press **Start training**.
4. The results show held-out metrics, per-class precision/recall, the confusion matrix, the embedding plot
   (UMAP, falling back to t-SNE/PCA) and feature importance. You can test the model on new files and record
   a validation note.

Trained models are **advisory**: they never command actuators. To try the page without real data,
`backend\.venv\Scripts\python tools\make_demo_dataset.py` writes a *synthetic* image set to `data/demo_phenotypes.zip`.

## Going to real hardware

Copy `config/system.example.yaml` to `config/system.yaml` and fill in verified values. Validate it with
`python -m app.config.validate`, then set `OOC_CONFIG_PATH`. Physical actuators stay blocked until
`hardware_verified`, `safe_state_verified`, limits with a `limits_basis`, an approved experiment profile and
`automatic_control_enabled` are all in place. See `docs/hardware-matrix.md` and
`docs/safety-and-validation.md`.

## Security notes

Set `OOC_OPERATOR_TOKENS` and `OOC_DEVICE_TOKENS` in `.env` before running on a shared network. If no
operator tokens are set, writes are allowed as `local-dev` and the dashboard shows "auth disabled". Never
commit `.env` or `firmware/esp32/include/secrets.h`.
