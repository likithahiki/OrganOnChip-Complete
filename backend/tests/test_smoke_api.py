"""End-to-end API smoke tests: health, ingestion, storage, history, config."""

from datetime import datetime, timedelta, timezone


def test_health_and_ready(client):
    assert client.get("/health").json()["status"] == "ok"
    r = client.get("/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["database"]["ok"] is True
    assert body["devices"]["esp32-sim-01"] == "never_seen"   # backend health != device health


def test_ingest_store_and_read_back(client, telemetry):
    r = telemetry.send({"flow_rate": 20.1, "dissolved_oxygen": 61.0, "temperature": 37.0, "ph": 7.4})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "accepted" and r.json()["stored"] == 4
    latest = {m["measurement_key"]: m for m in client.get("/api/v1/telemetry/latest").json()}
    assert latest["flow_rate"]["reading"]["value"] == 20.1
    assert latest["flow_rate"]["reading"]["source"] == "simulated"
    hist = client.get("/api/v1/telemetry/history", params={"measurement_key": "ph", "minutes": 5}).json()
    assert hist["count"] == 1 and hist["readings"][0]["timestamp_status"] == "synced"


def test_duplicate_is_idempotent(client, telemetry):
    p = telemetry.payload({"ph": 7.4})
    assert client.post("/api/v1/telemetry", json=p).json()["status"] == "accepted"
    assert client.post("/api/v1/telemetry", json=p).json()["status"] == "duplicate"
    assert client.get("/api/v1/telemetry/history", params={"measurement_key": "ph"}).json()["count"] == 1


def test_malformed_and_unknown_rejected(client, telemetry):
    assert client.post("/api/v1/telemetry", json={"device_id": "x"}).status_code == 422
    p = telemetry.payload({"ph": 7.4})
    p["device_id"] = "nope"
    assert client.post("/api/v1/telemetry", json=p).status_code == 404
    p = telemetry.payload({"ph": 7.4})
    p["readings"][0]["unit"] = "mV"   # no conversion configured
    r = client.post("/api/v1/telemetry", json=p)
    assert r.status_code == 422 and "conversion" in r.json()["rejected"][0]["reason"]


def test_simulated_device_cannot_claim_live(client, telemetry):
    p = telemetry.payload({"ph": 7.4})
    p["source"] = "live"
    assert client.post("/api/v1/telemetry", json=p).status_code == 422


def test_invalid_reading_kept_as_diagnostic(client, telemetry):
    r = telemetry.send({"temperature": None}, quality="sensor_unavailable")
    assert r.json()["stored_invalid"] == 1
    assert client.get("/api/v1/telemetry/latest").json()[2]["reading"] is None
    hist = client.get("/api/v1/telemetry/history", params={"measurement_key": "temperature",
                                                           "include_invalid": True}).json()
    assert hist["readings"][0]["quality"] == "sensor_unavailable"
    codes = [a["code"] for a in client.get("/api/v1/alerts", params={"status": "active"}).json()]
    assert "SENSOR_FAULT" in codes


def test_unsynchronised_clock_uses_server_time(client, telemetry):
    old = datetime.now(timezone.utc) - timedelta(days=3)
    p = telemetry.payload({"ph": 7.4}, ts=old)
    p["timestamp_status"] = "unsynchronized"
    assert client.post("/api/v1/telemetry", json=p).json()["timestamp_status"] == "unsynchronized"
    reading = client.get("/api/v1/telemetry/history", params={"measurement_key": "ph"}).json()["readings"][0]
    assert datetime.fromisoformat(reading["ts"]) > datetime.now(timezone.utc) - timedelta(minutes=1)


def test_config_endpoints(client):
    cfg = client.get("/api/v1/config").json()
    assert cfg["config"]["experiment_profile"]["demo_only"] is True
    ok = client.post("/api/v1/config/validate", json={"yaml": cfg["raw_yaml"]}).json()
    assert ok["valid"] is True
    bad = client.post("/api/v1/config/validate", json={"yaml": cfg["raw_yaml"].replace(
        "warning_high: 75", "warning_high: 40")}).json()
    assert bad["valid"] is False
    assert any("warning_low" in e["msg"] for e in bad["errors"])
    no_basis = client.post("/api/v1/config/validate", json={"yaml": cfg["raw_yaml"].replace(
        'limits_basis: "DEMO PLACEHOLDER - not a biological limit"\n    anomaly:\n      zscore_threshold: 5\n      max_rate',
        'anomaly:\n      zscore_threshold: 5\n      max_rate')}).json()
    assert no_basis["valid"] is False   # limits without a recorded basis are refused


def test_device_status_after_telemetry(client, telemetry, container):
    telemetry.send({"ph": 7.4})
    container.analytics.tick()
    devices = {d["device_id"]: d for d in client.get("/api/v1/devices").json()}
    assert devices["esp32-sim-01"]["status"] == "connected"
