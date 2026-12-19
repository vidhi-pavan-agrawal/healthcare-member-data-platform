"""RQ-based background ingestion worker. Enqueuing is idempotent at the job
layer (stable job ID per tenant+file means a duplicate enqueue of the same
file dedupes before even reaching the DB-level idempotency in pipeline.py)."""

from __future__ import annotations

import os

from redis import Redis
from rq import Queue

from app.config import settings

_redis: Redis | None = None
_queue: Queue | None = None

QUEUE_NAME = "ingest"


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(settings.redis_url)
    return _redis


def get_queue() -> Queue:
    global _queue
    if _queue is None:
        _queue = Queue(QUEUE_NAME, connection=get_redis())
    return _queue


def resolve_data_file(file_name: str) -> str:
    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # .../backend
    base = settings.data_dir if os.path.isabs(settings.data_dir) else os.path.normpath(
        os.path.join(backend_dir, settings.data_dir)
    )
    return os.path.join(base, file_name)


def run_ingest_job(tenant_id: str, kind: str, file_name: str) -> dict:
    """The function executed by the RQ worker process. Imports are local to
    avoid pulling DB/engine setup into the API process's import graph at
    module load time more than necessary."""
    from app.db import SessionLocal
    from app.ingest.pipeline import ingest_members_page, ingest_claims_file

    path = resolve_data_file(file_name)
    with open(path, "r", encoding="utf-8") as fh:
        content = fh.read()

    db = SessionLocal()
    try:
        if kind == "members_page":
            result = ingest_members_page(db, tenant_id, file_name, content)
        else:
            result = ingest_claims_file(db, tenant_id, file_name, content)
        return {
            "skipped": result.skipped,
            "run_id": result.run_id,
            "accepted": result.accepted,
            "rejected": result.rejected,
            "total": result.total,
        }
    finally:
        db.close()


def enqueue_ingest_job(tenant_id: str, kind: str, file_name: str):
    q = get_queue()
    job_id = f"{tenant_id}:{kind}:{file_name}"
    # job_id based de-duplication: if a job with this id is already queued or
    # running, RQ raises; we treat that as "already in flight" and return the
    # existing job id rather than erroring the request.
    existing = q.fetch_job(job_id)
    if existing is not None and existing.get_status() in ("queued", "started", "deferred", "scheduled"):
        return existing
    return q.enqueue(
        run_ingest_job,
        tenant_id,
        kind,
        file_name,
        job_id=job_id,
        retry=None,
        job_timeout=600,
        result_ttl=3600,
        failure_ttl=86400,
    )
