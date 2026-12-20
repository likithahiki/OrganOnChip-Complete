"""Example tests for the Event_Log history and CSV export endpoints (task 5.3).

Requirements 23.3, 24.1-24.6.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime

from app.database.repositories import UserRepository
from app.services.event_log_query import csv_safe, describe
from tests.conftest import TEST_ADMIN
from tests.test_simulation_routes import default_settings

URL = "/api/v1/event-log"


def _start_simulation(client) -> dict:
    r = client.post("/api/v1/simulation/start", json={"settings": default_settings(client)})
    assert r.status_code == 201, r.text
    return r.json()


def _admin_id(container) -> str:
    with container.db.session() as s:
        return UserRepository(s).by_username(TEST_ADMIN).id


def test_filters_by_category_severity_user_and_date_range(client, container):
    uid = _admin_id(container)
    log = container.event_log
    assert log.log("ai_training", "events.model_trained", {"model": "m v1"}, result="completed")
    assert log.log("safety", "events.emergency_stop", {"reason": "test"}, severity="critical")
    assert log.log_user(uid, "user_activity", "events.user_action", {"action": "probe", "target": "x"})

    training = client.get(URL, params={"category": "ai_training"}).json()["items"]
    assert training and {e["category"] for e in training} == {"ai_training"}
    assert any(e["description_key"] == "events.model_trained" for e in training)

    both = client.get(URL, params=[("category", "ai_training"), ("category", "safety")]).json()["items"]
    assert {e["category"] for e in both} == {"ai_training", "safety"}

    critical = client.get(URL, params={"severity": "critical"}).json()["items"]
    assert [e["description_key"] for e in critical] == ["events.emergency_stop"]

    by_user = client.get(URL, params={"user": TEST_ADMIN}).json()["items"]
    assert by_user and all(e["actor"]["user_id"] == uid for e in by_user)
    mine = next(e for e in by_user if e["description_key"] == "events.user_action")
    assert mine["actor"] == {"type": "user", "user_id": uid, "username": TEST_ADMIN}
    assert set(mine) == {"id", "timestamp", "actor", "simulation_id", "simulation_display_id", "category",
                         "severity", "description_key", "params", "previous_value", "new_value", "result"}
    assert client.get(URL, params={"user": "nobody"}).json()["items"] == []

    everything = client.get(URL, params={"limit": 1000}).json()["items"]
    stamps = [datetime.fromisoformat(e["timestamp"]) for e in everything]
    assert stamps == sorted(stamps, reverse=True)  # newest first
    newest = stamps[0]
    after = client.get(URL, params={"from": newest.isoformat()}).json()["items"]
    assert after and all(datetime.fromisoformat(e["timestamp"]) >= newest for e in after)
    before = client.get(URL, params={"to": stamps[1].isoformat()}).json()["items"]
    assert before and all(datetime.fromisoformat(e["timestamp"]) <= stamps[1] for e in before)
    assert client.get(URL, params={"from": "2000-01-01T00:00:00", "to": "2000-01-02T00:00:00"}).json()["items"] == []

    bad = client.get(URL, params={"category": "nope"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_category"
    assert client.get(URL, params={"from": "2030-01-01T00:00:00", "to": "2020-01-01T00:00:00"}).json()["code"] \
        == "invalid_range"


def test_cursor_pagination_visits_every_row_once(client, container):
    for i in range(7):
        container.event_log.log("sensor", "events.sensor_anomaly", {"parameter": f"p{i}", "code": "SPIKE"})
    total = len(client.get(URL, params={"limit": 1000}).json()["items"])
    seen, cursor, pages = [], None, 0
    while True:
        params = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        body = client.get(URL, params=params).json()
        assert len(body["items"]) <= 3 and body["limit"] == 3
        seen += [e["id"] for e in body["items"]]
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == total and pages == -(-total // 3)
    assert client.get(URL, params={"limit": 1001}).status_code == 422
    assert client.get(URL, params={"cursor": "garbage!"}).json()["code"] == "invalid_cursor"


def test_simulation_filter_accepts_internal_or_display_id_and_q_searches(client, container):
    sim = _start_simulation(client)
    container.event_log.log("sensor", "events.sensor_stale", {"parameter": "ph", "code": "STALE_DATA"},
                            simulation_id=sim["id"])
    by_display = client.get(URL, params={"simulation": "sim-0001"}).json()["items"]
    by_id = client.get(URL, params={"simulation": sim["id"]}).json()["items"]
    assert by_display and [e["id"] for e in by_display] == [e["id"] for e in by_id]
    assert all(e["simulation_id"] == sim["id"] and e["simulation_display_id"] == "SIM-0001" for e in by_display)
    assert {"events.simulation_started", "events.sensor_stale"} <= {e["description_key"] for e in by_display}
    assert client.get(URL, params={"simulation": "SIM-9999"}).json()["items"] == []

    searched = client.get(URL, params={"q": "SIM-0001"}).json()["items"]
    assert {e["id"] for e in by_display} <= {e["id"] for e in searched}
    stale = client.get(URL, params={"q": "sensor_stale"}).json()["items"]
    assert [e["description_key"] for e in stale] == ["events.sensor_stale"]
    assert client.get(URL, params={"q": "%"}).json()["items"] == []  # wildcards are literal

    listed = client.get("/api/v1/simulations").json()
    assert listed[0]["display_id"] == "SIM-0001" and listed[0]["event_count"] == len(by_display)


def test_csv_export_has_bom_header_and_neutralises_formulas(client, container):
    container.event_log.log("user_activity", "events.user_action", {"action": "=HYPERLINK(\"x\")", "target": "@t"},
                            prev="-5", new="+cmd|' /C calc'!A0", result="ok")
    r = client.get(f"{URL}/export.csv", params={"category": "user_activity", "lang": "te"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    raw = r.content
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert rows[0] == ["timestamp", "simulation", "category", "severity", "actor", "description",
                       "description_key", "parameters", "previous_value", "new_value", "result"]
    row = next(x for x in rows[1:] if x[6] == "events.user_action")
    assert row[2] == "user_activity" and row[10] == "ok"
    assert row[8] == "-5"                       # plain numbers are kept
    assert row[9] == "'+cmd|' /C calc'!A0"      # formula-like cells are prefixed
    for cell in row:
        assert not cell.startswith(("=", "+", "@")) and (not cell.startswith("-") or cell == "-5")
    assert client.get(f"{URL}/export.csv", params={"severity": "loud"}).status_code == 422


def test_requires_sign_in_and_offers_no_write_methods(client):
    auth = client.headers.pop("Authorization")
    try:
        assert client.get(URL).status_code == 401
        assert client.get(f"{URL}/export.csv").status_code == 401
    finally:
        client.headers["Authorization"] = auth
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)(URL).status_code == 405


def test_csv_safe_and_describe_helpers():
    assert csv_safe("=1+1") == "'=1+1" and csv_safe("@x") == "'@x" and csv_safe("-1.5") == "-1.5"
    assert csv_safe(None) == "" and csv_safe({"a": 1}) == '{"a": 1}'
    assert describe("events.no_such_key", {}, "hi") == "events.no_such_key"
    text = describe("events.logout", {"username": "ravi"}, "en")
    assert "ravi" in text and "{" not in text
