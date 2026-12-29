"""BARO (Pham et al., FSE 2024), the reference method, written after reading its paper and published code (MIT).

It reads only metrics. See docs/DESIGN.md for what that means for the comparison.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def baro(metrics: pd.DataFrame, start: int) -> list[str]:
    """Rank metrics by their largest robust z-score after the fault, against the 10 minutes before it."""
    before = metrics[metrics["time"] < start].drop(columns="time")
    after = metrics[metrics["time"] >= start].drop(columns="time")
    varies = (before != before.iloc[0]).any() & (after != after.iloc[0]).any()
    before, after = before.loc[:, varies], after.loc[:, varies]
    q1, median, q3 = np.percentile(before.to_numpy(), [25, 50, 75], axis=0)
    # BARO converts memory to MB and, like scikit-learn's RobustScaler, treats a zero spread as 1 unit.
    unit = np.where(before.columns.str.endswith("_mem"), 1e6, 1.0)
    spread = np.where((q3 - q1) / unit < 10 * np.finfo(float).eps, unit, q3 - q1)
    score = ((after.to_numpy() - median) / spread).max(axis=0)
    order = np.argsort(-score, kind="stable")
    return [before.columns[i] for i in order]
