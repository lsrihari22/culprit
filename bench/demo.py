"""Writes the recorded outages for the demo page: python -m bench.demo

Each recording has the report as it looked 30 seconds, 1, 2, 5 and 10 minutes after the fault. With EXPLAIN set, a
language model also explains the last one.
"""

from __future__ import annotations

import json
from pathlib import Path

from bench.dataset import load_cases
from bench.examples import CASES
from culprit.config import STEP, settings
from culprit.explain import explain
from culprit.replay import load
from culprit.report import build_report

OUT = Path(__file__).resolve().parent.parent / "web" / "public" / "recorded"
AGES = (30, 60, 120, 300, 600)
SYSTEMS = {"OB": "Online Boutique", "SS": "Sock Shop", "TT": "Train Ticket"}
FAULTS = {
    "cpu": "a busy CPU",
    "mem": "a memory leak",
    "delay": "a slow network",
    "loss": "lost network packets",
    "f1": "a bug in the code",
}


def main() -> None:
    cases = {case.id: case for case in load_cases()}
    index = []
    for i, (name, case_id) in enumerate(CASES.items(), 1):
        case = cases[case_id]
        signals = load(name)
        signals.index = signals.index * STEP
        reports = {age: build_report(signals[signals.index < age], 0) for age in AGES}
        entry = {
            "id": i,
            "title": SYSTEMS[case.dataset[-2:]],
            "source": "recording",
            "started_at": 0,
            "detected_at": AGES[0],
            "resolved_at": AGES[-1],
            "suspect": reports[AGES[-1]]["suspects"][0]["service"],
            "confidence": reports[AGES[-1]]["confidence"],
            "answer": {"service": case.service, "fault": FAULTS[case.fault], "case": case.id},
        }
        index.append(entry)
        explanation = explain(reports[AGES[-1]], settings) if settings.explain else None
        recording = {**entry, "alerts": [], "reports": reports, "explanation": explanation}
        path = OUT / f"{i}.json"
        path.write_text(json.dumps(recording, separators=(",", ":")), encoding="utf-8")
        print(f"{name}: {[r['suspects'][0]['service'] for r in reports.values()]}, {path.stat().st_size // 1024} KB")
    (OUT / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    main()
