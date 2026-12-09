# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from opentelemetry.logs import SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import (
    InMemoryLogRecordExporter,
    SimpleLogRecordProcessor,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Histogram, InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import SpanKind


@pytest.fixture
def tracing() -> Iterator[tuple[TracerProvider, InMemorySpanExporter]]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    try:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        yield provider, exporter
    finally:
        provider.shutdown()


@pytest.fixture
def metrics() -> Iterator[tuple[MeterProvider, InMemoryMetricReader]]:
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    try:
        yield provider, reader
    finally:
        provider.shutdown()


@pytest.fixture
def logs() -> Iterator[tuple[LoggerProvider, InMemoryLogRecordExporter]]:
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    try:
        provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
        yield provider, exporter
    finally:
        provider.shutdown()


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_fastapi_native_telemetry(
    anyio_backend: str,
    tracing: tuple[TracerProvider, InMemorySpanExporter],
    metrics: tuple[MeterProvider, InMemoryMetricReader],
    logs: tuple[LoggerProvider, InMemoryLogRecordExporter],
) -> None:
    tracer_provider, span_exporter = tracing
    meter_provider, metric_reader = metrics
    logger_provider, log_exporter = logs
    app = FastAPI(
        telemetry={
            "auto_configure": False,
            "tracer_provider": tracer_provider,
            "meter_provider": meter_provider,
            "logger_provider": logger_provider,
        }
    )

    @app.get("/items/{item_id}")
    async def read_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.get("/items/invalid")

    assert response.status_code == 422

    (span,) = (span for span in span_exporter.get_finished_spans() if span.kind == SpanKind.SERVER)
    assert span.attributes is not None
    assert span.attributes["http.route"] == "/items/{item_id}"
    assert span.attributes["http.response.status_code"] == 422

    metrics_data = metric_reader.get_metrics_data()
    assert metrics_data is not None
    (duration,) = (
        metric
        for resource_metrics in metrics_data.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
        if metric.name == "http.server.request.duration"
    )
    assert isinstance(duration.data, Histogram)
    (point,) = duration.data.data_points
    assert point.count == 1
    assert point.attributes["http.response.status_code"] == 422

    (log,) = log_exporter.get_finished_logs()
    assert log.log_record.severity_number == SeverityNumber.WARN
    assert span.context is not None
    assert log.log_record.trace_id == span.context.trace_id
