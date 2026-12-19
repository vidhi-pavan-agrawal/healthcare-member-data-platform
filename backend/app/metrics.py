from __future__ import annotations

import time

from prometheus_client import Counter, Histogram
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

# Labeled only by method/route-template/status — never by path params (which
# could carry a member_key) or any request/response body content.
REQUEST_COUNT = Counter(
    "http_requests_total", "Total HTTP requests", ["method", "route", "status"]
)
REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds", "HTTP request duration in seconds", ["method", "route"]
)


class PrometheusMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        duration = time.perf_counter() - start
        route = request.scope.get("route")
        route_path = route.path if route else request.url.path
        REQUEST_COUNT.labels(method=request.method, route=route_path, status=str(response.status_code)).inc()
        REQUEST_LATENCY.labels(method=request.method, route=route_path).observe(duration)
        return response
