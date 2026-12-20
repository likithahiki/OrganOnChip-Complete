"""Schema tests for ``simulation_parameters`` and per-actuator ``safe_state_policy``."""

import copy

import pytest
import yaml
from pydantic import ValidationError

from app.config.loader import load_config_file
from app.config.schema import ActuatorDef, SimulationParameterDef, SystemConfig
from tests.conftest import DEMO, REPO

PARAMS = ("ph", "temperature", "oxygen", "flow")


def _demo_raw() -> dict:
    return yaml.safe_load(DEMO.read_text(encoding="utf-8"))


def _valid_param(**over) -> dict:
    base = dict(
        unit="pH", initial=7.4, target=7.4, min=6.6, max=8.2,
        warning_low=7.2, warning_high=7.6, critical_low=7.0, critical_high=7.8,
        significant_change=0.1, basis="DEMO PLACEHOLDER - test",
    )
    base.update(over)
    return base


def test_demo_defines_four_provisional_parameters():
    cfg, _ = load_config_file(DEMO)
    sp = cfg.simulation_parameters
    assert sp is not None
    assert [n for n, _ in sp.items()] == list(PARAMS)
    for name, p in sp.items():
        assert p.validated is False
        assert "NOT VALIDATED" in p.basis
        m = cfg.measurement(p.measurement_key)
        assert m is not None and m.unit == p.unit, name
    assert sp.oxygen.measurement_key == "dissolved_oxygen"
    assert sp.oxygen.oxygen_kind == "dissolved_oxygen"
    assert sp.flow.actuator_id == "perfusion_pump"
    # Demo values satisfy the strict run-time ordering as well.
    for _, p in sp.items():
        chain = [p.min, p.critical_low, p.warning_low, p.target,
                 p.warning_high, p.critical_high, p.max]
        assert chain[0] <= chain[1] < chain[2] < chain[3] < chain[4] < chain[5] <= chain[6]
        assert p.min <= p.initial <= p.max


def test_template_accepts_all_tbd_parameters():
    cfg, _ = load_config_file(REPO / "config" / "system.example.yaml")
    sp = cfg.simulation_parameters
    assert sp is not None
    for _, p in sp.items():
        assert p.unit == "TBD" and p.initial is None and not p.has_values


def test_valid_parameter_accepted():
    SimulationParameterDef(**_valid_param())


@pytest.mark.parametrize(
    "over",
    [
        {"warning_low": 7.9},           # warning_low > target
        {"critical_high": 7.5},         # critical_high < warning_high
        {"min": 7.1},                   # min > critical_low
        {"max": 7.7},                   # max < critical_high
        {"initial": 9.0},               # initial above max
        {"initial": 6.0},               # initial below min
    ],
)
def test_ordering_and_initial_violations_rejected(over):
    with pytest.raises(ValidationError):
        SimulationParameterDef(**_valid_param(**over))


def test_values_without_basis_rejected():
    with pytest.raises(ValidationError):
        SimulationParameterDef(**_valid_param(basis="NOT CONFIGURED"))


def test_missing_parameter_and_unknown_refs_rejected():
    raw = _demo_raw()
    missing = copy.deepcopy(raw)
    del missing["simulation_parameters"]["flow"]
    with pytest.raises(ValidationError):
        SystemConfig.model_validate(missing)

    bad_actuator = copy.deepcopy(raw)
    bad_actuator["simulation_parameters"]["ph"]["actuator_id"] = "no_such_pump"
    with pytest.raises(ValidationError, match="unknown actuator"):
        SystemConfig.model_validate(bad_actuator)

    bad_unit = copy.deepcopy(raw)
    bad_unit["simulation_parameters"]["oxygen"]["unit"] = "mg/L"
    with pytest.raises(ValidationError, match="differs from measurement unit"):
        SystemConfig.model_validate(bad_unit)

    misplaced_kind = copy.deepcopy(raw)
    misplaced_kind["simulation_parameters"]["flow"]["oxygen_kind"] = "supply_rate"
    with pytest.raises(ValidationError, match="oxygen_kind"):
        SystemConfig.model_validate(misplaced_kind)


def test_safe_state_policy_default_and_values():
    a = ActuatorDef(actuator_id="a1", device_id="d1", display_name="A")
    assert a.safe_state_policy == "set_value"
    assert ActuatorDef(
        actuator_id="a1", device_id="d1", display_name="A", safe_state_policy="hold"
    ).safe_state_policy == "hold"
    with pytest.raises(ValidationError):
        ActuatorDef(actuator_id="a1", device_id="d1", display_name="A", safe_state_policy="off")
