"""One-command launcher: prepares everything, starts backend + simulator, opens the dashboard.

Normally started by start.cmd (Windows) or start.sh (macOS/Linux):

  start.cmd                 local only:  http://127.0.0.1:8000
  start.cmd --lan           also reachable from other devices on the same network (tokens are generated)
  start.cmd --no-sim        backend only (e.g. a real ESP32 sends data)
  start.cmd --port 8100     different port
  start.cmd --rebuild       force a fresh dashboard build

Press Ctrl+C in this window to stop everything. Logs: data/logs/.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
DIST = FRONTEND / "dist" / "index.html"
LOGS = ROOT / "data" / "logs"
PY = sys.executable
REQUIRED_MODULES = ("fastapi", "uvicorn", "sqlalchemy", "alembic", "pydantic_settings", "yaml", "httpx", "numpy",
                    "pandas", "sklearn", "matplotlib", "python_multipart")


def say(msg: str) -> None:
    print(f"[start] {msg}", flush=True)


def fail(msg: str) -> int:
    print(f"\n[start] PROBLEM: {msg}\n", flush=True)
    return 1


# ---- checks -------------------------------------------------------------------------------
def ensure_python_packages() -> bool:
    missing = [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]
    if not missing:
        return True
    say(f"installing backend packages (missing: {', '.join(missing)}); first time takes a few minutes ...")
    r = subprocess.call([PY, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(BACKEND / "requirements.txt")])
    if r != 0:
        print("\n[start] pip install failed. Check the internet connection and run again.", flush=True)
        return False
    return True


def find_npm() -> str | None:
    for name in (("npm.cmd", "npm") if os.name == "nt" else ("npm",)):
        p = shutil.which(name)
        if p:
            return p
    return None


def dashboard_is_stale() -> bool:
    if not DIST.is_file():
        return True
    built = DIST.stat().st_mtime
    sources = [p for p in (FRONTEND / "src").rglob("*") if p.is_file()]
    sources += [FRONTEND / n for n in ("index.html", "package.json", "vite.config.ts") if (FRONTEND / n).is_file()]
    return any(p.stat().st_mtime > built for p in sources)


def ensure_dashboard(force: bool) -> bool:
    if not force and not dashboard_is_stale():
        return True
    npm = find_npm()
    if npm is None:
        if DIST.is_file():
            say("Node.js/npm not found, so the existing (older) dashboard build is used.")
            return True
        print("\n[start] The dashboard is not built and Node.js is not installed.\n"
              "        Install Node.js 20 or newer from https://nodejs.org (LTS), then run start.cmd again.", flush=True)
        return False
    if not (FRONTEND / "node_modules").is_dir():
        say("installing dashboard packages (npm install); first time takes a few minutes ...")
        if subprocess.call([npm, "install", "--no-audit", "--no-fund"], cwd=FRONTEND) != 0:
            print("\n[start] npm install failed. Check the internet connection and run again.", flush=True)
            return False
    say("building the dashboard ...")
    if subprocess.call([npm, "run", "build"], cwd=FRONTEND) != 0 or not DIST.is_file():
        print("\n[start] The dashboard build failed (see the messages above).", flush=True)
        return False
    return True


def validate_config(path: Path) -> bool:
    r = subprocess.run([PY, "-m", "app.config.validate", str(path)], cwd=BACKEND, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout + r.stderr, flush=True)
        print(f"[start] The configuration {path} is invalid (see above).", flush=True)
        return False
    return True


def port_free(host: str, port: int) -> bool:
    # Something already answering on the port (any program) means it is taken.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as c:
        c.settimeout(0.5)
        if c.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def our_backend_on(port: int) -> bool:
    import httpx

    try:
        r = httpx.get(f"http://127.0.0.1:{port}/api/v1/system/status", timeout=2)
        return r.status_code == 200 and "Organ-on-Chip" in r.text
    except Exception:
        return False


VIRTUAL_ADAPTER_HINTS = ("vmware", "virtualbox", "vbox", "vethernet", "hyper-v", "loopback", "docker", "wsl",
                         "tailscale", "zerotier", "tap", "tun", "vpn", "bluetooth", "npcap")


def lan_addresses() -> list[tuple[str, str]]:
    """(interface, IPv4) pairs other devices could use; Wi-Fi/Ethernet first, virtual/VPN adapters last."""
    found: list[tuple[str, str]] = []
    try:
        import psutil

        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            if name in stats and not stats[name].isup:
                continue
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                    found.append((name, a.address))
    except Exception:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))   # selects a route; sends nothing
                found.append(("default route", s.getsockname()[0]))
        except OSError:
            pass

    def rank(item: tuple[str, str]) -> tuple[int, str]:
        n = item[0].lower()
        if any(h in n for h in VIRTUAL_ADAPTER_HINTS):
            return (2, n)
        if "wi-fi" in n or "wifi" in n or "wlan" in n or "wireless" in n or n.startswith(("ethernet", "en", "eth")):
            return (0, n)
        return (1, n)

    return sorted(found, key=rank)


def wait_healthy(port: int, proc: subprocess.Popen, timeout: float = 90) -> bool:
    import httpx

    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            return False
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def tail(path: Path, n: int = 25) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


# ---- main -------------------------------------------------------------------------------------
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--lan", action="store_true", help="listen on all network interfaces")
    p.add_argument("--no-sim", action="store_true", help="do not start the simulator")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--rebuild", action="store_true", help="rebuild the dashboard even if it looks up to date")
    p.add_argument("--config", default=os.environ.get("OOC_CONFIG_PATH", str(ROOT / "config" / "demo.yaml")))
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    say(f"project: {ROOT}")
    say(f"python:  {PY} ({sys.version.split()[0]})")
    if sys.version_info < (3, 10):
        return fail("Python 3.10 or newer is required.")
    if not ensure_python_packages():
        return 1
    if not ensure_dashboard(a.rebuild):
        return 1
    config = Path(a.config).resolve()
    if not validate_config(config):
        return 1

    # Only one instance per project folder: two backends would run two control loops on one database.
    running = running_instance()
    if running is not None:
        url = f"http://127.0.0.1:{running['port']}"
        say(f"the system is already running (started {running.get('started', '?')}, port {running['port']}).")
        say(f"opening {url}. To restart it, close the other start window (or press Ctrl+C there) first.")
        if not a.no_browser:
            webbrowser.open(url)
        return 0
    url_local = f"http://127.0.0.1:{a.port}"
    if our_backend_on(a.port):
        say(f"an Organ-on-Chip backend started by hand is already running on port {a.port}; opening it.")
        if not a.no_browser:
            webbrowser.open(url_local)
        return 0
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    if not port_free(host, a.port):
        alt = next((q for q in range(a.port + 1, a.port + 20) if port_free(host, q)), None)
        if alt is None:
            return fail(f"port {a.port} is used by another program and no free port was found nearby.")
        say(f"port {a.port} is used by another program; using port {alt} instead.")
        a.port = alt
        url_local = f"http://127.0.0.1:{a.port}"

    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "OOC_CONFIG_PATH": str(config),
           "OOC_LOG_JSON": os.environ.get("OOC_LOG_JSON", "false")}
    operator_token = None
    if a.lan:
        # Never expose control endpoints on a network without authentication.
        if not os.environ.get("OOC_OPERATOR_TOKENS") and not _env_file_has("OOC_OPERATOR_TOKENS"):
            operator_token = secrets.token_urlsafe(12)
            env["OOC_OPERATOR_TOKENS"] = f"operator:{operator_token}"
        if not os.environ.get("OOC_DEVICE_TOKENS") and not _env_file_has("OOC_DEVICE_TOKENS"):
            device_token = secrets.token_urlsafe(12)
            env["OOC_DEVICE_TOKENS"] = f"*:{device_token}"
            env["OOC_SIM_DEVICE_TOKEN"] = device_token

    LOGS.mkdir(parents=True, exist_ok=True)
    backend_log, sim_log = LOGS / "backend.log", LOGS / "simulator.log"
    for log in (backend_log, sim_log):   # keep the previous run's log for troubleshooting
        if log.exists():
            log.replace(log.with_suffix(".previous.log"))
    say(f"starting backend on {host}:{a.port} (log: {backend_log})")
    be = subprocess.Popen([PY, "-m", "uvicorn", "app.main:app", "--host", host, "--port", str(a.port)],
                          cwd=BACKEND, env=env, stdout=open(backend_log, "w", encoding="utf-8"), stderr=subprocess.STDOUT)
    sim = None
    try:
        if not wait_healthy(a.port, be):
            print(tail(backend_log), flush=True)
            return fail(f"the backend did not start (last lines of {backend_log} above).")
        write_instance(a.port, be.pid)
        if not a.no_sim:
            say(f"starting simulator (virtual ESP32, SIMULATED data; log: {sim_log})")
            sim = subprocess.Popen([PY, "-m", "simulator.sensor_simulator.simulator", "--api", url_local, "--config", str(config)],
                                   cwd=ROOT, env=env, stdout=open(sim_log, "w", encoding="utf-8"), stderr=subprocess.STDOUT)
        print("\n" + "=" * 70, flush=True)
        print(f"  Dashboard:  {url_local}", flush=True)
        if a.lan:
            addrs = lan_addresses()
            if not addrs:
                print("  Other devices: no network address found (is Wi-Fi/Ethernet connected?)", flush=True)
            for i, (name, ip) in enumerate(addrs):
                label = "Other devices on the same network" if i == 0 else "  or (other adapter)"
                print(f"  {label}:  http://{ip}:{a.port}   [{name}]", flush=True)
            if operator_token:
                print(f"  Operator token (for the 'Set operator token' button): {operator_token}", flush=True)
            print("  If other devices cannot connect: set this PC's Wi-Fi to 'Private' (Settings > Network >", flush=True)
            print("  Wi-Fi > network properties) and allow Python when the Windows Firewall asks.", flush=True)
        print(f"  API docs:   {url_local}/docs", flush=True)
        print("  Stop:       press Ctrl+C in this window", flush=True)
        print("=" * 70 + "\n", flush=True)
        if not a.no_browser:
            webbrowser.open(url_local)
        while True:
            time.sleep(1)
            if be.poll() is not None:
                print(tail(backend_log), flush=True)
                return fail("the backend stopped unexpectedly (log above).")
            if sim is not None and sim.poll() is not None:
                say(f"the simulator stopped (exit {sim.returncode}); last lines:\n{tail(sim_log, 10)}")
                sim = None
    except KeyboardInterrupt:
        say("stopping ...")
        return 0
    finally:
        for proc in (sim, be):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        INSTANCE.unlink(missing_ok=True)
        say("stopped.")


INSTANCE = LOGS / "running.json"


def write_instance(port: int, pid: int) -> None:
    import json

    INSTANCE.write_text(json.dumps({"port": port, "pid": pid, "launcher_pid": os.getpid(),
                                    "started": time.strftime("%Y-%m-%d %H:%M:%S")}))


def running_instance() -> dict | None:
    """The instance recorded in running.json, if it is really still answering."""
    import json

    try:
        info = json.loads(INSTANCE.read_text())
    except (OSError, ValueError):
        return None
    if our_backend_on(int(info.get("port", 0))):
        return info
    INSTANCE.unlink(missing_ok=True)   # stale (window closed, PC restarted ...)
    return None


def _env_file_has(key: str) -> bool:
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return False
    for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        k, _, v = line.partition("=")
        if k.strip() == key and v.strip():
            return True
    return False


if __name__ == "__main__":
    sys.exit(main())
