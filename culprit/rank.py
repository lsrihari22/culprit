"""Ranks services by how well each one explains an incident, and keeps the evidence for every suspect.

Input is one table of signals with a row per time step. Column names carry the meaning:

    <service>_<metric>            cpu, mem, diskio, socket, latency, error
    <service>_logerrors           error lines written by the service
    <caller>><callee>_<signal>    calls, client (ms seen by the caller), server (ms spent in the callee), errors

Every signal is optional. With metrics alone the ranking still works, and it gets better with traces and logs.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

RESOURCES = ("cpu", "mem", "diskio", "socket", "latency", "error")

NOISE_FLOOR = 0.05  # a change must stand out against 5% of the normal level, not only against the noise
CERTAIN = 1000.0  # beyond this many times the noise, a larger change says nothing new. Lower values cause ties
GAP_FLOOR_MS = 0.5  # network time between two services that is too small to matter
MIN_ERROR_RATE = 0.02  # rise in failed calls that counts as an error problem
WEIGHTS = {"metric": 1.0, "delay": 2.0, "errors": 2.0, "logs": 1.0}


@dataclass(frozen=True)
class Evidence:
    kind: str  # metric, delay, errors or logs
    signal: str  # the column, or the service for evidence about its connections
    before: float
    after: float
    strength: float  # 0 to 1
    connections: tuple[str, ...] = ()  # affected connections, strongest first
    total_connections: int = 0


@dataclass
class Suspect:
    service: str
    score: float = 0.0
    evidence: list[Evidence] = field(default_factory=list)


@dataclass(frozen=True)
class Connection:
    caller: str
    callee: str
    gap_before: float
    gap_after: float
    delay: float  # 0 or more, how clearly the time between the two services grew
    errors_before: float  # share of calls that failed
    errors_after: float

    @property
    def name(self) -> str:
        return f"{self.caller}>{self.callee}"

    @property
    def new_errors(self) -> float:
        return max(self.errors_after - self.errors_before, 0.0)


def rank(signals: pd.DataFrame, start: float) -> list[Suspect]:
    """Most likely root cause first. `start` is the index value where the incident began."""
    before, after = signals[signals.index < start], signals[signals.index >= start]
    if before.empty or after.empty:
        raise ValueError("Need signals from both before and after the start of the incident")

    connections = compare_connections(before, after)
    inherited = inherited_errors(connections)
    evidence = [
        *metric_evidence(before, after, inherited),
        *connection_evidence("delay", connections, {c: np.log1p(c.delay) for c in connections if c.delay > 0}),
        *connection_evidence("errors", connections, {c: c.new_errors for c in connections if c.new_errors > 0}),
        *log_evidence(before, after, inherited),
    ]

    suspects = {name: Suspect(name) for name in services_of(signals.columns)}
    for service, item in evidence:
        suspects[service].evidence.append(item)
    for suspect in suspects.values():
        suspect.evidence.sort(key=lambda e: -WEIGHTS[e.kind] * e.strength)
        strongest: dict[str, float] = defaultdict(float)
        for item in suspect.evidence:
            strongest[item.kind] = max(strongest[item.kind], item.strength)
        suspect.score = sum(WEIGHTS[kind] * strength for kind, strength in strongest.items())
    return sorted(suspects.values(), key=lambda s: (-s.score, s.service))


def services_of(columns: pd.Index) -> list[str]:
    owners = (column.rsplit("_", 1)[0] for column in columns)
    return sorted({service for owner in owners for service in owner.split(">")})


def quartiles(values: np.ndarray) -> np.ndarray:
    """25th, 50th and 75th percentile of each column, ignoring gaps. Columns without gaps are done in one step."""
    result = np.full((3, values.shape[1]), np.nan)
    gaps = np.isnan(values)
    complete = ~gaps.any(axis=0)
    if complete.any():
        result[:, complete] = np.percentile(values[:, complete], [25, 50, 75], axis=0)
    for i in np.flatnonzero(~complete & ~gaps.all(axis=0)):
        result[:, i] = np.percentile(values[~gaps[:, i], i], [25, 50, 75])
    return result


def change(before: np.ndarray, after: np.ndarray, floor: float = 0.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each column: typical level before and after, and the rise measured in units of normal variation.

    Medians ignore short spikes. The 5% term matters for very steady signals, where any flicker would otherwise look
    enormous: memory that never moves would get the blame for growing by 3%.
    """
    low, usual, high = quartiles(before)
    now = quartiles(after)[1]
    noise = (high - low) + NOISE_FLOOR * np.abs(usual) + floor
    rise = np.maximum(now - usual, 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        size = np.where(rise > 0, np.minimum(rise / noise, CERTAIN), 0.0)
    return usual, now, np.nan_to_num(size)


def metric_evidence(before: pd.DataFrame, after: pd.DataFrame, inherited: dict[str, float]):
    columns = [c for c in before.columns if ">" not in c and c.rsplit("_", 1)[1] in RESOURCES]
    levels = change(before[columns].to_numpy(float), after[columns].to_numpy(float))
    found = []
    for column, usual, now, size in zip(columns, *levels, strict=True):
        service, metric = column.rsplit("_", 1)
        strength = np.log1p(size)
        if metric == "error":
            strength *= 1 - inherited.get(service, 0.0)
        if strength > 0:
            found.append((service, column, float(usual), float(now), strength))
    top = max((item[-1] for item in found), default=1.0)
    return [(s, Evidence("metric", column, usual, now, float(v / top))) for s, column, usual, now, v in found]


def compare_connections(before: pd.DataFrame, after: pd.DataFrame) -> list[Connection]:
    names = sorted({c.rsplit("_", 1)[0] for c in before.columns if ">" in c})
    if not names:
        return []

    def read(part: pd.DataFrame, signal: str) -> np.ndarray:
        return part.reindex(columns=[f"{name}_{signal}" for name in names]).to_numpy(float)

    # Time a call spends outside the callee. For a callee that reports nothing, the whole call.
    silent = np.isnan(read(before, "server")).all(axis=0) & np.isnan(read(after, "server")).all(axis=0)

    def gap(part: pd.DataFrame) -> np.ndarray:
        return read(part, "client") - np.where(silent, 0.0, read(part, "server"))

    def error_rate(part: pd.DataFrame) -> np.ndarray:
        return np.nansum(read(part, "errors"), axis=0) / np.maximum(np.nansum(read(part, "calls"), axis=0), 1.0)

    usual, now, size = change(gap(before), gap(after), GAP_FLOOR_MS)
    columns = (names, usual, now, size, error_rate(before), error_rate(after))
    result = [
        Connection(name.split(">")[0], name.split(">")[1], float(g0), float(g1), float(delay), float(e0), float(e1))
        for name, g0, g1, delay, e0, e1 in zip(*columns, strict=True)
    ]
    slow = max((c.delay for c in result), default=0.0) > 1
    failing = max((c.new_errors for c in result), default=0.0) > MIN_ERROR_RATE
    if slow and failing:
        return result
    return [  # changes this small are noise, so they must not point at anyone
        Connection(
            c.caller,
            c.callee,
            c.gap_before,
            c.gap_after,
            c.delay if slow else 0.0,
            c.errors_before,
            c.errors_after if failing else c.errors_before,
        )
        for c in result
    ]


def inherited_errors(connections: list[Connection]) -> dict[str, float]:
    """How much of a service's own errors come from services it calls, from 0 to 1."""
    worst = max((c.new_errors for c in connections), default=0.0)
    result: dict[str, float] = defaultdict(float)
    if worst > 0:
        for c in connections:
            result[c.caller] = max(result[c.caller], c.new_errors / worst)
    return result


def connection_evidence(kind: str, connections: list[Connection], sizes: dict[Connection, float]):
    """Score each service on two questions, and combine the answers with a harmonic mean (F1).

    Are all of its connections affected? And are all affected connections its own? Only the service at the centre of
    the trouble does well on both: its neighbours share just one bad connection with it.
    """
    if not sizes:
        return []
    largest = max(sizes.values())
    weight = {c: sizes.get(c, 0.0) / largest for c in connections}
    total = sum(weight.values())
    touching = defaultdict(list)
    for c in connections:
        touching[c.caller].append(c)
        touching[c.callee].append(c)

    found = []
    for service, own in touching.items():
        affected = sum(weight[c] for c in own)
        if affected == 0:
            continue
        share_of_own, share_of_all = affected / len(own), affected / total
        strength = 2 * share_of_own * share_of_all / (share_of_own + share_of_all)
        worst = sorted((c for c in own if weight[c] > 0.1), key=lambda c: -weight[c])
        levels = [(c.gap_before, c.gap_after) if kind == "delay" else (c.errors_before, c.errors_after) for c in worst]
        usual, now = np.mean(levels, axis=0) if levels else (0.0, 0.0)
        names = tuple(c.name for c in worst)
        found.append((service, Evidence(kind, service, float(usual), float(now), float(strength), names, len(own))))
    return found


def log_evidence(before: pd.DataFrame, after: pd.DataFrame, inherited: dict[str, float]):
    found = []
    for column in before.columns:
        service, metric = column.rsplit("_", 1)
        if metric != "logerrors":
            continue
        usual, now = float(before[column].mean()), float(after[column].mean())
        extra = now - usual
        if extra > max(usual, 0.1):  # the error rate at least doubled, and it is more than a stray line
            strength = np.log1p(extra) * (1 - inherited.get(service, 0.0))
            if strength > 0:
                found.append((service, column, usual, now, strength))
    top = max((item[-1] for item in found), default=1.0)
    return [(s, Evidence("logs", column, usual, now, float(v / top))) for s, column, usual, now, v in found]
