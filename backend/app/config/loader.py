"""Load and validate the system configuration YAML."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.config.schema import SystemConfig, collect_warnings, live_control_blockers


class ConfigError(Exception):
    def __init__(self, errors: list[dict]):
        self.errors = errors
        super().__init__("; ".join(f"{e['loc']}: {e['msg']}" for e in errors))


@dataclass
class ValidationReport:
    valid: bool
    errors: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    live_control_blockers: list[str] = field(default_factory=list)
    config_hash: str | None = None

    def as_dict(self) -> dict:
        return {
            "valid": self.valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "live_control_blockers": self.live_control_blockers,
            "config_hash": self.config_hash,
        }


def parse_config_text(text: str) -> SystemConfig:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError([{"loc": "yaml", "msg": str(exc)}]) from exc
    if not isinstance(data, dict):
        raise ConfigError([{"loc": "yaml", "msg": "configuration must be a YAML mapping"}])
    try:
        return SystemConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            [
                {"loc": ".".join(str(p) for p in err["loc"]) or "config", "msg": err["msg"]}
                for err in exc.errors()
            ]
        ) from exc


def load_config_file(path: str | Path) -> tuple[SystemConfig, str]:
    text = Path(path).read_text(encoding="utf-8")
    return parse_config_text(text), text


def config_hash(cfg: SystemConfig) -> str:
    canonical = json.dumps(cfg.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def validate_text(text: str) -> ValidationReport:
    try:
        cfg = parse_config_text(text)
    except ConfigError as exc:
        return ValidationReport(valid=False, errors=exc.errors)
    return ValidationReport(
        valid=True,
        warnings=collect_warnings(cfg),
        live_control_blockers=live_control_blockers(cfg),
        config_hash=config_hash(cfg),
    )
