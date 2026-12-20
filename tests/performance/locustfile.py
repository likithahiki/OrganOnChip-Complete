"""Load test: telemetry ingestion + concurrent dashboard readers.

  backend\\.venv\\Scripts\\locust -f tests/performance/locustfile.py --host http://127.0.0.1:8000 \
      --headless -u 20 -r 5 -t 60s --csv data/locust

Run against a throwaway database (each simulated device uses its own boot id).
"""

import random
import uuid
from datetime import datetime, timezone

from locust import HttpUser, between, task

SENSORS = [("sim-flow-01", "flow_rate", "uL/min", 20.0), ("sim-do-01", "dissolved_oxygen", "%", 60.0),
           ("sim-temp-01", "temperature", "degC", 37.0), ("sim-ph-01", "ph", "pH", 7.4)]


class Device(HttpUser):
    weight = 3
    wait_time = between(0.05, 0.2)

    def on_start(self):
        self.boot = uuid.uuid4().hex[:12]
        self.seq = 0

    @task
    def telemetry(self):
        self.seq += 1
        self.client.post("/api/v1/telemetry", name="POST /telemetry", json={
            "device_id": "esp32-sim-01", "firmware_version": "load", "boot_id": self.boot,
            "sequence_number": self.seq, "device_timestamp": datetime.now(timezone.utc).isoformat(),
            "timestamp_status": "synced", "operating_mode": "simulation", "source": "simulated",
            "readings": [{"sensor_id": s, "measurement_key": k, "unit": u, "value": b + random.gauss(0, 0.2)}
                         for s, k, u, b in SENSORS]})


class Dashboard(HttpUser):
    weight = 1
    wait_time = between(1, 2)

    @task(3)
    def status(self):
        self.client.get("/api/v1/system/status")

    @task(2)
    def analytics(self):
        self.client.get("/api/v1/analytics/summary")

    @task(1)
    def history(self):
        self.client.get("/api/v1/telemetry/history", params={"measurement_key": "dissolved_oxygen", "minutes": 15},
                        name="GET /telemetry/history")
