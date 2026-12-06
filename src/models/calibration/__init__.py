"""
src/models/calibration/__init__.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Prediction interval calibration package (`0.6.6`).
"""

from models.calibration.conformal import (
    ConformalIntervalCalibrator,
    compute_winkler_interval_score,
)

__all__ = [
    "ConformalIntervalCalibrator",
    "compute_winkler_interval_score",
]
