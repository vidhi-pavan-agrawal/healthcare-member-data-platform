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
    import sys
    import traceback

    from app.db import SessionLocal
    from app.ingest.pipeline import ingest_members_page, ingest_claims_file

    try:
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
    except Exception:
        # Printed directly to stdout (rather than relying on the structured
        # logger) so the traceback reliably reaches Render's log stream even
        # if structlog/logging configuration doesn't propagate exceptions
        # raised on this background worker thread.
        print(f"run_ingest_job failed: tenant={tenant_id} kind={kind} file={file_name}", file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        raise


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


def start_in_process_worker_thread() -> None:
    """Runs an RQ SimpleWorker on a background daemon thread inside the API
    process itself. Used for the free-tier Render deployment, which does not
    offer a separate background-worker service type. SimpleWorker executes
    jobs in-process (no fork), which also sidesteps the macOS
    objc/fork-safety crash seen with the default forking Worker during local
    dev. A dedicated `python -m app.worker.run_worker` process (used by
    docker-compose's `worker` service) is preferred whenever a real worker
    dyno/service is available, since it isolates ingestion crashes from the
    request-serving process."""
    import threading

    from rq import SimpleWorker
    from rq.timeouts import TimerDeathPenalty

    def _run() -> None:
        worker = SimpleWorker([get_queue()], connection=get_redis())
        # SimpleWorker normally installs SIGINT/SIGTERM handlers, which only
        # works on the main thread; running on a background thread requires
        # skipping that step (the parent uvicorn process still handles
        # shutdown signals normally).
        worker._install_signal_handlers = lambda: None
        # SimpleWorker's default death_penalty_class (UnixSignalDeathPenalty)
        # enforces job_timeout via SIGALRM, which also only works on the
        # main thread. On a background thread this raised
        # "ValueError: signal only works in main thread of the main
        # interpreter" inside RQ's own perform_job(), before run_ingest_job()
        # was ever called -- causing every job to fail near-instantly with
        # no exc_info stored and no application-level log output, since the
        # failure happened entirely inside RQ internals. TimerDeathPenalty
        # enforces the same timeout using threading.Timer instead of
        # signals, which works correctly from any thread.
        worker.death_penalty_class = TimerDeathPenalty
        worker.work(with_scheduler=False)

    thread = threading.Thread(target=_run, name="rq-inprocess-worker", daemon=True)
    thread.start()
