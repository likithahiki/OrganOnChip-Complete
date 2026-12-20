"""Shared fixtures: an isolated backend (temp SQLite DB, demo config, no background loops)."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.config.settings import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

DEMO = REPO / "config" / "demo.yaml"
DEVICE = "esp32-sim-01"


def make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}", config_path=str(DEMO),
                data_dir=str(tmp_path / "data"), frontend_dist=str(tmp_path / "nodist"),
                background_services=False, log_json=False, log_level="WARNING", operator_tokens="",
                device_tokens="", _env_file=None)
    base.update(overrides)
    return Settings(**base)


TEST_ADMIN = "local-dev"  # same name as the pre-auth actor, so existing actor assertions still hold
TEST_ADMIN_PASSWORD = "test-admin-password"


def sign_in(c: TestClient, username: str = TEST_ADMIN, role: str = "admin") -> TestClient:
    """Sign a started TestClient in with a bearer session, creating the user on first use.

    Uses a low-cost Argon2id hasher so the suite stays fast.
    """
    from argon2 import PasswordHasher

    from app.api.deps import build_auth_service
    from app.database.repositories import UserRepository

    container = c.app.state.container
    auth = build_auth_service(container, hasher=PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1))
    container.auth = auth
    with container.db.session() as s:
        user = UserRepository(s).by_username(username)
        user_id = user.id if user else None
    if user_id is None:
        user_id = auth.create_user(username=username, email=f"{username}@test.local", role=role,
                                   password=TEST_ADMIN_PASSWORD, actor="test", must_change=False)["user_id"]
    c.headers["Authorization"] = f"Bearer {auth.open_session(user_id).token}"
    return c


@pytest.fixture
def client(tmp_path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as c:
        yield sign_in(c)


@pytest.fixture
def container(client):
    return client.app.state.container


class Telemetry:
    """Helper that posts readings for the demo sensors with an increasing sequence number."""

    SENSORS = {"flow_rate": "sim-flow-01", "dissolved_oxygen": "sim-do-01", "temperature": "sim-temp-01",
               "ph": "sim-ph-01"}
    UNITS = {"flow_rate": "uL/min", "dissolved_oxygen": "%", "temperature": "degC", "ph": "pH"}

    def __init__(self, client):
        self.client = client
        self.seq = 0

    def payload(self, values: dict, quality: str = "ok", ts: datetime | None = None, **extra) -> dict:
        self.seq += 1
        ts = ts or datetime.now(timezone.utc)
        return {"device_id": DEVICE, "firmware_version": "sim-test", "boot_id": "test-boot",
                "sequence_number": self.seq, "device_timestamp": ts.isoformat(), "timestamp_status": "synced",
                "operating_mode": "simulation", "source": "simulated",
                "readings": [{"sensor_id": self.SENSORS[k], "measurement_key": k, "value": v,
                              "unit": self.UNITS[k], "quality": quality} for k, v in values.items()], **extra}

    def send(self, values: dict, **kw):
        return self.client.post("/api/v1/telemetry", json=self.payload(values, **kw))


@pytest.fixture
def telemetry(client):
    return Telemetry(client)
