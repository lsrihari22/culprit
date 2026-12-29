"""Turns OpenTelemetry messages (OTLP protobuf, as written to Kafka by the Collector) into sums per 10 seconds."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.metrics.v1.metrics_pb2 import AGGREGATION_TEMPORALITY_DELTA, Metric

from culprit.config import STEP
from culprit.errors import ERROR_PATTERN
from culprit.store import Key

ERROR_TEXT = re.compile(ERROR_PATTERN)
SEVERITY_ERROR = 17  # OTLP: 17 and above is ERROR or FATAL

# Metric names from the Collector's receivers and the OpenTelemetry SDKs, and the signal each one becomes.
RESOURCE_METRICS = {
    "process.cpu.utilization": "cpu",
    "container.cpu.utilization": "cpu",
    "k8s.pod.cpu.usage": "cpu",
    "process.memory.usage": "mem",
    "container.memory.usage.total": "mem",
    "k8s.pod.memory.working_set": "mem",
}
OWN_PREFIX = "culprit."  # "culprit.cpu" and so on: for anyone who wants to send signals directly

# From the Collector's servicegraph connector, which matches the two sides of every call.
GRAPH_METRICS = {
    "traces_service_graph_request": "calls",
    "traces_service_graph_request_total": "calls",
    "traces_service_graph_request_failed": "errors",
    "traces_service_graph_request_failed_total": "errors",
    "traces_service_graph_request_client": "client",
    "traces_service_graph_request_client_seconds": "client",
    "traces_service_graph_request_server": "server",
    "traces_service_graph_request_server_seconds": "server",
}
# From the Collector's spanmetrics connector.
SPAN_DURATION = {"traces.span.metrics.duration", "traces_span_metrics_duration"}
SPAN_CALLS = {"traces.span.metrics.calls", "traces_span_metrics_calls"}


class Totals:
    """Adds up values per series and bucket. `rejected` counts data points that could not be used."""

    def __init__(self) -> None:
        self.values: dict[Key, list[float]] = defaultdict(lambda: [0.0, 0.0])
        self.points = 0
        self.rejected = 0
        self.newest = 0

    def add(self, owner: str, signal: str, time_ns: int, total: float, n: float = 1.0) -> None:
        bucket = time_ns // 1_000_000_000 // STEP * STEP
        value = self.values[owner, signal, bucket]
        value[0] += total
        value[1] += n
        self.points += 1
        self.newest = max(self.newest, bucket)

    def result(self) -> dict[Key, tuple[float, float]]:
        return {key: (total, n) for key, (total, n) in self.values.items()}


def text_attributes(attributes) -> dict[str, str]:
    return {a.key: a.value.string_value for a in attributes if a.value.HasField("string_value")}


def service_name(resource) -> str | None:
    found = text_attributes(resource.attributes)
    for key in ("service.name", "k8s.deployment.name", "container.name"):
        if found.get(key):
            return clean(found[key])
    return None


def clean(name: str) -> str:
    """ "_" and ">" separate the parts of a signal name, so they cannot be part of a service name."""
    return name.replace("_", "-").replace(">", "-")


def read_metrics(message: bytes, totals: Totals) -> None:
    for group in ExportMetricsServiceRequest.FromString(message).resource_metrics:
        service = service_name(group.resource)
        for scope in group.scope_metrics:
            for metric in scope.metrics:
                read_metric(metric, service, totals)


def read_metric(metric: Metric, service: str | None, totals: Totals) -> None:
    name = metric.name
    if name in GRAPH_METRICS:
        signal = GRAPH_METRICS[name]
        for point, total, n in delta_points(metric, totals):
            sides = text_attributes(point.attributes)
            if sides.get("connection_type") == "virtual_node" and sides.get("client") == "user":
                continue  # the Collector's stand-in for whoever calls the first service. It has no telemetry
            if sides.get("client") and sides.get("server"):
                edge = f"{clean(sides['client'])}>{clean(sides['server'])}"
                totals.add(edge, signal, point.time_unix_nano, total, n)
    elif name in SPAN_DURATION or name in SPAN_CALLS:
        for point, total, n in delta_points(metric, totals):
            labels = text_attributes(point.attributes)
            owner = clean(labels.get("service.name") or service or "")
            if not owner or labels.get("span.kind") != "SPAN_KIND_SERVER":
                continue
            if name in SPAN_DURATION:
                totals.add(owner, "latency", point.time_unix_nano, total, n)
            elif labels.get("status.code") == "STATUS_CODE_ERROR":
                totals.add(owner, "error", point.time_unix_nano, total)
    elif service and (name in RESOURCE_METRICS or name.startswith(OWN_PREFIX)):
        signal = RESOURCE_METRICS.get(name) or name.removeprefix(OWN_PREFIX)
        data = metric.gauge if metric.HasField("gauge") else metric.sum
        for point in data.data_points:
            value = point.as_double if point.HasField("as_double") else float(point.as_int)
            totals.add(service, signal, point.time_unix_nano, value)


def delta_points(metric: Metric, totals: Totals) -> Iterator[tuple]:
    """Points of a counter or histogram as (point, total, count), with times in milliseconds.

    Only deltas can be added up. Cumulative ones need the Collector's cumulativetodelta processor in front.
    """
    is_histogram = metric.HasField("histogram")
    data = metric.histogram if is_histogram else metric.sum
    if data.aggregation_temporality != AGGREGATION_TEMPORALITY_DELTA:
        totals.rejected += len(data.data_points)
        return
    scale = 1000.0 if metric.unit == "s" or metric.name.endswith("_seconds") else 1.0
    for point in data.data_points:
        if is_histogram:
            if point.count:
                yield point, point.sum * scale, float(point.count)
        else:
            yield point, point.as_double if point.HasField("as_double") else float(point.as_int), 1.0


def read_logs(message: bytes, totals: Totals) -> None:
    for group in ExportLogsServiceRequest.FromString(message).resource_logs:
        service = service_name(group.resource)
        if not service:
            continue
        for scope in group.scope_logs:
            for record in scope.log_records:
                time_ns = record.time_unix_nano or record.observed_time_unix_nano
                totals.add(service, "loglines", time_ns, 1.0)
                if is_error(record.severity_number, record.body.string_value):
                    totals.add(service, "logerrors", time_ns, 1.0)


def is_error(severity: int, text: str) -> bool:
    return severity >= SEVERITY_ERROR if severity else bool(ERROR_TEXT.search(text))
