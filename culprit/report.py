"""Builds the incident report: ranked suspects, their evidence in plain words, and the numbers behind each statement."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from culprit.rank import WEIGHTS, Connection, Evidence, Suspect, compare_connections, rank

SUSPECTS = 5
EVIDENCE = 4
NAMES = {
    "cpu": "CPU use",
    "mem": "Memory",
    "diskio": "Disk traffic",
    "socket": "Socket count",
    "latency": "Response time",
}
MIN_STRENGTH = 0.15  # weaker evidence is noise to a reader
MIN_RISE = 0.1  # so is a metric that rose by less than 10%, even if nothing else in the system moved


def build_report(signals: pd.DataFrame, started_at: int) -> dict[str, Any]:
    suspects = rank(signals, started_at)
    before, after = signals[signals.index < started_at], signals[signals.index >= started_at]
    compared = compare_connections(before, after)
    scored = [s for s in suspects if s.score > 0]
    top = [s for i, s in enumerate(scored) if i == 0 or worth_showing(s)][:SUSPECTS]
    return {
        "started_at": started_at,
        "seconds_of_data": int(signals.index[-1] - started_at),
        "suspects": [describe(s, signals, compared) for s in top],
        "confidence": confidence(scored),
        "services": sorted(s.service for s in suspects),
        "connections": [connection_row(c) for c in compared],
    }


def confidence(top: list[Suspect]) -> str:
    """How far the first suspect is ahead of the second. A close race should look like one."""
    if not top:
        return "none"
    if len(top) == 1:
        return "clear"
    lead = 1 - top[1].score / top[0].score
    return "clear" if lead > 0.35 else "likely" if lead > 0.12 else "close"


def worth_showing(suspect: Suspect) -> list[Evidence]:
    return [
        e
        for e in suspect.evidence
        if e.strength >= MIN_STRENGTH and (e.kind != "metric" or e.after >= e.before * (1 + MIN_RISE))
    ]


def describe(suspect: Suspect, signals: pd.DataFrame, compared: list[Connection]) -> dict[str, Any]:
    shown = worth_showing(suspect)[:EVIDENCE] or suspect.evidence[:1]
    return {
        "service": suspect.service,
        "score": round(suspect.score, 3),
        "evidence": [
            {
                "id": f"{suspect.service}/{i + 1}",
                "kind": e.kind,
                "signal": e.signal,
                "text": sentence(e),
                "before": plain(e.before),
                "after": plain(e.after),
                "weight": round(WEIGHTS[e.kind] * e.strength, 3),
                "connections": list(e.connections),
                "points": chart_points(e, signals, compared),
            }
            for i, e in enumerate(shown)
        ],
    }


def sentence(e: Evidence) -> str:
    if e.kind == "delay":
        return f"{connections(e)} got slower, by {milliseconds(e.after - e.before)} on average"
    if e.kind == "errors":
        return f"{connections(e)} had failing calls: {percent(e.after)}, up from {percent(e.before)}"
    if e.kind == "logs":
        return f"Error lines in its log went from {rate(e.before)} to {rate(e.after)} per minute"
    metric = e.signal.rsplit("_", 1)[1]
    if metric == "error":
        return f"It returned {rate(e.after)} errors per minute, {rate(e.before)} before"
    if e.before > 0 and e.after / e.before >= 2:
        return f"{NAMES[metric]} is {e.after / e.before:.{0 if e.after / e.before >= 10 else 1}f}x its normal level"
    if e.before > 0:
        return f"{NAMES[metric]} rose by {e.after / e.before - 1:.0%}"
    return f"{NAMES[metric]} went up from zero"


def connections(e: Evidence) -> str:
    if e.total_connections == 1:
        return "Its only connection"
    if len(e.connections) == e.total_connections:
        return (
            "Both of its connections" if e.total_connections == 2 else f"All {e.total_connections} of its connections"
        )
    return f"{len(e.connections)} of its {e.total_connections} connections"


def percent(share: float) -> str:
    return f"{share:.0%}" if share >= 0.1 or share == 0 else f"{share:.1%}"


def milliseconds(value: float) -> str:
    return f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.0f} ms" if value >= 10 else f"{value:.1f} ms"


def rate(per_bucket: float) -> str:
    value = per_bucket * 6
    return f"{value:,.0f}" if value >= 10 or value == 0 else f"{value:.1f}"


def plain(value: float) -> float:
    return float(f"{value:.6g}")


def chart_points(e: Evidence, signals: pd.DataFrame, compared: list[Connection]) -> list[list[float | None]]:
    """What a reader needs to see for this evidence. For connections: the average over the affected ones."""
    if e.kind == "delay":
        # Some connections are always slower than others and not all are used all the time, so averaging their times
        # would jump up and down. The extra time per call, compared with what is normal for each, does not.
        normal = {c.name: c.gap_before for c in compared}
        client = signals.reindex(columns=[f"{c}_client" for c in e.connections]).to_numpy(float)
        server = signals.reindex(columns=[f"{c}_server" for c in e.connections]).to_numpy(float)
        silent = np.isnan(server).all(axis=0)
        values = nanmean(client - np.where(silent, 0.0, server) - [normal[c] for c in e.connections])
    elif e.kind == "errors":
        failed = signals.reindex(columns=[f"{c}_errors" for c in e.connections]).sum(axis=1).to_numpy(float)
        calls = signals.reindex(columns=[f"{c}_calls" for c in e.connections]).sum(axis=1).to_numpy(float)
        values = np.divide(failed, calls, out=np.full(len(calls), np.nan), where=calls > 0)
    else:
        values = signals[e.signal].to_numpy(float)
    return [[int(t), None if np.isnan(v) else plain(v)] for t, v in zip(signals.index, values, strict=True)]


def nanmean(values: np.ndarray) -> np.ndarray:
    counts = (~np.isnan(values)).sum(axis=1)
    return np.divide(np.nansum(values, axis=1), counts, out=np.full(len(values), np.nan), where=counts > 0)


def connection_row(c: Connection) -> dict[str, Any]:
    return {
        "caller": c.caller,
        "callee": c.callee,
        "gap_before": None if np.isnan(c.gap_before) else plain(c.gap_before),
        "gap_after": None if np.isnan(c.gap_after) else plain(c.gap_after),
        "slower": c.delay > 1,
        "errors_before": plain(c.errors_before),
        "errors_after": plain(c.errors_after),
        "failing": c.new_errors > 0.02,
    }
