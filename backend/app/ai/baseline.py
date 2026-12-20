"""Baseline statistical forecaster (no machine learning, no training data).

Fits a least-squares line to the recent window and extrapolates to the horizon.
The reported `quality` is a data-quality score (completeness and sample count),
not a claim about predictive accuracy.
"""

from __future__ import annotations

import numpy as np

from app.ai.interface import FeatureWindow, PredictionResult


class BaselineTrendModel:
    model_id = "baseline-linear-trend"
    model_version = "1.0"
    trained = False
    validated = False

    def __init__(self, min_points: int = 5):
        self.min_points = min_points

    def predict(self, window: FeatureWindow, horizon_s: float) -> PredictionResult:
        n = len(window.v)
        base = dict(model_id=self.model_id, model_version=self.model_version,
                    output_key=window.measurement_key, horizon_s=horizon_s,
                    trained=False, validated=False)
        inputs = {"points": n, "window_s": window.window_s, "completeness": round(window.completeness, 3)}
        if n < self.min_points or float(np.ptp(window.t)) <= 0:
            return PredictionResult(value=None, quality=0.0, inputs=inputs,
                                    explanation=f"Not enough data for a forecast ({n} of {self.min_points} points).",
                                    **base)
        t0 = window.t[0]
        slope, intercept = np.polyfit(window.t - t0, window.v, 1)
        target_t = window.now + horizon_s - t0
        forecast = float(intercept + slope * target_t)
        sample_factor = min(1.0, n / (self.min_points * 4))
        quality = float(max(0.0, min(1.0, window.completeness)) * sample_factor)
        explanation = (
            f"Linear trend over the last {window.window_s:.0f}s ({n} readings): "
            f"{slope * 60:+.3f} {window.unit}/min. Extrapolated value in {horizon_s:.0f}s: "
            f"{forecast:.3f} {window.unit}. Baseline statistical model - no training data, not validated."
        )
        inputs.update({"slope_per_min": float(slope * 60), "latest": float(window.v[-1])})
        return PredictionResult(value=forecast, quality=quality, explanation=explanation, inputs=inputs, **base)
