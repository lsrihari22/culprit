"""Loads RCAEval failure cases and prepares the same data window the benchmark gives to every method."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
WINDOW_S = 600  # RCAEval gives methods 10 minutes on each side of the fault


@dataclass(frozen=True)
class Case:
    """One recorded failure. `service` and `fault` are the answer and must never reach a ranking method."""

    id: str
    dataset: str
    service: str
    fault: str
    inject_time: int
    has_logs: bool
    has_traces: bool

    @property
    def path(self) -> Path:
        return DATA / self.id

    @cached_property
    def metrics(self) -> pd.DataFrame:
        return load_metrics(self.path, self.dataset, self.inject_time)


def load_metrics(path: Path, dataset: str, start: int) -> pd.DataFrame:
    """Metric table prepared as in RCAEval's main.py, so scores are comparable with published ones."""
    df = pd.read_parquet(path / "metrics.parquet")
    df = df.drop(columns=[c for c in df.columns if c == "time.1" or c.endswith("_latency-50")])
    if dataset == "RE2-TT":
        df = df[["time", *[c for c in df.columns if c.startswith("ts-")]]]
    df = df.replace([np.inf, -np.inf], np.nan).ffill().fillna(0)
    before = df[df["time"] < start].tail(WINDOW_S)
    after = df[df["time"] >= start].head(WINDOW_S)
    df = pd.concat([before, after], ignore_index=True)
    return df.rename(columns=lambda c: c.replace("_latency-90", "_latency"))


def load_cases(*datasets: str) -> list[Case]:
    index = pd.read_parquet(DATA / "cases.parquet")
    if datasets:
        index = index[index["dataset"].isin(datasets)]
    return [
        Case(r.case, r.dataset, r.root_cause_service, r.fault, int(r.inject_time), bool(r.has_logs), bool(r.has_traces))
        for r in index.itertuples()
    ]
