"""Kills consumers at random while they store telemetry, then checks every single message.

python -m bench.crash              Culprit's consumer
python -m bench.crash --control    the same consumer with Kafka's default way of remembering its position

Every message carries one data point with the value 1 for a bucket of its own. So a bucket that is missing was lost,
and one with a total above 1 was counted twice.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd
import psycopg
from confluent_kafka import Consumer, TopicPartition

from bench.sandbox import sandbox, start
from culprit.config import STEP, Settings, settings
from culprit.ingest import Ingester, Record, decode, merge
from culprit.otlp import Totals
from culprit.send import encode, producer
from culprit.store import add_samples

RESULTS = Path(__file__).resolve().parent / "results"
LOGS = Path(__file__).resolve().parent.parent / "data" / "crash-logs"
SERIES = 100
WORKERS = 3
QUIET = 45  # seconds without a change after which the run is over, whatever is missing
LONG_OUTAGE = 12  # seconds, longer than the session timeout, so that Kafka gives the partitions to someone else


class Defaults(Ingester):
    """The control. Same code, but Kafka's own offsets decide where to continue, committed every 5 seconds."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, **{"enable.auto.commit": True})

    def on_assign(self, consumer: Consumer, partitions: list[TopicPartition]) -> None:
        pass  # keep the offsets that Kafka has committed

    def store(self, records: list[Record]) -> None:
        totals: dict[tuple[str, int], Totals] = {}
        for record in records:
            decode(record, totals.setdefault(record.source, Totals()))
        merged = merge(totals.values())
        self.ids.resolve(self.conn, {(owner, name) for owner, name, _ in merged})
        with self.conn.transaction():
            add_samples(self.conn, self.ids, merged)


def message(i: int) -> tuple[str, bytes]:
    service = f"service-{i % SERIES}"
    row = {f"{service}>target_calls": 1.0}
    return service, encode(row, 1_700_000_000 + i // SERIES * STEP)[service]


def run(messages: int, control: bool, seed: int) -> dict[str, int | float | str]:
    rng = random.Random(seed)
    command = ("bench.crash", "--worker") if control else ("culprit.cli", "ingest")
    with sandbox(partitions=6) as box, psycopg.connect(box.database_url, autocommit=True) as conn:
        logs = LOGS / box.group
        logs.mkdir(parents=True)
        out = producer(box)
        for i in range(messages):  # all of them first, so that every kill hits a consumer at work
            key, value = message(i)
            out.produce(box.metrics_topic, value, key=key)
            if i % 1000 == 0:
                out.poll(0)
        out.flush(60)
        began = time.monotonic()
        workers = {f"w{i}": start(box, *command, instance=f"w{i}", log=logs / f"w{i}.log") for i in range(WORKERS)}
        down: dict[str, float] = {}
        kills, next_kill, last_change, before, longest_stall = 0, began + 5, began, -1.0, 0.0
        try:
            while time.monotonic() - last_change < (3 if before >= messages and not control else QUIET):
                time.sleep(0.05)
                now = time.monotonic()
                for name in [n for n, until in down.items() if now >= until]:
                    workers[name] = start(box, *command, instance=name, log=logs / f"{name}.log")
                    del down[name]
                stored, _, total = count(conn)
                if total != before:
                    longest_stall = max(longest_stall, now - last_change)
                    before, last_change = total, now
                if stored < messages * 0.98 and now >= next_kill and len(down) < WORKERS:
                    victim = rng.choice([w for w in workers if w not in down])
                    workers[victim].kill()
                    workers[victim].wait()
                    kills += 1
                    print(f"{now - began:5.0f} s: killed {victim}, {stored:,} of {messages:,} stored", file=sys.stderr)
                    down[victim] = now + (LONG_OUTAGE if kills % 5 == 0 else 0)
                    next_kill = now + rng.uniform(2, 4)
        finally:
            for worker in workers.values():
                worker.kill()
                worker.wait()
        stored, twice, total = count(conn)
        print(f"Logs: {logs}", file=sys.stderr)
    return {
        "consumer": "kafka defaults" if control else "culprit",
        "messages": messages,
        "kills": kills,
        "lost": messages - stored,
        "counted_twice": twice,
        "extra_counts": round(total - stored),
        "seconds": round(last_change - began),
        "longest_stall": round(longest_stall, 1),
    }


def combine(runs: list[dict[str, int | float | str]]) -> dict[str, Any]:
    table = pd.DataFrame(runs)
    sums = table[["messages", "kills", "lost", "counted_twice", "extra_counts", "seconds"]].sum().to_dict()
    return {"consumer": runs[0]["consumer"], "runs": len(runs), **sums, "longest_stall": table["longest_stall"].max()}


def count(conn: psycopg.Connection) -> tuple[int, int, float]:
    """Messages that were stored, messages that were counted more than once, and the sum of all counts."""
    row = conn.execute("SELECT count(*), count(*) FILTER (WHERE total > 1), coalesce(sum(total), 0) FROM samples")
    stored, twice, total = row.fetchone() or (0, 0, 0)
    return stored, twice, total


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--messages", type=int, default=200_000)
    parser.add_argument("--seeds", type=int, nargs="+", default=[1], help="one run for each")
    parser.add_argument("--control", action="store_true")
    parser.add_argument("--worker", action="store_true", help="internal: run one control consumer")
    args = parser.parse_args()
    if args.worker:
        Defaults(settings).run()
    else:
        runs = [run(args.messages, args.control, seed) for seed in args.seeds]
        result = combine(runs)
        print(json.dumps(result))
        name = "crash-control" if args.control else "crash"
        (RESULTS / f"{name}.json").write_text(json.dumps(result, indent=1) + "\n")
        if not args.control and (result["lost"] or result["counted_twice"]):
            sys.exit("Messages were lost or counted twice")
