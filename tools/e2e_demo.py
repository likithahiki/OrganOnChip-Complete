"""Scripted run of the event demonstration against a running backend + simulator.

  backend\\.venv\\Scripts\\python tools\\e2e_demo.py [--api http://127.0.0.1:8000] [--dataset data\\demo_phenotypes.zip]

Steps (each prints PASS/FAIL): health, simulated labelling, stored history,
drift -> alert + proposal, approval -> simulated actuator ack -> verification,
actuator timeout -> FAULT, emergency stop, audit history, optional dataset training.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx

results: list[tuple[str, bool, str]] = []
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""), flush=True)
    return ok


def wait_for(fn, timeout: float, interval: float = 1.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    return None


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--api", default="http://127.0.0.1:8000")
    p.add_argument("--token", default=None)
    p.add_argument("--dataset", default=None)
    a = p.parse_args()
    c = httpx.Client(base_url=a.api, timeout=30, headers={"Authorization": f"Bearer {a.token}"} if a.token else {})
    g = lambda path, **kw: c.get(path, **kw).json()  # noqa: E731

    check("backend health", c.get("/health").status_code == 200)
    ready = wait_for(lambda: c.get("/ready").json().get("devices", {}).get("esp32-sim-01") == "connected", 30)
    check("simulated device connected", bool(ready))
    c.post("/api/v1/simulation/scenario", json={"scenario": "normal"})
    c.post("/api/v1/control/mode", json={"mode": "simulation"})
    st = g("/api/v1/control/status")
    if st["state"] == "FAULT":
        c.post("/api/v1/control/fault/reset", json={"reason": "demo start"})
    if st.get("estop"):
        c.post("/api/v1/control/emergency-stop/reset", json={"reason": "demo start"})
    time.sleep(6)
    status = g("/api/v1/system/status")
    check("data labelled SIMULATED", status["data_sources"] == ["simulated"] and status["demo_only"],
          f"sources={status['data_sources']}")
    hist = g("/api/v1/telemetry/history", params={"measurement_key": "dissolved_oxygen", "minutes": 5})
    check("readings stored with timestamps", hist["count"] >= 3 and hist["readings"][-1]["timestamp_status"] == "synced",
          f"{hist['count']} readings")

    print("... triggering gradual drift (dissolved oxygen falls ~4 %/min in the demo profile)", flush=True)
    c.post("/api/v1/simulation/scenario", json={"scenario": "gradual_drift"})
    proposal = wait_for(lambda: g("/api/v1/control/status")["active_proposal"], 240, 2)
    check("decision engine proposed an adjustment", bool(proposal), proposal["reason"] if proposal else "no proposal")
    alerts = {x["code"] for x in g("/api/v1/alerts", params={"status": "active"})}
    check("analytics raised an alert during drift", bool(alerts & {"WARNING_LOW", "RAPID_CHANGE", "SPIKE"}), str(sorted(alerts)))
    if proposal:
        r = c.post("/api/v1/control/approve", json={"proposal_id": proposal["id"], "note": "e2e demo"})
        check("operator approval accepted", r.status_code == 200, r.text[:200])
        cmd = wait_for(lambda: next((x for x in g("/api/v1/control/commands", params={"limit": 5})
                                     if x["proposal_id"] == proposal["id"] and x["result"] not in ("pending", "sent")), None), 20)
        check("simulated actuator acknowledged", bool(cmd) and cmd["ack_status"] == "applied",
              f"result={cmd['result'] if cmd else None}")
        done = wait_for(lambda: next((x for x in g("/api/v1/control/commands", params={"limit": 5})
                                      if x["proposal_id"] == proposal["id"] and x["verification"]), None), 60, 2)
        check("response verified from subsequent readings", bool(done),
              done["verification"]["message"] if done else "no verification")

    print("... actuator timeout scenario", flush=True)
    c.post("/api/v1/simulation/scenario", json={"scenario": "actuator_timeout"})
    st = g("/api/v1/control/status")
    if st["state"] == "FAULT":
        c.post("/api/v1/control/fault/reset", json={"reason": "continue demo"})
    time.sleep(3)
    pump = next(x for x in g("/api/v1/control/status")["actuators"] if x["actuator_id"] == "perfusion_pump")
    target = max(0, min(50, (pump["current_value"] or 20) + 1))
    r = c.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": target, "note": "timeout test"})
    check("manual command dispatched", r.status_code == 200, r.text[:200])
    fault = wait_for(lambda: g("/api/v1/control/status")["state"] == "FAULT", 30)
    check("unacknowledged command -> FAULT, automatic actions blocked", bool(fault))
    blocked = c.post("/api/v1/control/proposals", json={"actuator_id": "perfusion_pump", "value": target})
    check("new commands refused while in FAULT", blocked.status_code == 409)

    c.post("/api/v1/simulation/scenario", json={"scenario": "normal"})
    r = c.post("/api/v1/control/emergency-stop", json={"reason": "e2e demo"})
    check("emergency stop", r.status_code == 200 and g("/api/v1/control/status")["state"] == "EMERGENCY_STOP")
    c.post("/api/v1/control/emergency-stop/reset", json={"reason": "demo complete"})
    audit = {e["event_type"] for e in g("/api/v1/events", params={"kind": "audit", "limit": 200})}
    check("audit history recorded", {"proposal_approve", "manual_command", "emergency_stop"} <= audit, str(sorted(audit))[:200])

    if a.dataset:
        path = Path(a.dataset)
        with open(path, "rb") as f:
            r = c.post("/api/v1/ml/datasets", files={"file": (path.name, f)}, data={"name": "Synthetic phenotypes"})
        ds_id = r.json()["id"]
        ds = wait_for(lambda: (lambda d: d if d["status"] in ("ready", "failed") else None)(g(f"/api/v1/ml/datasets/{ds_id}")), 300, 2)
        check("dataset uploaded and profiled", bool(ds) and ds["status"] == "ready", str(ds["profile"]["classes"]) if ds else "")
        if ds and ds["status"] == "ready":
            job = c.post("/api/v1/ml/train", json={
                "dataset_id": ds_id, "target_column": "label", "plot_title": "Organ-on-a-Chip Cellular Phenotyping",
                "class_order": ["Ring", "Trophozoite", "Schizont", "Gametocyte", "Uninfected"],
                "model_name": "Synthetic phenotype classifier"}).json()
            j = wait_for(lambda: (lambda x: x if x["status"] in ("completed", "failed") else None)(g(f"/api/v1/ml/jobs/{job['id']}")), 900, 3)
            ok = bool(j) and j["status"] == "completed"
            m = g(f"/api/v1/ml/models/{j['model_id']}") if ok else None
            check("model trained", ok, (f"accuracy={m['metrics']['accuracy']:.3f} f1_macro={m['metrics']['f1_macro']:.3f} "
                                        f"embedding={m['output']['embedding']['method']}") if m else (j or {}).get("error", ""))
            if m:
                out = Path(a.dataset).parent / "e2e_figures"
                out.mkdir(exist_ok=True)
                for name in ("confusion_matrix.png", "embedding.png"):
                    (out / name).write_bytes(c.get(f"/api/v1/ml/models/{m['id']}/artifacts/{name}").content)
                print(f"figures saved to {out}")

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
