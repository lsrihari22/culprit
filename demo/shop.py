"""A small shop of six services to try Culprit on, instrumented with the normal OpenTelemetry libraries.

python demo/shop.py                          start all services and some customers
curl -X POST localhost:8101/fault/slow       break one: slow, errors or cpu. "none" repairs it

web 8100 -> catalog 8101 -> stock 8105
         -> cart 8102
         -> checkout 8103 -> cart, payment 8104, stock
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import subprocess
import sys
import time

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICES = {
    "web": (8100, ["catalog", "cart", "checkout"]),
    "catalog": (8101, ["stock"]),
    "cart": (8102, []),
    "checkout": (8103, ["cart", "payment", "stock"]),
    "payment": (8104, []),
    "stock": (8105, []),
}
FAULTS = ("none", "slow", "errors", "cpu")
VISITS_PER_SECOND = 15


def set_up_telemetry(service: str) -> None:
    """Traces, metrics and logs go to the Collector at OTEL_EXPORTER_OTLP_ENDPOINT (default: localhost:4318)."""
    resource = Resource.create({"service.name": service})
    tracer = TracerProvider(resource=resource)
    tracer.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(), schedule_delay_millis=1000))
    trace.set_tracer_provider(tracer)
    reader = PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=5000)
    metrics.set_meter_provider(MeterProvider([reader], resource=resource))
    logs = LoggerProvider(resource=resource)
    logs.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(logs)
    logging.getLogger("shop").addHandler(LoggingHandler(logger_provider=logs))
    process = {"process.cpu.utilization": None, "process.memory.usage": None}
    SystemMetricsInstrumentor(config=process).instrument()
    HTTPXClientInstrumentor().instrument()


def create_service(name: str) -> FastAPI:
    log = logging.getLogger("shop")
    log.setLevel(logging.INFO)
    app = FastAPI()
    client = httpx.AsyncClient(timeout=5)
    state = {"fault": "none"}

    @app.get("/")
    async def handle() -> dict[str, str]:
        await asyncio.sleep(random.uniform(0.002, 0.006))
        fault = state["fault"]
        if fault == "slow":
            await asyncio.sleep(random.uniform(0.25, 0.35))
        elif fault == "cpu":
            end = time.perf_counter() + 0.04
            while time.perf_counter() < end:
                pass
        elif fault == "errors" and random.random() < 0.5:
            log.error("Could not read the settings of %s", name)
            raise HTTPException(500, "broken")
        for callee in SERVICES[name][1]:
            response = await client.get(f"http://127.0.0.1:{SERVICES[callee][0]}/")
            if response.is_error:
                log.error("%s answered with status %d", callee, response.status_code)
                raise HTTPException(502, f"{callee} failed")
        return {"service": name}

    @app.post("/fault/{kind}")
    async def set_fault(kind: str) -> dict[str, str]:
        if kind not in FAULTS:
            raise HTTPException(404, f"Choose one of {', '.join(FAULTS)}")
        state["fault"] = kind
        return {"service": name, "fault": kind}

    FastAPIInstrumentor.instrument_app(app, excluded_urls="fault", exclude_spans=["send", "receive"])
    return app


async def customers() -> None:
    async def visit(client: httpx.AsyncClient) -> None:
        with contextlib.suppress(httpx.HTTPError):  # a customer who gives up
            await client.get("http://127.0.0.1:8100/")

    running = set()
    async with httpx.AsyncClient(timeout=5) as client:
        while True:
            task = asyncio.create_task(visit(client))
            running.add(task)
            task.add_done_callback(running.discard)
            await asyncio.sleep(random.expovariate(VISITS_PER_SECOND))


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "customers":
        asyncio.run(customers())
    elif len(sys.argv) > 1:
        name = sys.argv[1]
        set_up_telemetry(name)
        host = os.environ.get("HOST", "127.0.0.1")
        uvicorn.run(create_service(name), host=host, port=SERVICES[name][0], log_level="error", access_log=False)
    else:
        children = [subprocess.Popen([sys.executable, __file__, name]) for name in (*SERVICES, "customers")]
        print("The shop is open. Break something: curl -X POST localhost:8105/fault/slow", flush=True)
        try:
            for child in children:
                child.wait()
        except KeyboardInterrupt:
            pass
        finally:
            for child in children:
                child.kill()


if __name__ == "__main__":
    main()
