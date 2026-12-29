"""How fast telemetry gets from Kafka into PostgreSQL: python -m bench.load [consumers]

Replays the 68 services of the Train Ticket example over and over. Reading starts when everything is already in Kafka,
so this measures the consumers and the database, not the producer.
"""

from __future__ import annotations

import json
import sys
import time

import psycopg

from bench.sandbox import sandbox, start
from culprit.config import STEP
from culprit.replay import load
from culprit.send import encode, producer

ROUNDS = 15


def main(consumers: int) -> None:
    signals = load("train-ticket-order-delay")
    rows = [row.dropna().to_dict() for _, row in signals.iterrows()]
    points = sum(sum(1 for c, v in row.items() if v != 0 or c.endswith("_cpu")) for row in rows)
    with sandbox(partitions=4) as box:
        out = producer(box)
        messages = 0
        for i in range(ROUNDS * len(rows)):
            for service, message in encode(rows[i % len(rows)], 1_700_000_000 + i * STEP).items():
                out.produce(box.metrics_topic, message, key=service)
                messages += 1
            out.poll(0)
        out.flush(60)
        workers = [start(box, "culprit.cli", "ingest") for _ in range(consumers)]
        try:
            with psycopg.connect(box.database_url, autocommit=True) as conn:
                began, first, done = 0.0, 0, 0
                while done < messages:
                    time.sleep(0.02)
                    row = conn.execute("SELECT coalesce(sum(next_offset), 0)::bigint FROM progress").fetchone()
                    done = row[0] if row else 0
                    if done and not began:
                        began, first = time.monotonic(), done
                seconds = time.monotonic() - began
        finally:
            for worker in workers:
                worker.kill()
                worker.wait()
    speed = (messages - first) / seconds
    result = {
        "consumers": consumers,
        "messages": messages,
        "messages_per_second": round(speed),
        "points_per_second": round(speed * points * ROUNDS / messages),
    }
    print(json.dumps(result))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
