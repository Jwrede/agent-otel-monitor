"""OTLP/HTTP providers with their own resource, so one process can act as several agents."""

from __future__ import annotations

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def otlp_providers(endpoint: str, service_name: str, environment: str,
                   export_interval_s: float = 60.0, traces: bool = True):
    """Return (meter_provider, tracer_provider or None) exporting to an OTLP/HTTP endpoint."""
    resource = Resource.create({"service.name": service_name,
                                "deployment.environment.name": environment})
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics"),
        export_interval_millis=int(export_interval_s * 1000))
    meters = MeterProvider(resource=resource, metric_readers=[reader])
    tracer = None
    if traces:
        tracer = TracerProvider(resource=resource)
        tracer.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"), schedule_delay_millis=1000))
    return meters, tracer


def shutdown(meters, tracer) -> None:
    meters.force_flush()
    meters.shutdown()
    if tracer is not None:
        tracer.force_flush()
        tracer.shutdown()
