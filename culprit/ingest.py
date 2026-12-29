"""Kafka consumer that stores telemetry so that every message counts exactly once, even when a consumer is killed.

Kafka delivers at least once: after a crash, messages are read again. The fix is to keep the read position in
PostgreSQL and move it in the same transaction that adds the values. Either both happen or neither does.
"""

from __future__ import annotations

import logging
import signal
import time
from collections.abc import Iterable
from dataclasses import dataclass

import psycopg
from confluent_kafka import Consumer, KafkaError, KafkaException, Message, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
from google.protobuf.message import DecodeError
from prometheus_client import Counter, Gauge, Histogram

from culprit.config import Settings
from culprit.otlp import Totals, read_logs, read_metrics
from culprit.store import SeriesIds, add_samples

log = logging.getLogger("culprit.ingest")

BATCH = 500  # messages
MESSAGES = Counter("culprit_messages_total", "Kafka messages stored", ["topic"])
POINTS = Counter("culprit_points_total", "Data points stored")
REJECTED = Counter("culprit_rejected_total", "Messages or data points that could not be read", ["reason"])
FENCED = Counter("culprit_fenced_total", "Batches dropped because another consumer owns the partition")
BATCH_SECONDS = Histogram("culprit_batch_seconds", "Time to store one batch")
LAG = Gauge("culprit_lag_messages", "Messages waiting in Kafka", ["topic", "partition"])

Partition = tuple[str, int]


@dataclass(frozen=True, slots=True)
class Record:
    topic: str
    partition: int
    offset: int
    value: bytes

    @property
    def source(self) -> Partition:
        return self.topic, self.partition


class Fenced(Exception):
    """Another consumer has stored data for one of these partitions, so this batch must not be stored."""


class Ingester:
    def __init__(self, settings: Settings, **consumer_options: object) -> None:
        self.settings = settings
        self.conn = psycopg.connect(settings.database_url, autocommit=True)
        self.ids = SeriesIds()
        self.positions: dict[Partition, int] = {}  # next offset to store, as this consumer believes it to be
        self.stopping = False
        self.consumer = Consumer(
            {
                "bootstrap.servers": settings.kafka,
                "group.id": settings.group,
                "enable.auto.commit": False,  # PostgreSQL holds the truth, see below
                "auto.offset.reset": "earliest",
                "session.timeout.ms": 10_000,
                "fetch.wait.max.ms": 100,
                "queued.max.messages.kbytes": 32_768,
                **({"group.instance.id": settings.instance} if settings.instance else {}),
                **consumer_options,
            }
        )

    def run(self) -> None:
        topics = [self.settings.metrics_topic, self.settings.logs_topic]
        self.consumer.subscribe(topics, on_assign=self.on_assign, on_revoke=self.on_revoke, on_lost=self.on_revoke)
        log.info("Waiting for messages on %s", ", ".join(topics))
        try:
            while not self.stopping:
                records = [r for m in self.consumer.consume(BATCH, timeout=0.5) if (r := self.read(m))]
                if records:
                    self.handle(records)
        finally:
            self.consumer.close()
            self.conn.close()

    def stop(self, *_: object) -> None:
        self.stopping = True

    @staticmethod
    def read(message: Message) -> Record | None:
        error = message.error()
        if error is None:
            return Record(
                message.topic() or "", message.partition() or 0, message.offset() or 0, message.value() or b""
            )
        if error.fatal():
            raise KafkaException(error)
        if error.code() not in (KafkaError._PARTITION_EOF, KafkaError.UNKNOWN_TOPIC_OR_PART):
            log.warning("Kafka: %s", error)
        return None

    def on_assign(self, consumer: Consumer, partitions: list[TopicPartition]) -> None:
        """Continue from the position in PostgreSQL. The one Kafka remembers may be older or newer."""
        self.positions = self.stored_positions((p.topic, p.partition) for p in partitions)
        for p in partitions:
            source = p.topic, p.partition
            first, end = consumer.get_watermark_offsets(TopicPartition(*source), timeout=10)
            if self.positions[source] > end:
                log.warning("%s/%d is shorter than what was read from it, so it must be new. Starting over", *source)
                self.positions[source] = first
            self.conn.execute(
                "UPDATE progress SET next_offset = %s, end_offset = %s WHERE topic = %s AND partition = %s",
                [self.positions[source], end, *source],
            )
            p.offset = self.positions[source]
        consumer.assign(partitions)
        log.info("Reading %d partitions", len(partitions))

    def on_revoke(self, consumer: Consumer, partitions: list[TopicPartition]) -> None:
        self.positions.clear()

    def stored_positions(self, partitions: Iterable[Partition]) -> dict[Partition, int]:
        result = {}
        for topic, partition in partitions:
            self.conn.execute(
                "INSERT INTO progress (topic, partition, next_offset) VALUES (%s, %s, 0) ON CONFLICT DO NOTHING",
                [topic, partition],
            )
            row = self.conn.execute(
                "SELECT next_offset FROM progress WHERE topic = %s AND partition = %s", [topic, partition]
            ).fetchone()
            assert row is not None
            result[topic, partition] = row[0]
        return result

    def handle(self, records: list[Record]) -> None:
        with BATCH_SECONDS.time():
            try:
                self.store(records)
            except Fenced:
                FENCED.inc()
                log.warning("Another consumer took over a partition, dropping this batch")
                self.rewind(records)

    def store(self, records: list[Record]) -> None:
        totals: dict[Partition, Totals] = {}
        ends: dict[Partition, int] = {}  # the position after this batch
        for record in records:
            position = self.positions.get(record.source)
            if position is None or record.offset < position:
                continue  # the partition was taken away, or this message is already stored
            decode(record, totals.setdefault(record.source, Totals()))
            ends[record.source] = record.offset + 1
        if not ends:
            return

        merged = merge(totals.values())
        self.ids.resolve(self.conn, {(owner, name) for owner, name, _ in merged})
        with self.conn.transaction():
            for source, end in sorted(ends.items()):
                # Move the position only if it is still where this consumer left it. A consumer that froze and lost
                # its partition finds a different number here, and its whole batch is rolled back.
                moved = self.conn.execute(
                    "UPDATE progress SET next_offset = %s, end_offset = %s, last_bucket = greatest(last_bucket, %s)"
                    " WHERE topic = %s AND partition = %s AND next_offset = %s",
                    [end, max(end, self.end_of(source)), totals[source].newest, *source, self.positions[source]],
                )
                if moved.rowcount == 0:
                    raise Fenced
            add_samples(self.conn, self.ids, merged)
        self.positions.update(ends)
        self.report(records, totals, ends)

    def end_of(self, source: Partition) -> int:
        """Where the partition ended when messages last came in. Asks nobody, so it costs nothing."""
        return self.consumer.get_watermark_offsets(TopicPartition(*source), cached=True)[1]

    def rewind(self, records: list[Record]) -> None:
        """Read the affected partitions again from wherever PostgreSQL says they are."""
        touched = {r.source for r in records} & self.positions.keys()
        self.positions.update(self.stored_positions(touched))
        for source in touched:
            self.consumer.seek(TopicPartition(*source, self.positions[source]))

    def report(self, records: list[Record], totals: dict[Partition, Totals], ends: dict[Partition, int]) -> None:
        for record in records:
            MESSAGES.labels(record.topic).inc()
        for total in totals.values():
            POINTS.inc(total.points)
            REJECTED.labels("cumulative").inc(total.rejected)
        for source, end in ends.items():
            LAG.labels(*source).set(max(self.end_of(source) - end, 0))
        # Only so that Kafka's own tools can show the lag. Nothing is ever read from here.
        self.consumer.commit(offsets=[TopicPartition(*source, end) for source, end in ends.items()], asynchronous=True)


