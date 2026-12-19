from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.auth import require_admin_key
from app.db import get_db
from app.models import IngestionRun, RejectedRecord, Tenant, Member, Claim

router = APIRouter(tags=["admin"])


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_page():
    # The HTML shell is unauthenticated (contains no data); it fetches data
    # client-side from the JSON endpoints below, which require x-admin-key.
    return _ADMIN_HTML


@router.get("/v1/admin/summary", dependencies=[Depends(require_admin_key)])
def admin_summary(db: Session = Depends(get_db)):
    return {
        "member_count": db.execute(select(func.count()).select_from(Member)).scalar_one(),
        "claim_count": db.execute(select(func.count()).select_from(Claim)).scalar_one(),
        "open_rejected_count": db.execute(
            select(func.count()).select_from(RejectedRecord).where(RejectedRecord.review_status == "open")
        ).scalar_one(),
        "completed_runs": db.execute(
            select(func.count()).select_from(IngestionRun).where(IngestionRun.status == "completed")
        ).scalar_one(),
        "failed_runs": db.execute(
            select(func.count()).select_from(IngestionRun).where(IngestionRun.status == "failed")
        ).scalar_one(),
    }


@router.get("/v1/admin/ingestion-runs", dependencies=[Depends(require_admin_key)])
def admin_ingestion_runs(db: Session = Depends(get_db)):
    stmt = (
        select(
            IngestionRun.id,
            Tenant.slug.label("tenant_slug"),
            IngestionRun.source,
            IngestionRun.file_name,
            IngestionRun.status,
            IngestionRun.total_records,
            IngestionRun.accepted_records,
            IngestionRun.rejected_records,
            IngestionRun.started_at,
            IngestionRun.completed_at,
            IngestionRun.error_message,
        )
        .join(Tenant, Tenant.id == IngestionRun.tenant_id)
        .order_by(IngestionRun.created_at.desc())
        .limit(50)
    )
    rows = db.execute(stmt).mappings().all()
    return {"data": [dict(r) for r in rows]}


@router.get("/v1/admin/rejected-records", dependencies=[Depends(require_admin_key)])
def admin_rejected_records(limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    stmt = (
        select(
            RejectedRecord.id,
            Tenant.slug.label("tenant_slug"),
            RejectedRecord.source,
            RejectedRecord.record_ref,
            RejectedRecord.error_code,
            RejectedRecord.reason,
            RejectedRecord.retryable,
            RejectedRecord.review_status,
            RejectedRecord.created_at,
        )
        .join(Tenant, Tenant.id == RejectedRecord.tenant_id)
        .order_by(RejectedRecord.created_at.desc())
        .limit(limit)
    )
    rows = db.execute(stmt).mappings().all()
    return {"data": [dict(r) for r in rows]}


_ADMIN_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Coastal Bend MDM — Admin Status</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 2rem; color: #1a1a1a; }
    h1 { font-size: 1.4rem; }
    table { border-collapse: collapse; width: 100%; margin-bottom: 2rem; }
    th, td { border: 1px solid #ddd; padding: 6px 10px; font-size: 0.85rem; text-align: left; }
    th { background: #f4f4f4; }
    .pill { padding: 2px 8px; border-radius: 10px; font-size: 0.75rem; color: white; }
    .completed { background: #2e7d32; }
    .failed { background: #c62828; }
    .running, .pending { background: #ef6c00; }
    #summary span { display: inline-block; margin-right: 1.5rem; font-weight: 600; }
  </style>
</head>
<body>
  <h1>Coastal Bend MDM — Admin Status</h1>
  <div id="summary">Loading…</div>
  <h2>Ingestion runs</h2>
  <table id="runs"><thead><tr>
    <th>Tenant</th><th>Source</th><th>File</th><th>Status</th><th>Total</th><th>Accepted</th><th>Rejected</th><th>Completed</th>
  </tr></thead><tbody></tbody></table>
  <h2>Rejected records</h2>
  <table id="rejected"><thead><tr>
    <th>Tenant</th><th>Source</th><th>Record ref</th><th>Error code</th><th>Reason</th><th>Review status</th>
  </tr></thead><tbody></tbody></table>
  <script>
    const key = prompt('Admin key');
    async function load(path) {
      const res = await fetch(path, { headers: { 'x-admin-key': key } });
      return res.json();
    }
    (async () => {
      const summary = await load('/v1/admin/summary');
      document.getElementById('summary').innerHTML =
        '<span>Members: ' + summary.member_count + '</span>' +
        '<span>Claims: ' + summary.claim_count + '</span>' +
        '<span>Open rejected: ' + summary.open_rejected_count + '</span>' +
        '<span>Completed runs: ' + summary.completed_runs + '</span>' +
        '<span>Failed runs: ' + summary.failed_runs + '</span>';

      const runs = (await load('/v1/admin/ingestion-runs')).data;
      document.querySelector('#runs tbody').innerHTML = runs.map(r =>
        '<tr><td>' + r.tenant_slug + '</td><td>' + r.source + '</td><td>' + r.file_name + '</td>' +
        '<td><span class="pill ' + r.status + '">' + r.status + '</span></td>' +
        '<td>' + r.total_records + '</td><td>' + r.accepted_records + '</td><td>' + r.rejected_records + '</td>' +
        '<td>' + (r.completed_at ?? '') + '</td></tr>'
      ).join('');

      const rejected = (await load('/v1/admin/rejected-records')).data;
      document.querySelector('#rejected tbody').innerHTML = rejected.map(r =>
        '<tr><td>' + r.tenant_slug + '</td><td>' + r.source + '</td><td>' + r.record_ref + '</td>' +
        '<td>' + r.error_code + '</td><td>' + r.reason + '</td><td>' + r.review_status + '</td></tr>'
      ).join('');
    })();
  </script>
</body>
</html>"""
