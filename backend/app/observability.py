"""OpenTelemetry tracing that degrades to a no-op when the SDK isn't installed or is disabled.

Spans: agent.run > llm.complete / tool.call, plus FastAPI request spans when instrumented.
Export goes to an OTLP collector (Jaeger / Grafana Tempo in docker-compose).
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any

from app.config import get_settings

log = logging.getLogger("shippilot")
_tracer: Any = None


def setup_tracing(app: Any = None) -> None:
    global _tracer
    s = get_settings()
    if not s.otel_enabled:
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        log.warning("otel_enabled but opentelemetry packages missing; pip install '.[otel]'")
        return
    provider = TracerProvider(resource=Resource.create({"service.name": "shippilot-api"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=s.otel_endpoint, insecure=True)))
    trace.set_tracer_provider(provider)
    _tracer = trace.get_tracer("shippilot")
    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            FastAPIInstrumentor.instrument_app(app)
        except ImportError:
            pass


@contextmanager
def span(name: str, **attributes: Any):
    if _tracer is None:
        yield None
        return
    with _tracer.start_as_current_span(name) as sp:
        for k, v in attributes.items():
            sp.set_attribute(k, str(v))
        yield sp
