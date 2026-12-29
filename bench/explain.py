"""How often a language model writes something the evidence does not support, and how often the checker notices.

python -m bench.explain [cases]     needs EXPLAIN, like Culprit itself. Uses development cases only

1. The model explains real incidents. Counts the statements that pass and fail the check.
2. Every statement that passed is damaged in three ways, and the checker has to notice each time.
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd

from bench.dataset import load_cases
from bench.prepare import BINS, CACHE, STEP
from bench.run import GROUPS, RESULTS
from culprit.config import settings
from culprit.explain import ExplainError, Report, Statement, explain, find_problem
from culprit.report import build_report

DETAILS = Path(__file__).resolve().parent.parent / "data" / "explanations.jsonl"


def damage(statement: Statement, report: Report, rng: random.Random) -> dict[str, Statement]:
    """The same statement with a wrong number, a wrong service, or a citation of evidence for another suspect."""
    text, evidence = statement.text, statement.evidence
    result = {}
    number = re.search(r"(?<![\w.,-])\d[\d,]*(\.\d+)?", text)
    if number:
        wrong = f"{float(number[0].replace(',', '')) * rng.choice([0.5, 1.3, 2, 10]) + 1:g}"
        result["wrong number"] = Statement(
            text=text[: number.start()] + wrong + text[number.end() :], evidence=evidence
        )
    named = [s for s in report["services"] if re.search(rf"(?<![\w-]){re.escape(s)}(?![\w-])", text)]
    others = [s for s in report["services"] if s not in named]
    if named and others:
        swapped = re.sub(rf"(?<![\w-]){re.escape(named[0])}(?![\w-])", rng.choice(others), text)
        result["wrong service"] = Statement(text=swapped, evidence=evidence)
    foreign = [
        e["id"]
        for s in report["suspects"]
        for e in s["evidence"]
        if not any(i.startswith(s["service"] + "/") for i in evidence)
    ]
    if foreign and (named or number):
        result["wrong evidence"] = Statement(text=text, evidence=[rng.choice(foreign)])
    return result


def main(count: int) -> None:
    rng = random.Random(1)
    cases = rng.sample(load_cases(*GROUPS["dev"]), count)
    reasons: Counter[str] = Counter()
    noticed: Counter[str] = Counter()
    tried: Counter[str] = Counter()
    kept = failed = 0
    seconds = []
    model = ""
    with DETAILS.open("w", encoding="utf-8") as details:
        for case in cases:
            signals = pd.read_parquet(CACHE / f"{case.id}.parquet")
            signals.index = signals.index * STEP
            report = build_report(signals, BINS // 2 * STEP)
            began = time.monotonic()
            try:
                result = explain(report, settings)
            except ExplainError as error:
                failed += 1
                print(f"{case.id}: {error}")
                continue
            seconds.append(time.monotonic() - began)
            model = result["model"]
            details.write(json.dumps({"case": case.id, "texts": evidence_texts(report), **result}) + "\n")
            reasons.update(re.sub(r"(names|says|exist).*", r"\1", d["reason"]) for d in result["dropped"])
            kept += len(result["statements"])
            for item in result["statements"]:
                for kind, damaged in damage(Statement(**item), report, rng).items():
                    tried[kind] += 1
                    noticed[kind] += find_problem(damaged, report) is not None
    out = {
        "model": model,
        "incidents": count,
        "no_answer": failed,
        "seconds_median": round(sorted(seconds)[len(seconds) // 2], 1) if seconds else None,
        "statements": kept + reasons.total(),
        "kept": kept,
        "dropped": dict(reasons),
        "damaged": {k: {"tried": tried[k], "noticed": noticed[k]} for k in sorted(tried)},
    }
    (RESULTS / "explain.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


def evidence_texts(report: dict[str, Any]) -> dict[str, str]:
    return {e["id"]: e["text"] for s in report["suspects"][:3] for e in s["evidence"]}


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 40)
