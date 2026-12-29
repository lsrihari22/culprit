"""Checks that "clear", "likely" and "close" mean something: how often is the first suspect right for each?"""

from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from bench.dataset import Case, load_cases
from bench.prepare import BINS, CACHE
from bench.run import GROUPS, RESULTS
from bench.scoring import position
from culprit.rank import rank
from culprit.report import confidence


def evaluate(case: Case) -> tuple[str, bool]:
    suspects = rank(pd.read_parquet(CACHE / f"{case.id}.parquet"), BINS // 2)
    return confidence(suspects), position([s.service for s in suspects], case.service) == 1


if __name__ == "__main__":
    results = {}
    with ProcessPoolExecutor(5) as pool:
        for group, datasets in GROUPS.items():
            counts: dict[str, list[bool]] = defaultdict(list)
            for label, right in pool.map(evaluate, load_cases(*datasets), chunksize=8):
                counts[label].append(right)
            results[group] = {k: {"cases": len(v), "right": round(sum(v) / len(v), 3)} for k, v in counts.items()}
            print(group, results[group])
    (RESULTS / "confidence.json").write_text(json.dumps(results, indent=2) + "\n")
