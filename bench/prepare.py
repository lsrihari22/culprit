"""Turns each RCAEval case into one compact table of 10-second signals: metrics, log counts and per-connection timings.

Run once after downloading: python -m bench.prepare [dataset ...]
"""

from __future__ import annotations

import re
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from bench.dataset import DATA, WINDOW_S, Case, load_cases
from culprit.errors import ERROR_PATTERN

STEP = 10
BINS = 2 * WINDOW_S // STEP
CACHE = DATA / "signals"
RPC = re.compile(r"(\w+)/\w+$")  # "hipstershop.AdService/GetAds" is a call to adservice
SPAN_COLUMNS = ["spanID", "parentSpanID", "serviceName", "operationName", "startTimeMillis", "duration", "statusCode"]
ALIASES = {"frontendservice": "frontend"}  # RE2 names this service differently in traces and in metrics
COUNTS = ("_loglines", "_logerrors", "_calls", "_errors")


def bin_of(seconds: pd.Series, start: int) -> pd.Series:
    """Bins 0..59 are before the fault, 60..119 after it."""
    return (seconds - (start - WINDOW_S)) // STEP


def metric_signals(case: Case) -> pd.DataFrame:
    df = case.metrics
    bins = bin_of(df["time"], case.inject_time).clip(0, BINS - 1)
    return df.drop(columns="time").groupby(bins.to_numpy()).mean()  # only bins that were recorded, nothing filled in


def log_signals(case: Case) -> pd.DataFrame:
    logs = pq.read_table(case.path / "logs.parquet", columns=["timestamp", "container_name", "message"]).to_pandas()
    logs["bin"] = bin_of(logs["timestamp"], case.inject_time)
    logs = logs[logs["bin"].between(0, BINS - 1)]
    is_error = logs["message"].fillna("").str.contains(ERROR_PATTERN, regex=True)
    lines = logs.groupby(["bin", "container_name"]).size().unstack(fill_value=0)
    errors = logs[is_error].groupby(["bin", "container_name"]).size().unstack(fill_value=0)
    errors = errors.reindex(columns=lines.columns, fill_value=0)
    return pd.concat([lines.add_suffix("_loglines"), errors.add_suffix("_logerrors")], axis=1).astype(float)


def failed(status: pd.Series) -> pd.Series:
    """gRPC codes are 0 for success and up to 16 for errors. HTTP codes are errors from 400."""
    status = status.fillna(0).astype(int)
    return ((status > 0) & (status < 100)) | (status >= 400)


def edge_signals(case: Case) -> pd.DataFrame:
    """One set of columns per connection, named "<caller>><callee>_<signal>".

    Each call has the caller's span and, as its child, the callee's span. These are the same numbers that the
    OpenTelemetry Collector's servicegraph connector produces for a live system.
    """
    table = pq.read_table(case.path / "traces.parquet", columns=SPAN_COLUMNS, read_dictionary=SPAN_COLUMNS[2:4])
    ids, parents = table["spanID"].combine_chunks(), table["parentSpanID"].combine_chunks()
    parent = pc.fill_null(pc.index_in(parents, value_set=ids), -1).to_numpy(zero_copy_only=False)
    has_child = pc.is_in(ids, value_set=parents).to_numpy(zero_copy_only=False)
    spans = table.drop_columns(["spanID", "parentSpanID"]).to_pandas()
    service = spans["serviceName"].astype(str).replace(ALIASES).to_numpy()
    duration = spans["duration"].to_numpy(float) / 1000  # ms
    error = failed(spans["statusCode"]).to_numpy(bool)

    # Calls where both sides reported a span.
    child = np.flatnonzero((parent >= 0) & (service != service[parent]))
    answered = pd.DataFrame(
        {
            "span": child,
            "edge": service[parent[child]] + ">" + service[child],
            "client": duration[parent[child]],
            "server": duration[child],
            "error": error[child] | error[parent[child]],
        }
    )

    # Calls with no span from the other side: it crashed, or it is not instrumented. gRPC names the target.
    known = {c.rsplit("_", 1)[0] for c in case.metrics.columns}
    targets = {}
    for operation in spans["operationName"].cat.categories:
        match = RPC.search(operation)
        if match and match[1].lower() in known:
            targets[operation] = match[1].lower()
    target = spans["operationName"].astype(object).map(targets).fillna("").to_numpy(str)
    leaf = np.flatnonzero(~has_child & (target != "") & (target != service))
    unanswered = pd.DataFrame(
        {
            "span": leaf,
            "edge": service[leaf] + ">" + target[leaf],
            "client": duration[leaf],
            "server": np.nan,
            "error": error[leaf],
        }
    )

    calls = pd.concat([answered, unanswered], ignore_index=True)
    calls["bin"] = bin_of(spans["startTimeMillis"] // 1000, case.inject_time).to_numpy()[calls["span"]]
    grouped = calls[calls["bin"].between(0, BINS - 1)].groupby(["bin", "edge"])
    out = grouped.agg(
        calls=("span", "size"), client=("client", "mean"), server=("server", "mean"), errors=("error", "sum")
    ).unstack()
    out.columns = [f"{edge}_{signal}" for signal, edge in out.columns]
    return out.astype(float)


def prepare(case: Case) -> str:
    target = CACHE / f"{case.id}.parquet"
    if target.exists():
        return "cached"
    parts = [metric_signals(case)]
    if case.has_logs:
        parts.append(log_signals(case))
    if case.has_traces:
        parts.append(edge_signals(case))
    table = pd.concat(parts, axis=1).loc[parts[0].index].astype(np.float32)
    counts = [c for c in table.columns if c.endswith(COUNTS)]
    table[counts] = table[counts].fillna(0)  # no lines or calls in a recorded bin means zero
    CACHE.mkdir(exist_ok=True)
    temporary = target.with_suffix(".tmp")
    table.to_parquet(temporary)
    temporary.replace(target)
    return "done"


def ready(case: Case) -> bool:
    needed = ["metrics"] + ["logs"] * case.has_logs + ["traces"] * case.has_traces
    return all((case.path / f"{n}.parquet").exists() for n in needed) and (case.path / "inject_time.txt").exists()


def main(datasets: list[str], workers: int = 3) -> None:
    cases = load_cases(*datasets)
    usable = [c for c in cases if ready(c)]
    with ProcessPoolExecutor(workers) as pool:
        results = list(pool.map(prepare, usable, chunksize=2))
    print(f"{len(results)} of {len(cases)} cases ready ({results.count('done')} new)")


if __name__ == "__main__":
    main(sys.argv[1:])
