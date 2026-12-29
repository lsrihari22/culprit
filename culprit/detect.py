"""Notices that users are affected, and when it started.

This looks at symptoms only: is the service that users talk to slower, or failing more often? A busy CPU somewhere
is not an incident if nobody notices it. Teams that already have alerts can send those instead (see culprit.api).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from culprit.config import STEP
from culprit.rank import change

SYMPTOMS = ("latency", "error")
RECENT = 3  # buckets that count as "now"
BASELINE = 60  # buckets that count as "normal", before now
MIN_BASELINE = 12
THRESHOLD = 8.0  # times normal variation. With the 5% floor in `change`, also at least 40% above normal
MIN_ERRORS = 3.0  # failed requests per bucket, so that a single failure is not an outage


@dataclass(frozen=True)
class Symptom:
    service: str
    signal: str
    before: float
    after: float
    started_at: int

    @property
    def title(self) -> str:
        if self.signal == "error":
            return f"{self.service} is returning errors"
        if self.before > 0:
            return f"{self.service} is {self.after / self.before:.1f}x slower"
        return f"{self.service} is slow"


def entry_services(columns: pd.Index) -> set[str]:
    """Services that call others and are never called: the ones users talk to. Without a call graph, all services."""
    edges = {c.rsplit("_", 1)[0] for c in columns if ">" in c}
    callers = {e.split(">")[0] for e in edges}
    callees = {e.split(">")[1] for e in edges}
    return (callers - callees) or {c.rsplit("_", 1)[0] for c in columns if ">" not in c}


def find_symptom(signals: pd.DataFrame, entries: tuple[str, ...] = ()) -> Symptom | None:
    """The clearest symptom in the newest buckets, or None. Expects one row per bucket, oldest first."""
    if len(signals) < MIN_BASELINE + RECENT:
        return None
    services = set(entries) or entry_services(signals.columns)
    watched = [
        c
        for c in signals.columns
        if ">" not in c and c.rsplit("_", 1)[1] in SYMPTOMS and c.rsplit("_", 1)[0] in services
    ]
    if not watched:
        return None
    table = signals[watched]
    before, now = table.iloc[-(BASELINE + RECENT) : -RECENT], table.iloc[-RECENT:]
    usual, current, size = change(before.to_numpy(float), now.to_numpy(float))
    for i, column in enumerate(watched):
        if column.endswith("_error") and current[i] < MIN_ERRORS:
            size[i] = 0.0
    worst = int(np.argmax(size))
    if size[worst] < THRESHOLD:
        return None
    service, signal = watched[worst].rsplit("_", 1)
    started = onset(table[watched[worst]], float(usual[worst]), float(current[worst]))
    return Symptom(service, signal, float(usual[worst]), float(current[worst]), started)


def onset(values: pd.Series, usual: float, now: float) -> int:
    """First bucket of the unbroken stretch, up to now, that is closer to the current level than to the usual one."""
    halfway = (usual + now) / 2
    normal = np.flatnonzero(values.to_numpy(float) < halfway)
    first = normal[-1] + 1 if len(normal) else 0
    return int(values.index[int(min(first, len(values) - 1))])


def recovered(signals: pd.DataFrame, started_at: int, entries: tuple[str, ...] = (), quiet: int = 6) -> bool:
    """True once every symptom has been back at its level from before the incident for `quiet` buckets."""
    before, now = signals[signals.index < started_at], signals.iloc[-quiet:]
    if len(before) < MIN_BASELINE or signals.index[-1] - started_at < quiet * STEP:
        return False
    services = set(entries) or entry_services(signals.columns)
    watched = [c for c in signals.columns if c.rsplit("_", 1)[1] in SYMPTOMS and c.rsplit("_", 1)[0] in services]
    if not watched:
        return False
    _, _, size = change(before[watched].to_numpy(float), now[watched].to_numpy(float))
    return bool(size.max() < THRESHOLD / 2)
