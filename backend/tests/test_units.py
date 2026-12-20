"""Unit tests: configuration rules, normalisation, analytics, decision engine, interlocks, state machine."""

import numpy as np
import pytest

from app.analytics.anomaly import detect_conditions
from app.analytics.descriptive import compute_window_stats
from app.config.loader import ConfigError, load_config_file, parse_config_text, validate_text
from app.config.schema import MeasurementDef, UnitConversion
from app.decision.engine import evaluate_rule, verify_response
from app.decision.state_machine import ControlState as S, InvalidTransition, check_transition
from app.safety.interlocks import check_command
from app.sensors.normalize import UnitMismatch, normalize
from tests.conftest import DEMO, REPO


def test_demo_and_template_configs_valid():
    assert validate_text(DEMO.read_text()).valid
    report = validate_text((REPO / "config" / "system.example.yaml").read_text())
    assert report.valid
    assert any("hardware NOT verified" in w for w in report.warnings)
    assert report.live_control_blockers


def test_config_rejects_unknown_refs():
    text = DEMO.read_text().replace("measurement_key: flow_rate\n    unit", "measurement_key: nope\n    unit", 1)
    with pytest.raises(ConfigError):
        parse_config_text(text)


def test_unit_conversion_only_when_configured():
    m = MeasurementDef(measurement_key="t", display_name="T", unit="degC",
                       unit_conversions=[UnitConversion(from_unit="degF", scale=5 / 9, offset=-160 / 9, basis="SI definition")])
    assert normalize(212.0, "degF", "ok", m).value == pytest.approx(100.0)
    with pytest.raises(UnitMismatch):
        normalize(1.0, "K", "ok", m)


def test_validated_range_marks_suspect():
    m = MeasurementDef(measurement_key="t", display_name="T", unit="u", valid_min=0, valid_max=10, limits_basis="spec")
    n = normalize(11, "u", "ok", m)
    assert n.quality == "suspect" and not n.valid
    assert normalize(float("nan"), "u", "ok", m).quality == "invalid"


def test_window_stats_trend():
    t = np.arange(60, dtype=float)
    s = compute_window_stats(t, 2.0 + 0.1 * t, now=60, window_s=60, expected_interval_s=1)
    assert s.trend == "rising" and s.slope_per_min == pytest.approx(6.0)
    assert s.completeness == pytest.approx(1.0)


def test_spike_and_warning_detection():
    cfg, _ = load_config_file(DEMO)
    m = cfg.measurement("dissolved_oxygen")
    t = np.arange(30, dtype=float)
    v = 60 + np.random.default_rng(0).normal(0, 0.3, 30)
    v[-1] = 30
    stats = compute_window_stats(t, v, now=30, window_s=30, expected_interval_s=1)
    codes = {c.code for c in detect_conditions(m, stats, t, v, {}, 5)}
    assert {"SPIKE", "WARNING_LOW"} <= codes


def _rule_inputs():
    cfg, _ = load_config_file(DEMO)
    rule = cfg.control_rules[0]
    return cfg, rule, cfg.measurement(rule.measurement_key), cfg.experiment_profile.targets[rule.measurement_key], \
        cfg.actuator(rule.actuator_id)


def test_decision_direction_and_clamp():
    cfg, rule, m, target, act = _rule_inputs()
    stats = {"count": 15, "latest_age_s": 1, "completeness": 1.0, "mean": 70.0, "latest": 70.0}
    d = evaluate_rule(rule, m, target, act, 20.0, stats, None, None)
    assert d.action == "propose" and d.proposed_value == 15.0   # too high -> reduce perfusion by max step
    d = evaluate_rule(rule, m, target, act, 2.0, stats, None, None)
    assert d.proposed_value == 0.0                               # clamped at allowed_min
    d = evaluate_rule(rule, m, target, act, 0.0, stats, None, None)
    assert d.action == "none" and d.alert[0] == "ACTUATOR_AT_LIMIT"


def test_decision_requires_quality_and_target():
    cfg, rule, m, target, act = _rule_inputs()
    stats = {"count": 15, "latest_age_s": 1, "completeness": 0.3, "mean": 50.0}
    assert evaluate_rule(rule, m, target, act, 20.0, {**stats, "latest_age_s": 60}, None, None).alert[0] == \
        "STALE_DATA_BLOCKED_CONTROL"
    assert evaluate_rule(rule, m, target, act, 20.0, stats, None, None).alert[0] == "LOW_DATA_QUALITY"
    stats["completeness"] = 1.0
    assert evaluate_rule(rule, m, None, act, 20.0, stats, None, None).action == "none"
    assert evaluate_rule(rule, m, target, act, None, stats, None, None).alert[0] == "ACTUATOR_STATE_UNKNOWN"


def test_verify_response():
    assert verify_response(-10, -2, 4, 0.2)[0]
    assert verify_response(-10, -7, 1, 0.2)[0]
    assert not verify_response(-10, -9.5, 1, 0.2)[0]
    assert not verify_response(-10, None, 1, 0.2)[0]


def test_interlocks_physical_actuator_blocked():
    cfg, _ = load_config_file(REPO / "config" / "system.example.yaml")
    a = cfg.actuators[0]
    v = check_command(cfg, "manual", a, 1.0, 0.0, False, False, False, automatic=False)
    assert any("disabled" in x for x in v) and any("not verified" in x for x in v)


def test_state_machine_rejects_illegal_transition():
    check_transition(S.SIMULATION, S.PROPOSAL_PENDING)
    with pytest.raises(InvalidTransition):
        check_transition(S.EMERGENCY_STOP, S.ACTUATING)
    with pytest.raises(InvalidTransition):
        check_transition(S.FAULT, S.ACTUATING)


def test_completeness_after_startup_and_with_gaps():
    t = np.arange(10, dtype=float)               # 10 readings, system up for 10 s of a 300 s window
    s = compute_window_stats(t, np.ones(10), now=10, window_s=300, expected_interval_s=1)
    assert s.completeness > 0.9
    t = np.concatenate([np.arange(0, 10), np.arange(50, 60)]).astype(float)   # 40 s gap
    s = compute_window_stats(t, np.ones(20), now=60, window_s=300, expected_interval_s=1)
    assert s.completeness < 0.4
