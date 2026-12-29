"""Everything that needs Kafka and PostgreSQL."""

import time
from dataclasses import replace

import psycopg
import pytest
from fastapi.testclient import TestClient

from bench.sandbox import start
from culprit.api import create_app
from culprit.ingest import Fenced, Ingester, Record, create_topics
from culprit.rank import rank
from culprit.replay import load, receives_live_data, replay
from culprit.send import encode, producer
from culprit.store import COUNTERS, add_alert, complete_until, load_signals, migrate, resolve_alert
from culprit.watch import Watcher

T = 1_700_000_000


def records(topic: str, offsets: range, partition: int = 0) -> list[Record]:
    return [Record(topic, partition, i, encode({"web>api_calls": 1.0}, T)["web"]) for i in offsets]


@pytest.fixture
def ingester(box):
    made = []

    def make() -> Ingester:
        ingester = Ingester(box)
        ingester.positions = ingester.stored_positions([(box.metrics_topic, 0), (box.metrics_topic, 1)])
        made.append(ingester)
        return ingester

    yield make
    for ingester in made:
        ingester.consumer.close()
        ingester.conn.close()


def total(settings) -> float:
    with psycopg.connect(settings.database_url) as conn:
        row = conn.execute("SELECT coalesce(sum(total), 0) FROM samples").fetchone()
    return row[0]


def test_messages_that_come_again_are_not_counted_again(box, ingester):
    worker = ingester()
    worker.store(records(box.metrics_topic, range(0, 10)))
    worker.store(records(box.metrics_topic, range(5, 12)))
    assert total(box) == 12


def test_consumer_that_froze_cannot_store_old_messages(box, ingester):
    frozen, successor = ingester(), ingester()
    successor.store(records(box.metrics_topic, range(0, 10)))
    with pytest.raises(Fenced):
        frozen.store(records(box.metrics_topic, range(0, 4)))
    assert total(box) == 10


def test_a_fenced_batch_is_dropped_completely(box, ingester):
    """Partition 1 is still ours, but it shares the transaction with partition 0, which is not."""
    frozen, successor = ingester(), ingester()
    successor.store(records(box.metrics_topic, range(0, 10)))
    with pytest.raises(Fenced):
        frozen.store(records(box.metrics_topic, range(0, 4)) + records(box.metrics_topic, range(0, 4), partition=1))
    assert total(box) == 10
    frozen.positions = frozen.stored_positions(frozen.positions)
    assert frozen.positions == {(box.metrics_topic, 0): 10, (box.metrics_topic, 1): 0}


def test_unreadable_message_does_not_block_the_rest(box, ingester):
    batch = records(box.metrics_topic, range(0, 3))
    batch[1] = replace(batch[1], value=b"\xff\xff")
    worker = ingester()
    worker.store(batch)
    assert total(box) == 2
    assert worker.positions[box.metrics_topic, 0] == 3


def test_setup_can_run_again(box):
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        assert migrate(conn) == []
    assert create_topics(box) == []


def set_progress(conn, *partitions: tuple[int, int, int]) -> None:
    """Rows of (next_offset, end_offset, last_bucket), one per partition."""
    conn.execute("DELETE FROM progress")
    for i, values in enumerate(partitions):
        conn.execute(
            "INSERT INTO progress (topic, partition, next_offset, end_offset, last_bucket)"
            " VALUES ('m', %s, %s, %s, %s)",
            [i, *values],
        )


def test_idle_partition_does_not_hold_up_the_others(box):
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        assert complete_until(conn) is None
        set_progress(conn, (5, 5, 1000), (5, 5, 990), (5, 5, 100), (0, 0, 0))
        assert complete_until(conn) == 970


def test_partition_with_unread_messages_does(box):
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        set_progress(conn, (5, 5, 1000), (5, 9, 700))
        assert complete_until(conn) == 680
        set_progress(conn, (5, 5, 1000), (0, 9, 0))
        assert complete_until(conn) is None


def test_topic_that_was_created_again_is_read_from_the_beginning(box):
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        for partition in range(box.partitions):
            conn.execute("INSERT INTO progress VALUES (%s, %s, 5000)", [box.metrics_topic, partition])
    out = producer(box)
    for service, message in encode({"api_cpu": 1.0, "web_cpu": 1.0, "db_cpu": 1.0}, T).items():
        out.produce(box.metrics_topic, message, key=service)
    out.flush(10)
    worker = start(box, "culprit.cli", "ingest")
    try:
        deadline = time.monotonic() + 20
        while total(box) < 3 and time.monotonic() < deadline:
            time.sleep(0.2)
    finally:
        worker.kill()
        worker.wait()
    assert total(box) == 3


