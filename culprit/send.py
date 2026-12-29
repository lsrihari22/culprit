"""Writes signals to Kafka as OpenTelemetry messages. Used by the replay, the load test and the crash test."""

from __future__ import annotations

from collections import defaultdict

import pandas as pd
from confluent_kafka import Producer
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.metrics.v1.metrics_pb2 import AGGREGATION_TEMPORALITY_DELTA

from culprit.config import Settings
from culprit.store import COUNTERS

EDGE_METRICS = {
    "calls": "traces_service_graph_request_total",
    "errors": "traces_service_graph_request_failed_total",
    "client": "traces_service_graph_request_client_seconds",
    "server": "traces_service_graph_request_server_seconds",
}


def attribute(target, key: str, value: str) -> None:
    item = target.add()
    item.key, item.value.string_value = key, value


def encode(row: pd.Series | dict[str, float], time: int) -> dict[str, bytes]:
    """One time step of a signal table as one OTLP message per service, in the form the Collector sends."""
    requests: dict[str, ExportMetricsServiceRequest] = defaultdict(ExportMetricsServiceRequest)
    scopes = {}
    nanos = time * 1_000_000_000
    for column, value in row.items():
        owner, signal = str(column).rsplit("_", 1)
        if pd.isna(value) or (signal in COUNTERS and value == 0):
            continue
        service = owner.split(">")[0]
        if service not in scopes:
            resource = requests[service].resource_metrics.add()
            attribute(resource.resource.attributes, "service.name", service)
            scopes[service] = resource.scope_metrics.add()
        metric = scopes[service].metrics.add()
        if ">" not in owner:
            metric.name = f"culprit.{signal}"
            point = metric.gauge.data_points.add()
            point.time_unix_nano, point.as_double = nanos, float(value)
            continue
        metric.name = EDGE_METRICS[signal]
        if signal in COUNTERS:
            metric.sum.aggregation_temporality = AGGREGATION_TEMPORALITY_DELTA
            metric.sum.is_monotonic = True
            point = metric.sum.data_points.add()
            point.as_double = float(value)
        else:
            metric.unit = "s"
            metric.histogram.aggregation_temporality = AGGREGATION_TEMPORALITY_DELTA
            point = metric.histogram.data_points.add()
            calls = max(int(row.get(f"{owner}_calls", 1) or 1), 1)
            point.count, point.sum = calls, float(value) / 1000 * calls
        point.time_unix_nano = nanos
        caller, callee = owner.split(">")
        attribute(point.attributes, "client", caller)
        attribute(point.attributes, "server", callee)
    return {service: request.SerializeToString() for service, request in requests.items()}


def producer(settings: Settings) -> Producer:
    return Producer({"bootstrap.servers": settings.kafka, "linger.ms": 20, "compression.type": "lz4", "acks": "all"})
