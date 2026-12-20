"""Start a throwaway backend + simulator, run tools/e2e_demo.py, then stop both.

  backend\\.venv\\Scripts\\python tools\\run_e2e.py [--dataset data\\demo_phenotypes.zip] [--port 8010]

Uses a fresh SQLite database under data/e2e_run/ so your normal data are untouched.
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


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8010)
    p.add_argument("--dataset", default=None)
    a = p.parse_args()
    work = ROOT / "data" / f"e2e_run_{a.port}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    env = {**os.environ, "OOC_DATABASE_URL": f"sqlite:///{(work / 'e2e.db').as_posix()}", "OOC_DATA_DIR": str(work),
           "OOC_LOG_JSON": "false", "OOC_OPERATOR_TOKENS": "", "OOC_DEVICE_TOKENS": "", "PYTHONIOENCODING": "utf-8",
           "PYTHONUNBUFFERED": "1"}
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
        else:
            print("backend did not start; see data/e2e_run/backend.log")
            return 2
        sim = subprocess.Popen([PY, "-m", "simulator.sensor_simulator.simulator", "--api", api], cwd=ROOT, env=env,
                               stdout=open(work / "simulator.log", "w"), stderr=subprocess.STDOUT)
        time.sleep(25)   # let the analysis window fill
        args = [PY, str(ROOT / "tools" / "e2e_demo.py"), "--api", api]
        if a.dataset:
            args += ["--dataset", a.dataset]
        with open(work / "e2e_output.txt", "w", encoding="utf-8") as out:
            code = subprocess.call(args, env=env, stdout=out, stderr=subprocess.STDOUT)
        print((work / "e2e_output.txt").read_text(encoding="utf-8"))
        return code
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
