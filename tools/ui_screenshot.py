"""Start a throwaway backend + simulator and capture headless-browser screenshots of the dashboard.

  backend\\.venv\\Scripts\\python tools\\ui_screenshot.py [--port 8040] [--width 1440]

Needs Microsoft Edge or Google Chrome. Screenshots are written to data/ui_run_<port>/.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe"]


def shot(browser: str, url: str, out: Path, width: int, height: int) -> None:
    profile = out.parent / "browser-profile"
    subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={profile}",
                    f"--window-size={width},{height}", "--virtual-time-budget=8000", f"--screenshot={out}", url],
                   timeout=90, capture_output=True)
    print(f"{'saved' if out.exists() else 'FAILED'} {out}", flush=True)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8040)
    p.add_argument("--width", type=int, default=1440)
    a = p.parse_args()
    browser = next((b for b in BROWSERS if Path(b).exists()), None)
    if not browser:
        print("no Edge/Chrome found")
        return 2
    work = ROOT / "data" / f"ui_run_{a.port}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    env = {**os.environ, "OOC_DATABASE_URL": f"sqlite:///{(work / 'ui.db').as_posix()}", "OOC_DATA_DIR": str(work),
           "OOC_LOG_JSON": "false", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    api = f"http://127.0.0.1:{a.port}"
    be = subprocess.Popen([PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(a.port)],
                          cwd=ROOT / "backend", env=env, stdout=open(work / "backend.log", "w"), stderr=subprocess.STDOUT)
    sim = None
    try:
        for _ in range(60):
            try:
                if httpx.get(f"{api}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        sim = subprocess.Popen([PY, "-m", "simulator.sensor_simulator.simulator", "--api", api], cwd=ROOT, env=env,
                               stdout=open(work / "simulator.log", "w"), stderr=subprocess.STDOUT)
        time.sleep(75)
        shot(browser, f"{api}/", work / "monitor_normal.png", a.width, 1500)
        httpx.post(f"{api}/api/v1/simulation/scenario", json={"scenario": "gradual_drift"})
        for _ in range(90):
            st = httpx.get(f"{api}/api/v1/control/status").json()
            if st.get("active_proposal"):
                break
            time.sleep(2)
        time.sleep(3)
        shot(browser, f"{api}/", work / "monitor_proposal.png", a.width, 1500)
        # Chromium's headless window cannot be narrower than about 500 px.
        shot(browser, f"{api}/", work / "monitor_narrow.png", 560, 2800)
        return 0
    finally:
        for proc in (sim, be):
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    sys.exit(main())
