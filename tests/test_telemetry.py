"""Reading OpenTelemetry messages, noticing symptoms and writing the report. Nothing here needs a server."""

import numpy as np
import pandas as pd
import pytest
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    AGGREGATION_TEMPORALITY_CUMULATIVE,
    AGGREGATION_TEMPORALITY_DELTA,
)

from culprit.detect import entry_services, find_symptom, recovered
from culprit.otlp import Totals, read_logs, read_metrics
from culprit.replay import load
from culprit.report import build_report, milliseconds, percent
from culprit.send import attribute, encode

T = 1_700_000_005
BUCKET = 1_700_000_000


def read(*messages: bytes) -> dict:
    totals = Totals()
    for message in messages:
        read_metrics(message, totals)
    return totals.result()


def test_signals_survive_the_trip_through_opentelemetry():
    row = {"api_cpu": 0.5, "web>api_calls": 40.0, "web>api_errors": 2.0, "web>api_client": 120.0, "x_mem": np.nan}
    result = read(*encode(row, T).values())
    averages = {(owner, signal): total / n for (owner, signal, _), (total, n) in result.items()}
    assert averages == {
        ("api", "cpu"): 0.5,
        ("web>api", "calls"): 40.0,
        ("web>api", "errors"): 2.0,
        ("web>api", "client"): pytest.approx(120.0),
    }
    assert {bucket for _, _, bucket in result} == {BUCKET}


def span_metric(name: str, labels: dict[str, str], temporality: int, unit: str = "ms") -> bytes:
    request = ExportMetricsServiceRequest()
    group = request.resource_metrics.add()
    attribute(group.resource.attributes, "service.name", "my_api")
    metric = group.scope_metrics.add().metrics.add()
    metric.name, metric.unit = name, unit
    metric.histogram.aggregation_temporality = temporality
    point = metric.histogram.data_points.add()
    point.time_unix_nano, point.count, point.sum = T * 10**9, 4, 200.0
    for key, value in labels.items():
        attribute(point.attributes, key, value)
    return request.SerializeToString()


def test_the_collectors_stand_in_for_customers_is_not_a_service():
    """But a real service may be called "user", and Sock Shop has one."""
    name = "traces_service_graph_request_client_seconds"
    virtual = {"client": "user", "server": "web", "connection_type": "virtual_node"}
    real = {"client": "user", "server": "user-db", "connection_type": ""}
    result = read(span_metric(name, virtual, 1, "s"), span_metric(name, real, 1, "s"))
    assert list(result) == [("user>user-db", "client", BUCKET)]


def test_response_time_comes_from_server_spans_only():
    server = span_metric("traces.span.metrics.duration", {"span.kind": "SPAN_KIND_SERVER"}, 1)
    client = span_metric("traces.span.metrics.duration", {"span.kind": "SPAN_KIND_CLIENT"}, 1)
    assert AGGREGATION_TEMPORALITY_DELTA == 1
    assert read(server, client) == {("my-api", "latency", BUCKET): (200.0, 4.0)}


def test_cumulative_values_are_rejected_and_counted():
    totals = Totals()
    labels = {"span.kind": "SPAN_KIND_SERVER"}
    read_metrics(span_metric("traces.span.metrics.duration", labels, AGGREGATION_TEMPORALITY_CUMULATIVE), totals)
    assert (totals.result(), totals.rejected) == ({}, 1)


def test_unreadable_message_raises():
    with pytest.raises(DecodeError):
        read_metrics(b"\xff\xff not protobuf", Totals())


def test_error_logs_by_severity_or_else_by_text():
    request = ExportLogsServiceRequest()
    group = request.resource_logs.add()
    attribute(group.resource.attributes, "service.name", "api")
    records = group.scope_logs.add().log_records
    for severity, text in [
        (9, "error in the text"),
        (17, "it broke"),
        (0, "java.lang.NullPointerException"),
        (0, "ok"),
    ]:
        record = records.add()
        record.time_unix_nano, record.severity_number, record.body.string_value = T * 10**9, severity, text
    totals = Totals()
    read_logs(request.SerializeToString(), totals)
    assert totals.result() == {("api", "loglines", BUCKET): (4.0, 4.0), ("api", "logerrors", BUCKET): (2.0, 2.0)}


def series(**columns: list[float]) -> pd.DataFrame:
    length = len(next(iter(columns.values())))
    return pd.DataFrame(columns, index=pd.RangeIndex(0, length * 10, 10), dtype=float)


def noisy(level: float, n: int, seed: int = 0) -> list[float]:
    return list(level + np.random.default_rng(seed).normal(0, level / 20, n))


def test_notices_a_slow_entry_service_and_when_it_began():
    signals = series(**{"web_latency": noisy(100, 60) + [400.0] * 4, "web>api_calls": [5.0] * 64})
    symptom = find_symptom(signals)
    assert symptom is not None
    assert (symptom.service, symptom.started_at) == ("web", 600)
    assert symptom.title == "web is 4.0x slower"


def test_ignores_a_slow_service_that_users_do_not_talk_to():
    signals = series(
        **{"web_latency": noisy(100, 64), "api_latency": noisy(50, 60) + [900.0] * 4, "web>api_calls": [5.0] * 64}
    )
    assert find_symptom(signals) is None
    assert find_symptom(signals, entries=("api",)) is not None


def test_ignores_a_single_failure_and_short_history():
    assert find_symptom(series(web_error=[0.0] * 60 + [1.0] * 4)) is None
    assert find_symptom(series(web_error=[0.0] * 60 + [9.0] * 4)) is not None
    assert find_symptom(series(web_error=[0.0] * 5 + [9.0] * 4)) is None


def test_recovery_needs_a_quiet_minute():
    slow = noisy(100, 30) + [400.0] * 20
    assert not recovered(series(web_latency=slow + [100.0] * 3), 300)
    assert recovered(series(web_latency=slow + [100.0] * 6), 300)


def test_entry_services_without_a_call_graph():
    assert entry_services(pd.Index(["a_cpu", "b_cpu"])) == {"a", "b"}
    assert entry_services(pd.Index(["a_cpu", "a>b_calls", "b>c_calls"])) == {"a"}


def test_report_explains_the_first_suspect():
    signals = load("train-ticket-order-delay")
    signals.index = signals.index * 10
    report = build_report(signals, 0)
    first = report["suspects"][0]
    assert first["service"] == "ts-order-service"
    assert report["confidence"] == "clear"
    assert first["evidence"][0]["text"] == "All 6 of its connections got slower, by 274 ms on average"
    assert len(first["evidence"][0]["points"]) == len(signals)
    assert [e["id"] for e in first["evidence"]] == ["ts-order-service/1", "ts-order-service/2", "ts-order-service/3"]


def test_readable_numbers():
    assert [milliseconds(v) for v in (0.44, 12.3, 2500)] == ["0.4 ms", "12 ms", "2.5 s"]
    assert [percent(v) for v in (0, 0.004, 0.25)] == ["0%", "0.4%", "25%"]
