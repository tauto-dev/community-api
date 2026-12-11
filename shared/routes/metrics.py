"""
Prometheus metrics scrape endpoint.

Mounts the prometheus_client ASGI app at GET /metrics so that any
Prometheus-compatible scraper (Prometheus, Grafana Agent, VictoriaMetrics…)
can pull metrics from this service.

All metrics recorded via the OpenTelemetry MeterProvider (PrometheusMetricReader)
as well as any direct prometheus_client instruments are exposed here.
"""

from fastapi import APIRouter
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest

router = APIRouter(tags=["telemetry"])


# Kept out of the OpenAPI spec: it is an ops endpoint for scrapers, not part of
# the API contract, and it only exists when METRICS_ENABLED is set — including
# it made the spec (and its committed snapshot) depend on the local dev.env.
@router.get(
    "/metrics",
    include_in_schema=False,
    response_class=Response,
    summary="Prometheus metrics scrape endpoint",
    description=(
        "Exposes OpenTelemetry metrics in Prometheus text exposition format. "
        "Intended to be scraped by Prometheus or a compatible metrics collector."
    ),
)
async def metrics() -> Response:
    data = generate_latest(REGISTRY)
    return Response(content=data, media_type=CONTENT_TYPE_LATEST)
