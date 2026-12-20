"""Example tests for the authoritative simulation-config validator (Req 10.1-10.5)."""

import copy
import math

import pytest

from app.config.loader import load_config_file
from app.simulation.validator import (
    CODES,
    PARAMETERS,
    Violation,
    ordering_holds,
    validate,
)
from tests.conftest import DEMO, REPO

FIELDS = ("initial", "target", "min", "max", "warning_low", "warning_high",
          "critical_low", "critical_high", "significant_change")


@pytest.fixture(scope="module")
def cfg():
    return load_config_file(DEMO)[0]


@pytest.fixture()
def settings(cfg):
    """Demo defaults as a user submission."""
    return {
        name: {f: getattr(p, f) for f in FIELDS} | {"unit": p.unit}
        for name, p in cfg.simulation_parameters.items()
    }


def _codes(violations):
    return [(v.parameter, v.field, v.code) for v in violations]


def _chain(**over):
    base = dict(min=0, critical_low=1, warning_low=2, target=3,
                warning_high=4, critical_high=5, max=6)
    base.update(over)
    return base


def test_ordering_predicate_strict_and_inclusive_ends():
    assert ordering_holds(_chain())
    # Ends may touch (min == critical_low, critical_high == max).
    assert ordering_holds(_chain(min=1, max=5))
    # Inner links are strict.
    assert not ordering_holds(_chain(warning_low=3))
    assert not ordering_holds(_chain(critical_low=2))
    assert not ordering_holds(_chain(warning_high=5))
    # Missing or non-finite values fail the predicate.
    assert not ordering_holds({k: v for k, v in _chain().items() if k != "target"})
    assert not ordering_holds(_chain(target=math.nan))


def test_demo_defaults_are_valid(settings, cfg):
    assert validate(settings, cfg) == []


def test_missing_parameter_named(settings, cfg):
    del settings["flow"]
    assert _codes(validate(settings, cfg)) == [("flow", None, "parameter_missing")]


def test_unknown_parameter_reported(settings, cfg):
    settings["co2"] = {}
    assert _codes(validate(settings, cfg)) == [("co2", None, "unknown_parameter")]


@pytest.mark.parametrize(
    ("value", "code"),
    [(None, "value_missing"), ("7.4", "not_a_number"), (True, "not_a_number"),
     (math.nan, "not_finite"), (math.inf, "not_finite")],
)
def test_non_numeric_values_rejected(settings, cfg, value, code):
    settings["ph"]["target"] = value
    assert _codes(validate(settings, cfg)) == [("ph", "target", code)]


def test_equal_inner_thresholds_violate_strict_order(settings, cfg):
    p = settings["temperature"]
    p["warning_low"] = p["target"]
    v = validate(settings, cfg)
    assert len(v) == 1
    assert (v[0].parameter, v[0].field, v[0].code) == ("temperature", "warning_low", "order_violation")
    assert v[0].params["other_field"] == "target"
    assert v[0].params["relation"] == "<"


def test_one_entry_per_violated_rule(settings, cfg):
    p = settings["ph"]
    # warning_high below target AND below warning_low: breaks target<warning_high only
    # (warning_high<critical_high still holds), plus initial out of range.
    p["warning_high"] = p["target"] - 0.05
    p["initial"] = p["max"] + 1
    assert _codes(validate(settings, cfg)) == [
        ("ph", "target", "order_violation"),
        ("ph", "initial", "initial_out_of_range"),
    ]


def test_initial_must_lie_within_min_max(settings, cfg):
    p = settings["oxygen"]
    p["initial"] = p["min"] - 0.001
    v = validate(settings, cfg)
    assert _codes(v) == [("oxygen", "initial", "initial_out_of_range")]
    assert v[0].params == {"value": p["initial"], "min": p["min"], "max": p["max"]}


def test_min_max_outside_hard_bounds(settings, cfg):
    hard = cfg.simulation_parameters.flow
    p = settings["flow"]
    p["min"] = hard.min - 1
    p["max"] = hard.max + 1
    v = validate(settings, cfg)
    assert _codes(v) == [("flow", "min", "outside_hard_bounds"),
                         ("flow", "max", "outside_hard_bounds")]
    assert v[0].params == {"value": p["min"], "hard_min": hard.min, "hard_max": hard.max}


def test_narrower_min_max_within_hard_bounds_accepted(settings, cfg):
    p = settings["ph"]
    p["min"] = p["critical_low"]
    p["max"] = p["critical_high"]
    assert validate(settings, cfg) == []


def test_significant_change_must_be_positive(settings, cfg):
    settings["ph"]["significant_change"] = 0
    assert _codes(validate(settings, cfg)) == [("ph", "significant_change", "not_positive")]
    del settings["ph"]["significant_change"]  # optional
    assert validate(settings, cfg) == []


def test_template_parameters_reported_not_configured(settings):
    template, _ = load_config_file(REPO / "config" / "system.example.yaml")
    v = validate(settings, template)
    assert _codes(v) == [(n, None, "parameter_not_configured") for n in PARAMETERS]
    assert v[0].params == {"missing_fields": ["min", "max"]}


def test_config_without_simulation_parameters(settings, cfg):
    bare = cfg.model_copy(update={"simulation_parameters": None})
    assert _codes(validate(settings, bare)) == [(None, None, "config_not_available")]


def test_invalid_shapes(cfg):
    assert _codes(validate([], cfg)) == [(None, None, "invalid_parameter_settings")]
    s = {n: {} for n in PARAMETERS}
    s["ph"] = 7.4
    v = validate(s, cfg)
    assert ("ph", None, "invalid_parameter_settings") in _codes(v)


def test_violation_serialises_and_codes_are_known(settings, cfg):
    bad = copy.deepcopy(settings)
    for p in bad.values():
        p["target"] = math.nan
    v = validate(bad, cfg)
    assert v and all(isinstance(x, Violation) and x.code in CODES for x in v)
    assert v[0].to_dict() == {"parameter": "ph", "field": "target",
                              "code": "not_finite", "params": {"value": "nan"}}