def test_alerts_of_one_outage_share_an_incident(box):
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        assert add_alert(conn, "a", "Slow", T)
        assert not add_alert(conn, "a", "Slow", T)
        assert not add_alert(conn, "b", "Errors", T + 90)
        assert add_alert(conn, "c", "Something else", T + 9000)

        def still_open():
            return [id_ for (id_,) in conn.execute("SELECT id FROM incidents WHERE resolved_at IS NULL ORDER BY id")]

        resolve_alert(conn, "a", T + 300)
        assert len(still_open()) == 2
        resolve_alert(conn, "b", T + 400)
        assert len(still_open()) == 1


def test_alert_without_telemetry_says_so(box, ingester):
    ingester().store([Record(box.metrics_topic, 0, 0, encode({"api_cpu": 1.0}, T + 1000)["api"])])
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        add_alert(conn, "a", "Slow", T + 100)
        Watcher(box).step()
        report, resolved = conn.execute("SELECT report, resolved_at FROM incidents").fetchone()
    assert "no telemetry" in report["problem"]
    assert resolved


@pytest.fixture
def client(box):
    with TestClient(create_app(replace(box, alert_token="secret"))) as client:
        yield client


def alert(**changes) -> dict:
    values = {
        "status": "firing",
        "startsAt": "2026-01-01T10:00:00Z",
        "fingerprint": "f",
        "labels": {"alertname": "Slow"},
    }
    return {"alerts": [values | changes]}


def test_alert_webhook(client):
    good = {"Authorization": "Bearer secret"}
    assert client.post("/api/alerts", json=alert()).status_code == 401
    assert client.post("/api/alerts", json=alert(), headers={"Authorization": "Bearer nö".encode()}).status_code == 401
    assert client.post("/api/alerts", json={"alerts": [{}]}, headers=good).status_code == 422
    assert client.post("/api/alerts", json=alert(), headers=good).json() == {"opened": 1}
    assert client.post("/api/alerts", json=alert(), headers=good).json() == {"opened": 0}
    client.post("/api/alerts", json=alert(status="resolved", endsAt="2026-01-01T10:30:00Z"), headers=good)
    (incident,) = client.get("/api/incidents").json()
    assert incident["title"] == "Slow"
    assert incident["resolved_at"] - incident["started_at"] == 1800


def test_alerts_are_off_without_a_token(box):
    with TestClient(create_app(replace(box, alert_token=""))) as client:
        assert client.post("/api/alerts", json=alert(), headers={"Authorization": "Bearer "}).status_code == 503


def test_replay_refuses_to_run_next_to_live_services(box, monkeypatch):
    with psycopg.connect(box.database_url, autocommit=True) as conn:
        now = int(time.time())
        set_progress(conn, (5, 5, now))
        monkeypatch.setattr("culprit.replay.time.sleep", lambda _: None)
        assert not receives_live_data(conn)
        monkeypatch.setattr("culprit.replay.time.sleep", lambda _: set_progress(conn, (6, 6, now)))
        assert receives_live_data(conn)
        set_progress(conn, (5, 5, now - 3600))
        assert not receives_live_data(conn)


def test_simple_endpoints(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert "culprit_batch_seconds" in client.get("/metrics").text
    assert client.get("/api/status").json()["newest"] is None
    assert client.get("/api/incidents/1").status_code == 404
    client.post("/api/alerts", json=alert(), headers={"Authorization": "Bearer secret"})
    assert client.post("/api/incidents/1/explain").status_code == 409


def test_recorded_outage_from_kafka_to_report(box):
    """The whole way: OpenTelemetry messages, Kafka, a consumer process, PostgreSQL, detector and report."""
    name = "sock-shop-carts-bug"
    worker = start(box, "culprit.cli", "ingest")
    try:
        fault = replay(name, box, speed=2000)
        with psycopg.connect(box.database_url, autocommit=True) as conn:
            add_alert(conn, "a", "Slow", fault)
            deadline = time.monotonic() + 30
            while (complete_until(conn) or 0) < fault + 600 and time.monotonic() < deadline:
                time.sleep(0.2)
            Watcher(box).step()
            stored = load_signals(conn, fault - 600, fault + 590)
            report = conn.execute("SELECT report FROM incidents").fetchone()[0]
    finally:
        worker.kill()
        worker.wait()
    direct = load(name)
    direct.index = direct.index * 10 + fault
    for column in direct.columns:
        expected = direct[column].fillna(0) if column.rsplit("_", 1)[1] in COUNTERS else direct[column]
        if column in stored:
            assert stored[column].to_numpy() == pytest.approx(expected.to_numpy(), nan_ok=True), column
        else:
            assert not expected.any(), column
    assert [s["service"] for s in report["suspects"]] == [s.service for s in rank(direct, fault)][:5]
