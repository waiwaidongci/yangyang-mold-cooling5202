"""Predict the time required for a molded part to release cleanly."""
import numpy as np
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.metrics import mean_absolute_error
from sklearn.model_selection import train_test_split

from src.domain.numeric import matrix, number


FIELDS = ("wall_mm", "mold_temp_c", "coolant_lpm", "hold_bar")
THICK_WALL_MM = 6
BOOKING_MARGIN_SECONDS = 4
SLOW_TOOL_BOUNDARY_SECONDS = 86


def evaluate(rows, params):
    probes = matrix(rows, FIELDS)
    measured = matrix(rows, ["demold_seconds"]).ravel()
    if np.ptp(measured) < 1 or np.ptp(probes[:, 0]) < 0.1:
        raise ValueError("Examples must cover varying thickness and observed demold times.")
    train, test = train_test_split(np.arange(len(rows)), test_size=0.27, random_state=71)
    trees = ExtraTreesRegressor(
        n_estimators=params.trees, max_features=1.0, min_samples_leaf=2,
        random_state=51, n_jobs=1,
    )
    trees.fit(probes[train], measured[train])
    votes = np.array([tree.predict(probes[test]) for tree in trees.estimators_])
    prediction = votes.mean(axis=0)
    upper = np.quantile(votes, 0.85, axis=0)
    bookings = np.ceil((upper + BOOKING_MARGIN_SECONDS) / 5) * 5
    late = measured[test] > bookings
    thick = probes[test, 0] >= THICK_WALL_MM
    errors = np.abs(prediction - measured[test])
    slices = {}
    for name, mask in (("standard_wall", ~thick), ("thick_wall", thick)):
        slices[name] = {"parts": int(mask.sum()), "mae_seconds": number(errors[mask].mean()) if mask.any() else None}
    return {
        "metrics": {
            "holdout_mae": number(mean_absolute_error(measured[test], prediction)),
            "booking_coverage": number((~late).mean()),
            "slow_tooling_rows": int(np.count_nonzero(bookings >= SLOW_TOOL_BOUNDARY_SECONDS)),
        },
        "diagnostics": {
            "error_by_thickness": slices,
            "thick_wall_from_mm": THICK_WALL_MM,
            "booking_uses_p85_tree_vote_plus_seconds": BOOKING_MARGIN_SECONDS,
            "importance": dict(zip(FIELDS, map(number, trees.feature_importances_))),
        },
        "records": [
            {
                "id": rows[index]["id"],
                "predicted_demold_seconds": number(seconds),
                "p85_tree_vote_seconds": number(high),
                "scheduled_wait_seconds": int(wait),
                "measured_demold_seconds": number(measured[index]),
                "thick_wall": bool(thick_wall),
                "review": bool(missed or wait >= SLOW_TOOL_BOUNDARY_SECONDS),
            }
            for index, seconds, high, wait, thick_wall, missed in zip(test, prediction, upper, bookings, thick, late)
        ],
    }
