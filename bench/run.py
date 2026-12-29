"""Scores root-cause ranking on RCAEval.

python -m bench.run dev            Online Boutique, the only system used while designing the ranking
python -m bench.run held-out       Sock Shop and Train Ticket
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from bench.baselines import baro
from bench.dataset import Case, load_cases
from bench.prepare import BINS, CACHE
from bench.scoring import position, summarise
from culprit.rank import rank

GROUPS = {
    "dev": ("RE1-OB", "RE2-OB", "RE3-OB"),
    "held-out": ("RE1-SS", "RE2-SS", "RE3-SS", "RE1-TT", "RE2-TT", "RE3-TT"),
}
RESULTS = Path(__file__).resolve().parent / "results"


def engine_hash() -> str:
    """Identifies the version of the ranking. Stored with the results, so that they cannot be taken for another one."""
    source = Path(__file__).resolve().parent.parent / "culprit" / "rank.py"
    return hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def evaluate(case: Case) -> dict:
    signals = pd.read_parquet(CACHE / f"{case.id}.parquet")
    started = time.perf_counter()
    ours = [s.service for s in rank(signals, BINS // 2)]
    seconds = time.perf_counter() - started
    return {
        "case": case.id,
        "dataset": case.dataset,
        "fault": case.fault,
        "answer": case.service,
        "culprit": position(ours, case.service),
        "baro": position(baro(case.metrics, case.inject_time), case.service),
        "top": ours[:5],
        "ms": round(seconds * 1000, 1),
    }


def report(rows: list[dict]) -> None:
    groups = defaultdict(list)
    for row in rows:
        groups[row["dataset"]].append(row)
    groups["ALL"] = rows
    print(f"{'':10}{'cases':>6}   {'Culprit':^22}   {'BARO':^22}")
    print(f"{'':16}   {'AC@1':>6}{'AC@3':>8}{'Avg@5':>8}   {'AC@1':>6}{'AC@3':>8}{'Avg@5':>8}")
    for name, group in groups.items():
        line = f"{name:10}{len(group):>6}"
        for method in ("culprit", "baro"):
            s = summarise([row[method] for row in group])
            line += f"   {s['ac1']:>6.3f}{s['ac3']:>8.3f}{s['avg5']:>8.3f}"
        print(line)
    times = sorted(row["ms"] for row in rows)
    print(f"\nRanking time per incident: median {times[len(times) // 2]:.0f} ms, slowest {times[-1]:.0f} ms")


def main(group: str) -> None:
    cases = load_cases(*GROUPS[group])
    with ProcessPoolExecutor(5) as pool:
        rows = list(pool.map(evaluate, cases, chunksize=8))
    RESULTS.mkdir(exist_ok=True)
    lines = ",\n".join(json.dumps(r) for r in rows)
    (RESULTS / f"{group}.json").write_text(f'{{"engine": "{engine_hash()}", "cases": [\n{lines}\n]}}\n')
    report(rows)
    write_summary(group, rows)
    print("Ranking engine:", engine_hash())


def write_summary(group: str, rows: list[dict]) -> None:
    """The numbers that the web page shows."""

    def scores(part: list[dict]) -> dict:
        return {"cases": len(part), **{m: summarise([row[m] for row in part]) for m in ("culprit", "baro")}}

    datasets = {name: scores([row for row in rows if row["dataset"] == name]) for name in GROUPS[group]}
    out = {"all": scores(rows), "datasets": datasets}
    (RESULTS / f"{group}-summary.json").write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dev")
