"""A fresh database and fresh Kafka topics for one test run, on the servers named in the usual settings."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import psycopg

from culprit.config import Settings
from culprit.ingest import create_topics
from culprit.store import migrate


@contextmanager
def sandbox(partitions: int = 4) -> Iterator[Settings]:
    base = Settings()
    name = f"culprit_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(base.database_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}".encode())
    settings = replace(
        base,
        database_url=base.database_url.rsplit("/", 1)[0] + f"/{name}",
        metrics_topic=f"{name}_metrics",
        logs_topic=f"{name}_logs",
        group=name,
        partitions=partitions,
    )
    create_topics(settings)
    try:
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            migrate(conn)
        yield settings
    finally:  # the topics stay, because deleting topics crashes Kafka on Windows
        with psycopg.connect(base.database_url, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)".encode())


def start(settings: Settings, *command: str, instance: str = "", log: Path | None = None) -> subprocess.Popen[bytes]:
    """Run a command of ours as a separate process that uses the sandbox. Its output is added to `log`, if given."""
    env = os.environ | {
        "DATABASE_URL": settings.database_url,
        "KAFKA_BOOTSTRAP": settings.kafka,
        "KAFKA_METRICS_TOPIC": settings.metrics_topic,
        "KAFKA_LOGS_TOPIC": settings.logs_topic,
        "KAFKA_GROUP": settings.group,
        "KAFKA_INSTANCE": instance,
        "ALERT_TOKEN": settings.alert_token,
        "PORT": str(settings.port),
    }
    with open(log or os.devnull, "ab") as output:
        return subprocess.Popen([sys.executable, "-m", *command], env=env, stdout=output, stderr=output)
