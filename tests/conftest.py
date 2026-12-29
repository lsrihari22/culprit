"""Tests marked `services` need Kafka and PostgreSQL. They are skipped if those are not running, except in CI."""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest
from confluent_kafka import KafkaException
from confluent_kafka.admin import AdminClient

from bench.sandbox import sandbox
from culprit.config import Settings


def services_running() -> bool:
    settings = Settings()
    try:
        psycopg.connect(settings.database_url, connect_timeout=2).close()
        AdminClient({"bootstrap.servers": settings.kafka, "log_level": 0}).list_topics(timeout=3)
    except (psycopg.OperationalError, KafkaException):
        return False
    return True


@pytest.fixture(scope="session")
def _services() -> None:
    if not services_running():
        if os.environ.get("CI"):
            pytest.fail("Kafka and PostgreSQL must be running in CI")
        pytest.skip("Kafka and PostgreSQL are not running")


@pytest.fixture
def box(_services: None) -> Iterator[Settings]:
    with sandbox() as settings:
        yield settings
