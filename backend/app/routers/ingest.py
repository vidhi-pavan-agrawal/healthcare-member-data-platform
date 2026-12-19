from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth import get_tenant_context, TenantContext
from app.worker.queue import enqueue_ingest_job

router = APIRouter(prefix="/v1", tags=["ingest"])

_FILES = [
    ("members_page_1.json", "members_page"),
    ("members_page_2.json", "members_page"),
    ("members_page_3.json", "members_page"),
    ("recent_claims.json", "claims"),
]


@router.post("/ingest", status_code=202)
def trigger_ingest(tenant: TenantContext = Depends(get_tenant_context)):
    """(Re)runs ingestion of the bundled export files for the caller's
    tenant. Idempotent: already-completed files are skipped inside the
    pipeline. Returns immediately with queued job IDs; processing happens
    asynchronously on the RQ worker."""
    queued = []
    for file_name, kind in _FILES:
        job = enqueue_ingest_job(str(tenant.tenant_id), kind, file_name)
        queued.append({"file": file_name, "job_id": job.id})
    return {"queued": queued}
