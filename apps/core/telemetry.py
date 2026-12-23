"""OpenTelemetry setup. Call setup_telemetry() once per worker process (gunicorn post_fork / celery)."""

from __future__ import annotations

import logging

from django.conf import settings

logger = logging.getLogger(__name__)
_done = False


def setup_telemetry() -> bool:
    global _done
    if _done or not settings.OTEL_ENABLED:
        return False
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.celery import CeleryInstrumentor
    from opentelemetry.instrumentation.django import DjangoInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {"service.name": settings.SERVICE_NAME, "service.version": settings.APP_VERSION, "deployment.environment": settings.ENVIRONMENT}
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))  # endpoint/headers via OTEL_EXPORTER_OTLP_*
    trace.set_tracer_provider(provider)
    DjangoInstrumentor().instrument()
    PsycopgInstrumentor().instrument()
    RedisInstrumentor().instrument()
    CeleryInstrumentor().instrument()
    _done = True
    logger.info("opentelemetry enabled")
    return True
