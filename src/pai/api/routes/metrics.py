"""Prometheus metrics: the request/latency/goal collectors and the ``/metrics`` scrape endpoint."""

from fastapi import APIRouter, Response
from prometheus_client import REGISTRY, Counter, Histogram, generate_latest

router = APIRouter()

REQUEST_COUNT = Counter("pai_requests_total", "Total requests", ["method", "endpoint"])
REQUEST_LATENCY = Histogram("pai_request_latency_seconds", "Request latency", ["method", "endpoint"])
GOAL_PROCESSING_TIME = Histogram("pai_goal_seconds", "Time to process a goal")
PLUGIN_EXECUTION_TIME = Histogram("pai_plugin_seconds", "Plugin execution time", ["plugin"])


@router.get("/metrics")
async def metrics() -> Response:
    return Response(content=generate_latest(REGISTRY), media_type="text/plain")
