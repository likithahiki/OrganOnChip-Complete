"""Virtual ESP32: generates SIMULATED telemetry and executes actuator commands.

It uses exactly the same HTTP interface as the firmware:
  POST /api/v1/telemetry
  POST /api/v1/devices/{id}/heartbeat
  GET  /api/v1/devices/{id}/commands
  POST /api/v1/devices/{id}/commands/{command_id}/ack

Scenarios (selectable from the dashboard or --scenario):
  normal, gradual_drift, sudden_spike, sensor_disconnected, stale_data,
  noisy_sensor, actuator_timeout, device_offline

Usage:
  python -m simulator.sensor_simulator.simulator --config config/demo.yaml
  python -m simulator.sensor_simulator.simulator --replay simulator/scenarios/replay_example.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import random
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

REPO = Path(__file__).resolve().parents[2]


class Plant:
    """First-order response of each measurement to actuator changes."""

    def __init__(self, sim: dict, actuators: dict[str, dict]):
        self.sim = sim
        self.actuator_values = {aid: a.get("initial_value") or 0.0 for aid, a in actuators.items()}
        self.initial = dict(self.actuator_values)
        self.offsets = {k: 0.0 for k in sim["measurements"]}
        self.drift = {k: 0.0 for k in sim["measurements"]}

    def step(self, dt: float, drift_on: bool) -> None:
        for e in self.sim.get("effects", []):
            target = e["gain"] * (self.actuator_values.get(e["actuator_id"], 0.0) - self.initial.get(e["actuator_id"], 0.0))
            key = e["measurement_key"]
            alpha = 1 - math.exp(-dt / e.get("time_constant_s", 5))
            self.offsets[key] += (target - self.offsets[key]) * alpha
        if drift_on:
            for key, m in self.sim["measurements"].items():
                self.drift[key] += m.get("drift_per_minute", 0.0) * dt / 60.0

    def value(self, key: str, rng: random.Random, noise_mult: float, spike: bool) -> float:
        m = self.sim["measurements"][key]
        v = m["baseline"] + self.drift[key] + self.offsets.get(key, 0.0)
        v += rng.gauss(0, m.get("noise_std", 0.0) * noise_mult)
        if spike:
            v += m.get("spike_magnitude", 0.0)
        lo, hi = m.get("lower_bound"), m.get("upper_bound")
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return v


class Simulator:
    def __init__(self, api: str, cfg: dict, scenario: str | None, seed: int | None, token: str | None,
                 replay: Path | None, duration: float | None, quiet: bool):
        self.api = api.rstrip("/")
        self.cfg = cfg
        self.sim = cfg["simulation"]
        self.device_id = self.sim["device_id"]
        self.rng = random.Random(seed if seed is not None else self.sim.get("seed", 42))
        self.fixed_scenario = scenario
        self.headers = {"X-Device-Token": token} if token else {}
        self.client = httpx.Client(timeout=5.0, headers=self.headers)
        self.boot_id = uuid.uuid4().hex[:12]
        self.seq = 0
        self.sensors = [s for s in cfg["sensors"] if s["device_id"] == self.device_id and s.get("enabled")]
        self.actuators = {a["actuator_id"]: a for a in cfg.get("actuators", []) if a["device_id"] == self.device_id}
        self.plant = Plant(self.sim, self.actuators)
        self.replay = self._load_replay(replay) if replay else None
        self.duration = duration
        self.quiet = quiet
        self.scenario = "normal"
        self.target = None
        self.spike_until = 0.0
        self.stale_value: dict[str, float] = {}
        self.backoff = 1.0

    def log(self, msg: str) -> None:
        if not self.quiet:
            print(f"[sim {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

    @staticmethod
    def _load_replay(path: Path) -> list[dict]:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def _refresh_scenario(self) -> None:
        if self.fixed_scenario:
            new, target = self.fixed_scenario, None
        else:
            try:
                body = self.client.get(f"{self.api}/api/v1/simulation/scenario").json()
                new, target = body.get("scenario", "normal"), body.get("target_measurement")
            except Exception:
                return
        if new != self.scenario or target != self.target:
            self.log(f"scenario -> {new}" + (f" ({target})" if target else ""))
            if new == "sudden_spike":
                self.spike_until = time.time() + 4
            if new == "normal":
                self.plant.drift = {k: 0.0 for k in self.plant.drift}
            self.scenario, self.target = new, target

    def _affects(self, key: str) -> bool:
        if self.target:
            return key == self.target
        if self.scenario in ("sensor_disconnected", "stale_data", "noisy_sensor", "sudden_spike"):
            return key == next(iter(self.sim["measurements"]))
        return True

    def _readings(self, replay_row: dict | None) -> list[dict]:
        out = []
        for s in self.sensors:
            key = s["measurement_key"]
            if key not in self.sim["measurements"]:
                continue
            r = {"sensor_id": s["sensor_id"], "measurement_key": key, "unit": s["unit"], "quality": "ok"}
            if replay_row is not None:
                raw = replay_row.get(key)
                r["value"] = float(raw) if raw not in (None, "") else None
                if r["value"] is None:
                    r["quality"] = "sensor_unavailable"
            elif self.scenario == "sensor_disconnected" and self._affects(key):
                r.update(value=None, quality="sensor_unavailable", detail="simulated disconnection")
            elif self.scenario == "stale_data" and self._affects(key):
                continue   # sensor stops reporting
            else:
                noise = 8.0 if (self.scenario == "noisy_sensor" and self._affects(key)) else 1.0
                spike = self.scenario == "sudden_spike" and self._affects(key) and time.time() < self.spike_until
                r["value"] = round(self.plant.value(key, self.rng, noise, spike), 4)
            out.append(r)
        return out

    def _post(self, path: str, body: dict) -> httpx.Response | None:
        try:
            r = self.client.post(f"{self.api}{path}", json=body)
            self.backoff = 1.0
            return r
        except httpx.HTTPError as exc:
            self.log(f"backend unreachable ({exc.__class__.__name__}); retry in {self.backoff:.0f}s")
            time.sleep(self.backoff)
            self.backoff = min(30.0, self.backoff * 2)
            return None

    def send_telemetry(self, replay_row: dict | None) -> None:
        readings = self._readings(replay_row)
        if not readings:
            return
        self.seq += 1
        body = {"device_id": self.device_id, "firmware_version": "sim-0.1.0", "boot_id": self.boot_id,
                "sequence_number": self.seq, "device_timestamp": datetime.now(timezone.utc).isoformat(),
                "timestamp_status": "synced", "operating_mode": "simulation",
                "source": "replay" if replay_row is not None else "simulated", "readings": readings}
        r = self._post("/api/v1/telemetry", body)
        if r is not None and r.status_code >= 400:
            self.log(f"telemetry rejected {r.status_code}: {r.text[:200]}")

    def heartbeat(self) -> None:
        self._post(f"/api/v1/devices/{self.device_id}/heartbeat", {
            "firmware_version": "sim-0.1.0", "boot_id": self.boot_id, "uptime_s": time.monotonic(),
            "clock_synced": True, "operating_mode": "simulation", "safe_state_active": False,
            "actuator_states": self.plant.actuator_values, "detail": self.sim.get("disclaimer")})

    def handle_commands(self) -> None:
        try:
            r = self.client.get(f"{self.api}/api/v1/devices/{self.device_id}/commands")
            commands = r.json().get("commands", []) if r.status_code == 200 else []
        except Exception:
            return
        for c in commands:
            if self.scenario == "actuator_timeout":
                self.log(f"scenario actuator_timeout: ignoring command {c['command_id'][:8]}")
                continue
            a = self.actuators.get(c["actuator_id"])
            expires = datetime.fromisoformat(c["expires_at"])
            if a is None:
                ack = {"status": "rejected", "detail": "unknown actuator"}
            elif datetime.now(timezone.utc) > expires:
                ack = {"status": "rejected", "detail": "command expired on device"}
            elif c["value"] is None or not (a["allowed_min"] <= c["value"] <= a["allowed_max"]):
                ack = {"status": "rejected", "detail": "value outside device range"}
            else:
                self.plant.actuator_values[c["actuator_id"]] = float(c["value"])
                ack = {"status": "applied", "applied_value": float(c["value"]),
                       "detail": f"SIMULATED actuator {c['command_type']}"}
                self.log(f"{c['command_type']} {c['actuator_id']} -> {c['value']} {c.get('units', '')}")
            self._post(f"/api/v1/devices/{self.device_id}/commands/{c['command_id']}/ack", ack)

    def run(self) -> None:
        interval = float(self.sim.get("publish_interval_s", 1.0))
        hb_every = float(next((d.get("heartbeat_interval_s", 5) for d in self.cfg["devices"]
                               if d["device_id"] == self.device_id), 5))
        self.log(f"virtual device {self.device_id} -> {self.api} ({self.sim.get('disclaimer')})")
        start = last_hb = last_scn = 0.0
        start = time.time()
        i = 0
        while self.duration is None or time.time() - start < self.duration:
            t0 = time.time()
            if t0 - last_scn > 2:
                self._refresh_scenario()
                last_scn = t0
            self.plant.step(interval, drift_on=self.scenario == "gradual_drift")
            if self.scenario != "device_offline":
                row = None
                if self.replay is not None:
                    row = self.replay[i % len(self.replay)]
                    i += 1
                self.send_telemetry(row)
                if t0 - last_hb >= hb_every:
                    self.heartbeat()
                    last_hb = t0
                self.handle_commands()
            time.sleep(max(0.0, interval - (time.time() - t0)))


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default=os.environ.get("OOC_API_URL", "http://127.0.0.1:8000"))
    p.add_argument("--config", default=os.environ.get("OOC_CONFIG_PATH", str(REPO / "config" / "demo.yaml")))
    p.add_argument("--scenario", default=None, help="fix a scenario instead of following the dashboard")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--token", default=os.environ.get("OOC_SIM_DEVICE_TOKEN"))
    p.add_argument("--replay", type=Path, default=None, help="CSV with one column per measurement_key")
    p.add_argument("--duration", type=float, default=None, help="seconds to run (default: forever)")
    p.add_argument("--quiet", action="store_true")
    a = p.parse_args(argv)
    cfg = yaml.safe_load(Path(a.config).read_text(encoding="utf-8"))
    if not cfg.get("simulation"):
        print("configuration has no 'simulation' section; nothing to simulate", file=sys.stderr)
        return 2
    sim = Simulator(a.api, cfg, a.scenario, a.seed, a.token, a.replay, a.duration, a.quiet)
    try:
        sim.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
