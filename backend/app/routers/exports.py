from __future__ import annotations

import hashlib
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_tenant_context, TenantContext
from app.db import get_db
from app.exports import lumenfield
from app.logging_conf import get_logger
from app.models import ExportRecipient, ExportRun

router = APIRouter(prefix="/v1/exports", tags=["exports"])
logger = get_logger("api.exports")


def _manifest(run: ExportRun) -> dict:
    return {
        "run_id": str(run.id),
        "kind": run.kind,
        "batch_id": run.batch_id,
        "format": run.file_format,
        "dry_run": run.dry_run,
        "suppress_days": run.suppress_days,
        "members_considered": run.members_considered,
        "rows_exported": run.rows_exported,
        "excluded_counts": run.excluded_counts,
        "file_sha256": run.file_sha256,
        "created_at": run.created_at,
    }


@router.post("/lumenfield-sms")
def export_lumenfield_sms(
    batch_id: str = Query(
        ...,
        description="Required, chosen by a person. Same batch_id = same batch: re-running it regenerates the file "
        "(Lumenfield replaces that batch) and never re-suppresses its own recipients. A new id starts a new batch.",
    ),
    fmt: Literal["csv", "json"] = Query("csv", alias="format"),
    suppress_days: int = Query(7, ge=0, le=60, description="Skip members contacted/exported in the last N days; 0 disables."),
    dry_run: bool = Query(False, description="Return counts only: no file, nothing recorded as sent."),
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Bulk SMS file for Lumenfield Health, built from golden records.

    Always requires the tenant Bearer key (not covered by the admin demo-mode
    bypass) because the file contains phone numbers. Opted-out, deceased and
    unclear-consent members, and members with no open CBP/GSD/BCS-E gap are excluded; only client_ref, mobile_e164,
    language, template_code and batch_id are emitted."""
    batch = batch_id
    if not lumenfield.BATCH_ID_RE.match(batch):
        raise HTTPException(status_code=422, detail="invalid_batch_id")

    # Own read-only REPEATABLE READ transaction: a consistent snapshot that
    # takes no row locks, so ingestion writes and member lookups proceed
    # normally while the file is built.
    snap = Session(bind=db.get_bind())
    try:
        snap.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
        result = lumenfield.build_rows(snap, tenant.tenant_id, batch, suppress_days)
    finally:
        snap.rollback()
        snap.close()

    body = lumenfield.render(result.rows, fmt) if not dry_run else b""
    run = ExportRun(
        tenant_id=tenant.tenant_id,
        kind=lumenfield.KIND,
        batch_id=batch,
        file_format=fmt,
        dry_run=dry_run,
        suppress_days=suppress_days,
        members_considered=result.members_considered,
        rows_exported=0 if dry_run else len(result.rows),
        excluded_counts=result.excluded,
        file_sha256=None if dry_run else hashlib.sha256(body).hexdigest(),
    )
    db.add(run)
    db.flush()
    if not dry_run:
        db.add_all(
            ExportRecipient(export_run_id=run.id, tenant_id=tenant.tenant_id, member_key=mk, client_ref=ref)
            for mk, ref in result.recipients
        )
    db.commit()
    db.refresh(run)

    logger.info(
        "lumenfield_export",
        run_id=str(run.id),
        batch_id=batch,
        dry_run=dry_run,
        considered=run.members_considered,
        exported=run.rows_exported,
        excluded=run.excluded_counts,
    )

    if dry_run:
        return JSONResponse(jsonable_encoder(_manifest(run) | {"would_export": len(result.rows)}), headers={"Cache-Control": "no-store"})
    media = "text/csv; charset=utf-8" if fmt == "csv" else "application/json"
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="lumenfield_sms_{batch}.{fmt}"',
            "Cache-Control": "no-store",
            "X-Export-Run-Id": str(run.id),
            "X-Export-Batch-Id": batch,
            "X-Export-Row-Count": str(run.rows_exported),
        },
    )


@router.get("")
def list_exports(
    limit: int = Query(20, ge=1, le=100),
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    runs = db.execute(
        select(ExportRun)
        .where(ExportRun.tenant_id == tenant.tenant_id)
        .order_by(ExportRun.created_at.desc())
        .limit(limit)
    ).scalars()
    return {"data": [_manifest(r) for r in runs]}


@router.get("/lookup/{client_ref}")
def lookup_client_ref(
    client_ref: str,
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Maps a vendor-side client_ref (e.g. on a STOP reply) back to a member_key and the batches it was sent in."""
    if not re.fullmatch(r"m_[0-9a-f]{24}", client_ref):
        raise HTTPException(status_code=404, detail="client_ref_not_found")
    rows = db.execute(
        select(ExportRecipient.member_key, ExportRun.batch_id, ExportRun.id, ExportRun.created_at)
        .join(ExportRun, ExportRun.id == ExportRecipient.export_run_id)
        .where(ExportRecipient.tenant_id == tenant.tenant_id, ExportRecipient.client_ref == client_ref)
        .order_by(ExportRun.created_at.desc())
    ).all()
    if not rows:
        raise HTTPException(status_code=404, detail="client_ref_not_found")
    return {
        "client_ref": client_ref,
        "member_key": rows[0].member_key,
        "batches": [{"batch_id": r.batch_id, "run_id": str(r.id), "exported_at": r.created_at} for r in rows],
    }
