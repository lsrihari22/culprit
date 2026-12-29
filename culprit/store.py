"""Everything that reads or writes PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterable
from importlib import resources

import numpy as np
import pandas as pd
import psycopg

from culprit.config import SAME_OUTAGE, STEP

# These add up over a bucket. All other signals are averages.
COUNTERS = {"calls", "errors", "error", "loglines", "logerrors"}
LATENESS = 2 * STEP  # how long to wait for stragglers before a bucket counts as complete
IDLE = 60  # a partition without unread messages whose data is this much older than the newest is idle

Key = tuple[str, str, int]  # owner, signal, bucket


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply new files from culprit/sql in order. A lock keeps processes that start together from racing."""
    applied = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(727274)")
        conn.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
        done = {name for (name,) in conn.execute("SELECT name FROM migrations")}
        files = sorted(resources.files("culprit").joinpath("sql").iterdir(), key=lambda f: f.name)
        for file in files:
            if file.name.endswith(".sql") and file.name not in done:
                conn.execute(file.read_text(encoding="utf-8").encode())
                conn.execute("INSERT INTO migrations VALUES (%s)", [file.name])
                applied.append(file.name)
    return applied


class SeriesIds:
    """Remembers series ids. New ones are committed on their own, so a batch that rolls back leaves no wrong id here."""

    def __init__(self) -> None:
        self._ids: dict[tuple[str, str], int] = {}

    def resolve(self, conn: psycopg.Connection, names: Iterable[tuple[str, str]]) -> dict[tuple[str, str], int]:
        missing = sorted({name for name in names if name not in self._ids})
        if missing:
            owners, signals = (list(column) for column in zip(*missing, strict=True))
            with conn.transaction():
                conn.execute(
                    "INSERT INTO series (owner, signal) SELECT * FROM unnest(%s::text[], %s::text[])"
                    " ON CONFLICT DO NOTHING",
                    [owners, signals],
                )
            rows = conn.execute(
                "SELECT owner, signal, id FROM series"
                " JOIN unnest(%s::text[], %s::text[]) AS wanted (owner, signal) USING (owner, signal)",
                [owners, signals],
            )
            self._ids.update({(owner, signal): id_ for owner, signal, id_ in rows})
        return self._ids


def add_samples(conn: psycopg.Connection, ids: SeriesIds, values: dict[Key, tuple[float, float]]) -> None:
    """Add to the stored buckets. Call `ids.resolve` first, outside the transaction.

    Rows are written in primary key order. Two consumers that touch the same rows then wait for each other
    instead of deadlocking.
    """
    known = ids.resolve(conn, ())
    rows = sorted((known[owner, signal], bucket, *value) for (owner, signal, bucket), value in values.items())
    if rows:
        columns = [list(column) for column in zip(*rows, strict=True)]
        conn.execute(
            "INSERT INTO samples (series_id, bucket, total, n)"
            " SELECT * FROM unnest(%b::int[], %b::bigint[], %b::float8[], %b::float8[])"
            " ON CONFLICT (series_id, bucket) DO UPDATE"
            " SET total = samples.total + excluded.total, n = samples.n + excluded.n",
            columns,
        )


def complete_until(conn: psycopg.Connection) -> int | None:
    """The newest bucket that no more data is expected for. Measured in the data's own time, not by the clock.

    That is as far as the slowest partition got. An idle one must not hold up the others, but one that still has
    unread messages must, or a report would be written without its data.
    """
    row = conn.execute(
        "SELECT min(last_bucket) FROM progress WHERE next_offset < end_offset"
        " OR (last_bucket > 0 AND last_bucket >= (SELECT max(last_bucket) FROM progress) - %s)",
        [IDLE],
    ).fetchone()
    return row[0] - LATENESS if row and row[0] else None


def load_signals(conn: psycopg.Connection, start: int, end: int) -> pd.DataFrame:
    """Signals for the buckets from start to end, both included, in the shape that culprit.rank expects."""
    rows = conn.execute(
        "SELECT owner, signal, bucket, total, n FROM samples JOIN series ON id = series_id"
        " WHERE bucket BETWEEN %s AND %s",
        [start, end],
    ).fetchall()
    index = pd.RangeIndex(start, end + 1, STEP, name="bucket")
    if not rows:
        return pd.DataFrame(index=index)
    frame = pd.DataFrame(rows, columns=["owner", "signal", "bucket", "total", "n"])
    counted = frame["signal"].isin(COUNTERS)
    frame["value"] = np.where(counted, frame["total"], frame["total"] / frame["n"])
    frame["column"] = frame["owner"] + "_" + frame["signal"]
    table = frame.pivot(index="bucket", columns="column", values="value")
    first, last = table.index.min(), table.index.max()
    table = table.reindex(index[(index >= first) & (index <= last)])
    for column in table.columns:
        if column.rsplit("_", 1)[1] in COUNTERS:
            table[column] = table[column].fillna(0.0)
    return table.astype(float)


def delete_old(conn: psycopg.Connection, before: int) -> int:
    return conn.execute("DELETE FROM samples WHERE bucket < %s", [before]).rowcount


def open_incident(conn: psycopg.Connection, title: str, source: str, started_at: int, now: int) -> tuple[int, bool]:
    """The open incident that a problem belongs to, or a new one. Returns its id and whether it is new.

    One outage sets off many alerts, and the detector may notice it too. The lock makes them all agree on one incident.
    Must be called inside a transaction, which holds the lock.
    """
    conn.execute("SELECT pg_advisory_xact_lock(727276)")
    row = conn.execute(
        "SELECT id FROM incidents WHERE resolved_at IS NULL AND abs(started_at - %s) <= %s ORDER BY id LIMIT 1",
        [started_at, SAME_OUTAGE],
    ).fetchone()
    if row:
        return row[0], False
    row = conn.execute(
        "INSERT INTO incidents (title, source, started_at, detected_at) VALUES (%s, %s, %s, %s) RETURNING id",
        [title, source, started_at, now],
    ).fetchone()
    assert row is not None
    return row[0], True


def add_alert(conn: psycopg.Connection, key: str, title: str, started_at: int) -> bool:
    """Record an alert that started. True if it opened a new incident."""
    with conn.transaction():
        if conn.execute("SELECT 1 FROM alerts WHERE key = %s", [key]).fetchone():
            return False
        newest = conn.execute("SELECT max(last_bucket) FROM progress").fetchone()
        now = max(started_at, (newest and newest[0]) or 0)
        incident, is_new = open_incident(conn, title, "alert", started_at // STEP * STEP, now)
        conn.execute(
            "INSERT INTO alerts (key, incident_id, title, started_at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            [key, incident, title, started_at],
        )
    return is_new


def resolve_alert(conn: psycopg.Connection, key: str, ended_at: int) -> None:
    """Close the alert, and its incident too if that was the last open one."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(727276)")
        row = conn.execute(
            "UPDATE alerts SET resolved_at = %s WHERE key = %s AND resolved_at IS NULL RETURNING incident_id",
            [ended_at, key],
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE incidents SET resolved_at = %s, updated_at = now() WHERE id = %s AND resolved_at IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM alerts WHERE incident_id = incidents.id AND resolved_at IS NULL)",
                [ended_at, row[0]],
            )
