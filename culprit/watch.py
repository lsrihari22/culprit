"""Follows the stored telemetry, opens an incident when users are affected, and keeps its report up to date."""

from __future__ import annotations

import logging
import threading

import psycopg
from psycopg.types.json import Jsonb

from culprit.config import STEP, Settings
from culprit.detect import BASELINE, RECENT, find_symptom, recovered
from culprit.report import build_report
from culprit.store import complete_until, delete_old, load_signals, open_incident

log = logging.getLogger("culprit.watch")

HISTORY = 600  # seconds before the incident to compare with
FOLLOW = 600  # seconds after its start that the report keeps improving. More data did not help in the benchmark
SETTLE = 30  # do not name anyone before there is this much data
LEADER_LOCK = 727275


class Watcher:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.conn = psycopg.connect(settings.database_url, autocommit=True)
        self.seen: int | None = None

    def lead(self) -> bool:
        """Only one watcher works at a time. The lock is freed by PostgreSQL as soon as its holder is gone."""
        row = self.conn.execute("SELECT pg_try_advisory_lock(%s)", [LEADER_LOCK]).fetchone()
        return bool(row and row[0])

    def step(self) -> bool:
        """Look at the newest complete bucket. False if there is nothing new."""
        now = complete_until(self.conn)
        if now is None or now == self.seen:
            return False
        if self.seen is None or now // 3600 != self.seen // 3600:
            delete_old(self.conn, now - self.settings.retention_hours * 3600)
        self.seen = now

        self.look_for_symptoms(now)
        for incident in self.open_incidents():
            self.follow(*incident, now)
        return True

    def open_incidents(self) -> list[tuple[int, int, bool, bool]]:
        return self.conn.execute(
            "SELECT id, started_at, report IS NOT NULL, EXISTS (SELECT 1 FROM alerts WHERE incident_id = incidents.id)"
            " FROM incidents WHERE resolved_at IS NULL ORDER BY id"
        ).fetchall()

    def look_for_symptoms(self, now: int) -> None:
        if any(not has_alert for _, _, _, has_alert in self.open_incidents()):
            return  # the detector already has one open
        signals = load_signals(self.conn, now - (BASELINE + RECENT) * STEP, now)
        symptom = find_symptom(signals, self.settings.entry_services)
        if symptom is None:
            return
        last = self.conn.execute("SELECT max(resolved_at) FROM incidents").fetchone()
        if last and last[0] and symptom.started_at <= last[0]:
            return  # still the tail of the previous incident
        with self.conn.transaction():
            _, is_new = open_incident(self.conn, symptom.title, "detector", symptom.started_at, now)
        if is_new:
            log.info("New incident: %s", symptom.title)

    def follow(self, id_: int, started_at: int, has_report: bool, has_alert: bool, now: int) -> None:
        if now - started_at < SETTLE:
            return
        if now - started_at <= FOLLOW or not has_report:
            signals = load_signals(self.conn, started_at - HISTORY, min(now, started_at + FOLLOW))
            if signals.empty or signals.index[0] >= started_at or signals.index[-1] < started_at:
                log.warning("Incident %d: telemetry from before or after its start is missing", id_)
                self.conn.execute(
                    "UPDATE incidents SET report = %s, resolved_at = %s, updated_at = now() WHERE id = %s",
                    [Jsonb({"problem": "There is no telemetry from both before and after the start."}), now, id_],
                )
                return
            self.conn.execute(
                "UPDATE incidents SET report = %s, updated_at = now() WHERE id = %s",
                [Jsonb(build_report(signals, started_at)), id_],
            )
        # An alert is closed by whoever raised it: it can be about something that the detector does not look at.
        if not has_alert:
            signals = load_signals(self.conn, started_at - HISTORY, now)
            if recovered(signals, started_at, self.settings.entry_services):
                self.conn.execute("UPDATE incidents SET resolved_at = %s, updated_at = now() WHERE id = %s", [now, id_])
                log.info("Incident %d is over", id_)


def run(settings: Settings, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            watcher = Watcher(settings)
            while not stop.is_set() and not watcher.lead():
                stop.wait(5)
            log.info("Watching")
            while not stop.is_set():
                if not watcher.step():
                    stop.wait(1)
        except psycopg.OperationalError as error:
            log.error("%s. Trying again in 5 s", error)
            stop.wait(5)
