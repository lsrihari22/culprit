"""How the ranking holds up when it has little data, or a wrong start time, as it would in a live incident.

python -m bench.realism
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from bench.dataset import Case, load_cases
from bench.prepare import BINS, CACHE, STEP
from bench.run import GROUPS, RESULTS
from bench.scoring import position, summarise
from culprit.rank import rank

FAULT = BINS // 2
SECONDS_OF_DATA = (30, 60, 120, 300, 600)
START_ERROR = (-120, -60, -30, 30, 60, 120)  # negative: too early. Always with 5 minutes of data


def evaluate(case: Case) -> list[int | None]:
    signals = pd.read_parquet(CACHE / f"{case.id}.parquet")

    def place(start: int, end: int) -> int | None:
        return position([s.service for s in rank(signals[signals.index < end], start)], case.service)

    return [
        *[place(FAULT, FAULT + s // STEP) for s in SECONDS_OF_DATA],
        *[place(FAULT + s // STEP, FAULT + 300 // STEP) for s in START_ERROR],
    ]


def main(group: str) -> None:
    with ProcessPoolExecutor(5) as pool:
        rows = list(pool.map(evaluate, load_cases(*GROUPS[group]), chunksize=8))
    labels = [f"{s} s of data" for s in SECONDS_OF_DATA] + [f"start {s:+d} s" for s in START_ERROR]
    out = {label: summarise(list(column)) for label, column in zip(labels, zip(*rows, strict=True), strict=True)}
    (RESULTS / f"realism-{group}.json").write_text(json.dumps(out, indent=2) + "\n")
    for label, s in out.items():
        print(f"{label:16} AC@1 {s['ac1']:.3f}   AC@3 {s['ac3']:.3f}   Avg@5 {s['avg5']:.3f}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "held-out")
