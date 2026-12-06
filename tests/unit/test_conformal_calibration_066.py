"""
tests/unit/test_conformal_calibration_066.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic verification for volatility-normalized conformal interval calibration (`0.6.6`):
- Monotonic quantile non-crossing (`lo_95 <= lo_80 <= point <= up_80 <= up_95`)
- Adaptive regime expansion under high volatility vs contraction under low volatility
- Finite-sample empirical PICP convergence toward nominal 80% / 95% and Winkler Interval Score.
"""

from __future__ import annotations

import numpy as np

from models.calibration.conformal import ConformalIntervalCalibrator, compute_winkler_interval_score
from models.predictors.base import build_horizon_band_curves


def test_conformal_monotonic_non_crossing_and_vol_adaptation() -> None:
    rng = np.random.default_rng(2026066)
    n_cal = 200
    vols = rng.uniform(0.10, 0.45, size=n_cal)
    noise = rng.normal(0.0, 0.02 * (vols / 0.20))
    y_pred = rng.normal(0.005, 0.01, size=n_cal)
    y_true = y_pred + noise

    cal = ConformalIntervalCalibrator().fit(y_true, y_pred, vol_series=vols)
    assert 0 < cal.radius_80 <= cal.radius_95

    test_pred = np.linspace(-0.05, 0.05, 25)
    test_vol = np.linspace(0.08, 0.50, 25)
    lo80, up80, lo95, up95 = cal.predict_bounds(test_pred, vol=test_vol)

    assert np.all(lo95 <= lo80)
    assert np.all(lo80 <= test_pred)
    assert np.all(test_pred <= up80)
    assert np.all(up80 <= up95)
    # High-volatility sample (last) must yield wider 80% interval than low-volatility sample (first)
    assert (up80[-1] - lo80[-1]) > (up80[0] - lo80[0])

    # Multi-step curve monotonicity across horizon steps 1..20
    curves = build_horizon_band_curves(
        point_estimate=float(test_pred[12]),
        lo80=float(lo80[12]),
        up80=float(up80[12]),
        lo95=float(lo95[12]),
        up95=float(up95[12]),
        horizon=20,
    )
    for i in range(20):
        assert curves["band_95_lower"][i] <= curves["band_80_lower"][i]
        assert curves["band_80_lower"][i] <= curves["point_curve"][i]
        assert curves["point_curve"][i] <= curves["band_80_upper"][i]
        assert curves["band_80_upper"][i] <= curves["band_95_upper"][i]


def test_conformal_calibration_converges_picp_and_lowers_interval_score() -> None:
    rng = np.random.default_rng(77)
    # Asymmetric fat-tail residuals where fixed tiny std=0.01 severely undercovers
    vols = rng.uniform(0.15, 0.35, size=360)
    y_pred = np.zeros(360)
    y_true = rng.standard_t(df=4, size=360) * 0.022 * (vols / 0.25)

    cal_tr_y, cal_tr_p, cal_tr_v = y_true[:180], y_pred[:180], vols[:180]
    ev_te_y, ev_te_p, ev_te_v = y_true[180:], y_pred[180:], vols[180:]

    cal = ConformalIntervalCalibrator().fit(cal_tr_y, cal_tr_p, vol_series=cal_tr_v)
    metrics = cal.evaluate_oos(ev_te_y, ev_te_p, vol_series=ev_te_v)

    assert abs(metrics["picp_80"] - 0.80) < 0.10
    assert abs(metrics["picp_95"] - 0.95) < 0.08

    # Naive uncalibrated narrow band `+/- 0.0128` gets heavily penalized by Winkler score
    naive_score = compute_winkler_interval_score(
        ev_te_y, ev_te_p - 0.0128, ev_te_p + 0.0128, alpha=0.20
    )
    assert metrics["interval_score_80"] < naive_score
