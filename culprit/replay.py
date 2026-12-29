"""Plays a recorded outage through Kafka as if it were happening now, faster than real time."""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import psycopg

from culprit.config import STEP, Settings
from culprit.send import encode, producer

log = logging.getLogger("culprit.replay")

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
QUIET = 900  # seconds between two recordings, so that one is never part of the other's "before"
RECOVERY = 12  # buckets from the healthy start that are played again at the end, so that the outage ends


def load(name: str) -> pd.DataFrame:
    """A recording: one row per 10 seconds, counted from the start of the fault, so the rows before it are negative."""
    path = Path(name) if name.endswith(".csv.gz") else EXAMPLES / f"{name}.csv.gz"
    if not path.is_file():
        known = ", ".join(sorted(p.name.removesuffix(".csv.gz") for p in EXAMPLES.glob("*.csv.gz")))
        raise SystemExit(f"No recording named {name}. There are: {known}")
    return pd.read_csv(path, index_col=0)


def replay(name: str, settings: Settings, speed: float, alert_url: str = "") -> int:
    """Returns the time at which the fault starts, in the replayed timeline."""
    signals = load(name)
    steps = list(range(int(signals.index[0]), int(signals.index[-1]) + 1))
    start = first_free_time(settings, len(steps) + RECOVERY)
    fault = start - steps[0] * STEP
    out = producer(settings)
    log.info("%s: %d s of telemetry at %gx speed. The fault starts at %s", name, len(steps) * STEP, speed, clock(fault))
    began = time.monotonic()
    for i, (at, row) in enumerate(timeline(signals, steps, start)):
        time.sleep(max(began + i * STEP / speed - time.monotonic(), 0))
        for service, message in encode(row, at).items():
            out.produce(settings.metrics_topic, message, key=service)
        out.poll(0)
        if alert_url and at == fault + 60:  # as a real alert would, a minute late
            send_alert(alert_url, settings.alert_token, name, fault, None)
    out.flush(30)
    if alert_url:
        send_alert(alert_url, settings.alert_token, name, fault, start + len(steps) * STEP)
    return fault


def timeline(signals: pd.DataFrame, steps: list[int], start: int) -> Iterator[tuple[int, pd.Series]]:
    rows = dict(signals.iterrows())
    for i, step in enumerate([*steps, *steps[:RECOVERY]]):
        if step in rows:
            yield start + i * STEP, rows[step]


def first_free_time(settings: Settings, buckets: int) -> int:
    """So that the recording ends now, or later if another one was played shortly before.

    Later means that Culprit's idea of "now" moves ahead, and it would ignore live telemetry until the clock catches up.
    """
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        newest = position(conn)[1]
        if receives_live_data(conn):
            raise SystemExit("Live telemetry is coming in. Play recordings on a Culprit that has none")
    return max(int(time.time()) // STEP * STEP - buckets * STEP, newest + QUIET)


def receives_live_data(conn: psycopg.Connection) -> bool:
    read, newest = position(conn)
    if newest < time.time() - 120:
        return False
    log.info("Checking for live telemetry")
    for _ in range(12):  # seconds. The Collector sends something every 5
        time.sleep(1)
        if position(conn)[0] != read:
            return True
    return False


def position(conn: psycopg.Connection) -> tuple[int, int]:
    """How many messages have been read, and the time of the newest data."""
    row = conn.execute("SELECT coalesce(sum(next_offset), 0)::bigint, coalesce(max(last_bucket), 0) FROM progress")
    return row.fetchone() or (0, 0)


def send_alert(url: str, token: str, name: str, started: int, ended: int | None) -> None:
    alert = {
        "status": "resolved" if ended else "firing",
        "labels": {"alertname": "SloBurn"},
        "annotations": {"summary": "Requests are slow or failing"},
        "startsAt": timestamp(started),
        "endsAt": timestamp(ended) if ended else "0001-01-01T00:00:00Z",
        "fingerprint": name,
    }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    request = urllib.request.Request(f"{url}/api/alerts", json.dumps({"alerts": [alert]}).encode(), headers)
    with urllib.request.urlopen(request, timeout=10):
        pass


def timestamp(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def clock(seconds: int) -> str:
    return datetime.fromtimestamp(seconds).strftime("%H:%M:%S")
