"""Active system configuration with version history in the database."""

from __future__ import annotations

import threading

import yaml

from app.config.loader import ConfigError, config_hash, load_config_file, parse_config_text, validate_text
from app.config.schema import SystemConfig
from app.database.base import Database
from app.database.models import ConfigVersion, ExperimentProfileRecord, utcnow
from app.database.repositories import ConfigRepository, DeviceRepository
from app.services.events import EventRecorder


class ConfigManager:
    def __init__(self, db: Database, events: EventRecorder, path: str):
        self.db = db
        self.events = events
        self.path = path
        self._lock = threading.RLock()
        self._config: SystemConfig | None = None
        self._raw: str = ""
        self._version_id: int | None = None
        self._listeners: list = []

    # ---- access ---------------------------------------------------------------------
    @property
    def config(self) -> SystemConfig:
        assert self._config is not None, "configuration not loaded"
        return self._config

    @property
    def raw_text(self) -> str:
        return self._raw

    @property
    def version_id(self) -> int | None:
        return self._version_id

    @property
    def hash(self) -> str:
        return config_hash(self.config)

    def on_change(self, callback) -> None:
        self._listeners.append(callback)

    # ---- lifecycle ------------------------------------------------------------------
    def load_initial(self) -> None:
        """Load the YAML file, or keep a dashboard-applied version.

        Rule: changes made through the API (targets, profile switch, editor) survive a
        restart as long as the YAML file has not been edited since it was last loaded.
        If the file was edited, the file wins and becomes a new version.
        """
        cfg, raw = load_config_file(self.path)
        h = config_hash(cfg)
        with self.db.session() as s:
            repo = ConfigRepository(s)
            active = repo.active()
            last_file = repo.last_from_source(f"file:{self.path}")
            keep_api_version = (active is not None and active.source != f"file:{self.path}"
                                and last_file is not None and last_file.config_hash == h)
            if keep_api_version:
                try:
                    cfg, raw = parse_config_text(active.raw_text), active.raw_text
                    h = active.config_hash
                    self.events.system("config", "config_kept",
                                       f"Kept dashboard-applied configuration version {active.id} "
                                       "(YAML file unchanged since last load)", session=s)
                except ConfigError:
                    keep_api_version = False
            if keep_api_version:
                version_id = active.id
            elif active is None or active.config_hash != h:
                version = ConfigVersion(config_hash=h, config_name=cfg.config_name, raw_text=raw,
                                        source=f"file:{self.path}", created_by="system", created_at=utcnow())
                s.add(version)
                s.flush()
                repo.activate(version)
                self._record_profile(s, cfg, version.id)
                self.events.system("config", "config_loaded",
                                   f"Configuration '{cfg.config_name}' loaded from file (version {version.id})",
                                   details={"hash": h, "path": self.path}, session=s)
                version_id = version.id
            else:
                version_id = active.id
            self._sync_inventory(s, cfg, version_id)
        with self._lock:
            self._config, self._raw, self._version_id = cfg, raw, version_id

    def apply(self, text: str, actor: str) -> dict:
        report = validate_text(text)
        if not report.valid:
            return {"applied": False, **report.as_dict()}
        cfg = parse_config_text(text)
        with self.db.session() as s:
            version = ConfigVersion(config_hash=report.config_hash, config_name=cfg.config_name,
                                    raw_text=text, source="api", created_by=actor, created_at=utcnow())
            s.add(version)
            s.flush()
            ConfigRepository(s).activate(version)
            self._record_profile(s, cfg, version.id)
            self._sync_inventory(s, cfg, version.id)
            self.events.audit(actor, "config_apply", f"config_version:{version.id}",
                              {"hash": report.config_hash, "name": cfg.config_name}, session=s)
            version_id = version.id
        with self._lock:
            old = self._config
            self._config, self._raw, self._version_id = cfg, text, version_id
        for cb in self._listeners:
            cb(old, cfg)
        return {"applied": True, "version_id": version_id, **report.as_dict()}

    # ---- structured edits from the dashboard --------------------------------------------
    def _apply_data(self, data: dict, actor: str, audit_action: str, audit_details: dict) -> dict:
        header = (f"# Generated by the dashboard ({audit_action} by {actor}, {utcnow().isoformat()}).\n"
                  f"# Based on configuration version {self._version_id}. Comments from the original file are not kept.\n")
        text = header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        result = self.apply(text, actor)
        if result["applied"]:
            self.events.audit(actor, audit_action, f"config_version:{result['version_id']}", audit_details)
        return result

    def set_targets(self, changes: dict[str, dict], note: str | None, actor: str) -> dict:
        """Change target/tolerance of existing targets in the active experiment profile.

        Only targets already defined in the profile can be changed; adding a target for a new
        measurement requires the configuration editor. For non-demo profiles the approval
        (approved_by) is cleared, which blocks physical automatic control until re-approved.
        """
        cfg = self.config
        profile = cfg.experiment_profile
        unknown = [k for k in changes if k not in profile.targets]
        if unknown:
            return {"applied": False, "valid": False, "warnings": [], "live_control_blockers": [],
                    "errors": [{"loc": f"targets.{k}", "msg": "no target is defined for this measurement in the "
                                "active profile; add it in the configuration editor"} for k in unknown]}
        data = cfg.model_dump(mode="json")
        stamp = utcnow().strftime("%Y-%m-%d %H:%M UTC")
        before = {}
        for key, change in changes.items():
            t = data["experiment_profile"]["targets"][key]
            before[key] = {"target": t["target"], "tolerance": t["tolerance"]}
            t["target"] = float(change["target"])
            t["tolerance"] = float(change.get("tolerance", t["tolerance"]))
            prefix = "DEMO PLACEHOLDER - " if profile.demo_only else ""
            t["basis"] = f"{prefix}set from dashboard by {actor} on {stamp}" + (f": {note}" if note else "")
        cleared = False
        if not profile.demo_only and data["experiment_profile"].get("approved_by"):
            data["experiment_profile"]["approved_by"] = None
            cleared = True
        result = self._apply_data(data, actor, "targets_change",
                                  {"before": before, "after": changes, "note": note, "approval_cleared": cleared})
        result["approval_cleared"] = cleared
        return result

    def set_operator_approval(self, required: bool, actor: str) -> dict:
        """Switch `control.require_operator_approval`.

        Switching approval OFF is only allowed while every enabled actuator is on a simulated
        device: physical actuators always need an approved, non-demo setup (see live_control_blockers).
        """
        cfg = self.config
        if not required:
            physical = [a.actuator_id for a in cfg.actuators
                        if a.enabled and not (cfg.device(a.device_id) and cfg.device(a.device_id).simulated)]
            if physical:
                return {"applied": False, "valid": False, "warnings": [], "live_control_blockers": [],
                        "errors": [{"loc": "control.require_operator_approval",
                                    "msg": "operator approval can only be switched off when all enabled actuators "
                                           f"are simulated (physical: {', '.join(physical)})"}]}
        if cfg.control.require_operator_approval == required:
            return {"applied": True, "unchanged": True, "version_id": self._version_id, "valid": True,
                    "errors": [], "warnings": [], "live_control_blockers": []}
        data = cfg.model_dump(mode="json")
        data["control"]["require_operator_approval"] = required
        return self._apply_data(data, actor, "approval_mode", {"require_operator_approval": required})

    def select_profile(self, profile_id: str, actor: str) -> dict:
        """Make one of `profile_presets` the active experiment profile."""
        cfg = self.config
        preset = cfg.preset(profile_id)
        if preset is None:
            return {"applied": False, "valid": False, "warnings": [], "live_control_blockers": [],
                    "errors": [{"loc": "profile_id", "msg": f"no preset '{profile_id}' in the configuration"}]}
        data = cfg.model_dump(mode="json")
        previous = data["experiment_profile"]
        data["experiment_profile"] = preset.model_dump(mode="json")
        # keep the previously active profile available for switching back
        if previous["profile_id"] not in {p["profile_id"] for p in data["profile_presets"]}:
            data["profile_presets"].insert(0, previous)
        if data["operating_mode"] not in preset.allowed_modes:
            data["operating_mode"] = "monitoring" if "monitoring" in preset.allowed_modes else preset.allowed_modes[0]
        return self._apply_data(data, actor, "profile_select",
                                {"from": previous["profile_id"], "to": profile_id})

    # ---- helpers ----------------------------------------------------------------------
    @staticmethod
    def _record_profile(s, cfg: SystemConfig, version_id: int) -> None:
        p = cfg.experiment_profile
        s.add(ExperimentProfileRecord(profile_id=p.profile_id, name=p.name, version=p.version,
                                      configuration_json=p.model_dump(mode="json"),
                                      approved_by=p.approved_by, config_version_id=version_id))

    @staticmethod
    def _sync_inventory(s, cfg: SystemConfig, version_id: int) -> None:
        repo = DeviceRepository(s)
        for d in cfg.devices:
            repo.upsert_definition(d.device_id, d.display_name or d.device_id, d.board,
                                   d.firmware_version, d.simulated)
        for sensor in cfg.sensors:
            repo.upsert_sensor(sensor_id=sensor.sensor_id, device_id=sensor.device_id,
                               measurement_key=sensor.measurement_key, model=sensor.model,
                               interface=sensor.interface, unit=sensor.unit, enabled=sensor.enabled,
                               source=sensor.source, config_version=version_id)

    def safe_view(self) -> dict:
        """Configuration as JSON. The YAML holds no secrets by design (secrets are env vars)."""
        return {
            "version_id": self._version_id,
            "hash": self.hash,
            "config": self.config.model_dump(mode="json"),
        }
