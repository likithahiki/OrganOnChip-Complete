"""Stable model interface.

Any model (baseline or trained) accepts a timestamped feature window and returns a
prediction with quality information, model version and explanation metadata.
Untrained or unvalidated models are never allowed to drive actuators.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Protocol

import numpy as np


@dataclass
class FeatureWindow:
    measurement_key: str
    unit: str
    t: np.ndarray            # epoch seconds, ascending
    v: np.ndarray            # values (valid readings only)
    completeness: float
    window_s: float
    now: float


@dataclass
class PredictionResult:
    model_id: str
    model_version: str
    output_key: str
    value: float | None
    horizon_s: float
    quality: float
    explanation: str
    trained: bool
    validated: bool
    inputs: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


class PredictionModel(Protocol):
    model_id: str
    model_version: str
    trained: bool
    validated: bool

    def predict(self, window: FeatureWindow, horizon_s: float) -> PredictionResult: ...
