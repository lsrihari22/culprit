"""Settings, read from the environment once at start."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

STEP = 10  # seconds covered by one stored value
SAME_OUTAGE = 600  # a problem that starts this close to an open incident belongs to it


def _list(name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in os.environ.get(name, "").split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str = os.environ.get("DATABASE_URL", "postgresql://culprit@127.0.0.1:5548/culprit")
    kafka: str = os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:9192")
    metrics_topic: str = os.environ.get("KAFKA_METRICS_TOPIC", "otlp_metrics")
    logs_topic: str = os.environ.get("KAFKA_LOGS_TOPIC", "otlp_logs")
    partitions: int = int(os.environ.get("KAFKA_PARTITIONS", "4"))  # as many consumers can share the work
    group: str = os.environ.get("KAFKA_GROUP", "culprit")
    instance: str = os.environ.get("KAFKA_INSTANCE", "")  # a fixed name lets a restarted consumer resume at once
    entry_services: tuple[str, ...] = field(default_factory=lambda: _list("ENTRY_SERVICES"))
    retention_hours: int = int(os.environ.get("RETENTION_HOURS", "72"))
    alert_token: str = os.environ.get("ALERT_TOKEN", "")
    explain: str = os.environ.get("EXPLAIN", "").lower()  # claude, ollama or nothing
    explain_model: str = os.environ.get("EXPLAIN_MODEL", "")
    ollama_url: str = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    host: str = os.environ.get("HOST", "127.0.0.1")
    port: int = int(os.environ.get("PORT", "4430"))


settings = Settings()