def create_topics(settings: Settings) -> list[str]:
    kafka = AdminClient({"bootstrap.servers": settings.kafka})
    wanted = [settings.metrics_topic, settings.logs_topic]
    created = []
    for name, result in kafka.create_topics([NewTopic(t, settings.partitions, 1) for t in wanted]).items():
        try:
            result.result(30)
            created.append(name)
        except KafkaException as error:
            if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
    return created


def decode(record: Record, totals: Totals) -> None:
    """Add one message. One that cannot be read is counted and skipped, or it would block its partition forever."""
    read = read_logs if "logs" in record.topic else read_metrics
    try:
        read(record.value, totals)
    except DecodeError:
        REJECTED.labels("unreadable").inc()
        log.warning("Skipped unreadable message %s/%d at offset %d", *record.source, record.offset)


def merge(parts: Iterable[Totals]) -> dict[tuple[str, str, int], tuple[float, float]]:
    merged: dict[tuple[str, str, int], tuple[float, float]] = {}
    for part in parts:
        for key, (total, n) in part.result().items():
            old = merged.get(key, (0.0, 0.0))
            merged[key] = (old[0] + total, old[1] + n)
    return merged


def run(settings: Settings) -> None:
    """Keep consuming. After a database or broker error, start over from the stored position."""
    current: list[Ingester] = []
    stopped = False

    def stop(*_: object) -> None:
        nonlocal stopped
        stopped = True
        for ingester in current:
            ingester.stop()

    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, stop)
    wait = 1.0
    while not stopped:
        began = time.monotonic()
        try:
            current[:] = [Ingester(settings)]
            current[0].run()
        except (psycopg.OperationalError, KafkaException) as error:
            wait = 1.0 if time.monotonic() - began > 60 else min(wait * 2, 30)
            log.error("%s. Trying again in %.0f s", error, wait)
            time.sleep(wait)
