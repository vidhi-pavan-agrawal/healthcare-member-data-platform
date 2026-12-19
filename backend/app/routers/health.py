from __future__ import annotations

from fastapi import APIRouter, Response
from sqlalchemy import text
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST

from app.db import engine
from app.worker.queue import get_redis

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz():
    """Liveness: process is up. No external dependency checks, so a slow DB
    cannot make the container get killed by an orchestrator's liveness probe."""
    return {"status": "ok"}


@router.get("/readyz")
def readyz(response: Response):
    """Readiness: checks the dependencies actually needed to serve traffic."""
    checks = {"database": "down", "redis": "down"}
    ok = True
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        ok = False
    try:
        get_redis().ping()
        checks["redis"] = "ok"
    except Exception:
        ok = False
    if not ok:
        response.status_code = 503
    return {"status": "ok" if ok else "degraded", "checks": checks}


@router.get("/metrics")
def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
