from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
import sqlalchemy as sa
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.auth import require_admin_key
from app.db import get_db
from app.ingest.identity_merge import perform_identity_merge, scan_for_duplicates
from app.models import IngestionRun, RejectedRecord, Tenant, Member, Claim, DuplicateCandidate, IdentityMergeEvent

router = APIRouter(tags=["admin"])


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_page():
    # The HTML shell is unauthenticated (contains no data); it fetches data
    # client-side from the JSON endpoints below, which require x-admin-key.
    return _ADMIN_HTML


@router.get("/v1/admin/summary", dependencies=[Depends(require_admin_key)])
def admin_summary(db: Session = Depends(get_db)):
    return {
        "member_count": db.execute(
            select(func.count()).select_from(Member).where(Member.is_merged.is_(False))
        ).scalar_one(),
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
        "merged_member_count": db.execute(
            select(func.count()).select_from(Member).where(Member.is_merged.is_(True))
        ).scalar_one(),
        "pending_duplicate_review_count": db.execute(
            select(func.count()).select_from(DuplicateCandidate).where(DuplicateCandidate.status == "pending_review")
        ).scalar_one(),
    }


@router.get("/v1/admin/priority-breakdown", dependencies=[Depends(require_admin_key)])
def admin_priority_breakdown(db: Session = Depends(get_db)):
    """Counts of members needing priority outreach (contact-eligible, not
    deceased, with at least one open care gap -- same rule as
    GET /members/priority), grouped by category for the admin dashboard."""
    eligible = (
        select(Member)
        .where(
            Member.do_not_contact.is_(False),
            Member.deceased_date.is_(None),
            Member.is_merged.is_(False),
            func.array_length(Member.open_gaps, 1) > 0,
        )
        .subquery()
    )

    def _group_counts(column):
        key_expr = func.cast(func.coalesce(func.cast(eligible.c[column], sa.String), "unknown"), sa.String)
        stmt = (
            select(key_expr.label("key"), func.count().label("count"))
            .select_from(eligible)
            .group_by(key_expr)
            .order_by(func.count().desc())
        )
        return [{"category": row.key, "count": row.count} for row in db.execute(stmt)]

    total = db.execute(select(func.count()).select_from(eligible)).scalar_one()

    return {
        "total_priority_members": total,
        "by_risk_tier": _group_counts("risk_tier"),
        "by_care_manager": _group_counts("care_manager"),
        "by_preferred_language": _group_counts("preferred_language"),
        "by_tenant": [
            {"category": row.slug, "count": row.count}
            for row in db.execute(
                select(Tenant.slug.label("slug"), func.count().label("count"))
                .select_from(eligible)
                .join(Tenant, Tenant.id == eligible.c.tenant_id)
                .group_by(Tenant.slug)
                .order_by(func.count().desc())
            )
        ],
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


def _member_summary(m: Member | None) -> dict | None:
    if m is None:
        return None
    return {
        "member_key": m.member_key,
        "first_name": m.first_name,
        "last_name": m.last_name,
        "sex": m.sex,
        "birth_year": m.birth_year,
        "phone": m.phone,
        "care_manager": m.care_manager,
        "last_contact_at": m.last_contact_at,
        "is_merged": m.is_merged,
        "merged_into_member_key": m.merged_into_member_key,
    }


@router.get("/v1/admin/duplicate-candidates", dependencies=[Depends(require_admin_key)])
def admin_list_duplicate_candidates(
    status: str = Query("pending_review"), limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)
):
    """Possible same-human pairs for an admin to review. Defaults to
    status=pending_review (Tier B, the actionable queue); pass
    status=auto_merged/merged_by_admin/rejected to inspect history."""
    stmt = (
        select(DuplicateCandidate, Tenant.slug.label("tenant_slug"))
        .join(Tenant, Tenant.id == DuplicateCandidate.tenant_id)
        .where(DuplicateCandidate.status == status)
        .order_by(DuplicateCandidate.created_at.desc())
        .limit(limit)
    )
    rows = db.execute(stmt).all()
    data = []
    for candidate, tenant_slug in rows:
        member_a = db.execute(
            select(Member).where(Member.tenant_id == candidate.tenant_id, Member.member_key == candidate.member_key_a)
        ).scalar_one_or_none()
        member_b = db.execute(
            select(Member).where(Member.tenant_id == candidate.tenant_id, Member.member_key == candidate.member_key_b)
        ).scalar_one_or_none()
        data.append(
            {
                "id": str(candidate.id),
                "tenant_slug": tenant_slug,
                "tier": candidate.tier,
                "status": candidate.status,
                "matched_fields": candidate.matched_fields,
                "reason": candidate.reason,
                "created_at": candidate.created_at,
                "decided_by": candidate.decided_by,
                "decided_at": candidate.decided_at,
                "member_a": _member_summary(member_a),
                "member_b": _member_summary(member_b),
            }
        )
    return {"data": data}


@router.post("/v1/admin/duplicate-candidates/{candidate_id}/merge", dependencies=[Depends(require_admin_key)])
def admin_merge_duplicate_candidate(candidate_id: uuid.UUID, db: Session = Depends(get_db)):
    """Admin confirms a Tier B (or re-confirms a Tier A) pair is the same
    human: performs the merge now, same mechanics as an auto-merge, with
    decided_by='admin' in the audit trail."""
    candidate = db.get(DuplicateCandidate, candidate_id)
    if candidate is None:
        raise HTTPException(status_code=404, detail="candidate_not_found")
    if candidate.status not in ("pending_review",):
        raise HTTPException(status_code=409, detail=f"candidate_already_{candidate.status}")

    member_a = db.execute(
        select(Member).where(Member.tenant_id == candidate.tenant_id, Member.member_key == candidate.member_key_a)
    ).scalar_one_or_none()
    member_b = db.execute(
        select(Member).where(Member.tenant_id == candidate.tenant_id, Member.member_key == candidate.member_key_b)
    ).scalar_one_or_none()
    if member_a is None or member_b is None or member_a.is_merged or member_b.is_merged:
        raise HTTPException(status_code=409, detail="member_no_longer_eligible")

    survivor = perform_identity_merge(
        db,
        candidate.tenant_id,
        member_a,
        member_b,
        tier=candidate.tier,
        matched_fields=candidate.matched_fields,
        reason=candidate.reason,
        decided_by="admin",
        duplicate_candidate_id=candidate.id,
    )
    candidate.status = "merged_by_admin"
    candidate.decided_by = "admin"
    candidate.decided_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": "merged", "survivor_member_key": survivor.member_key}


@router.post("/v1/admin/duplicate-candidates/{candidate_id}/reject", dependencies=[Depends(require_admin_key)])
def admin_reject_duplicate_candidate(candidate_id: uuid.UUID, db: Session = Depends(get_db)):
    """Admin confirms this pair is NOT the same human. Both records are
    left as-is; the pair is remembered as rejected so a future re-scan
    never re-surfaces it."""
    candidate = db.get(DuplicateCandidate, candidate_id)
    if candidate is None:
        raise HTTPException(status_code=404, detail="candidate_not_found")
    if candidate.status != "pending_review":
        raise HTTPException(status_code=409, detail=f"candidate_already_{candidate.status}")

    candidate.status = "rejected"
    candidate.decided_by = "admin"
    candidate.decided_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": "rejected"}


@router.get("/v1/admin/identity-merges", dependencies=[Depends(require_admin_key)])
def admin_identity_merges(
    limit: int = Query(50, ge=1, le=200),
    include_reversed: bool = Query(True),
    db: Session = Depends(get_db),
):
    """Full audit trail of person-level merges: which member_keys were
    combined, which fields matched, how confident, and who decided (and,
    if later undone via the /undo endpoint, when and by whom)."""
    stmt = select(IdentityMergeEvent, Tenant.slug.label("tenant_slug")).join(
        Tenant, Tenant.id == IdentityMergeEvent.tenant_id
    )
    if not include_reversed:
        stmt = stmt.where(IdentityMergeEvent.reversed_at.is_(None))
    stmt = stmt.order_by(IdentityMergeEvent.created_at.desc()).limit(limit)
    rows = db.execute(stmt).all()
    return {
        "data": [
            {
                "id": str(event.id),
                "tenant_slug": tenant_slug,
                "survivor_member_key": event.survivor_member_key,
                "merged_member_key": event.merged_member_key,
                "tier": event.tier,
                "matched_fields": event.matched_fields,
                "reason": event.reason,
                "decided_by": event.decided_by,
                "created_at": event.created_at,
                "reversed_at": event.reversed_at,
                "reversed_by": event.reversed_by,
            }
            for event, tenant_slug in rows
        ]
    }


@router.post("/v1/admin/identity-merges/{event_id}/undo", dependencies=[Depends(require_admin_key)])
def admin_undo_identity_merge(event_id: uuid.UUID, db: Session = Depends(get_db)):
    """'Demerge': an admin decides a merge (auto or admin-confirmed) was
    wrong. The merged-away member_key goes back to being its own
    independent golden record, and the pair is marked rejected so a future
    re-scan doesn't immediately re-merge it. Known limitation (see
    architecture.md): this does NOT roll back which field values were
    copied onto the survivor during the merge -- only the identity
    decision itself is reversed."""
    event = db.get(IdentityMergeEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="identity_merge_event_not_found")
    if event.reversed_at is not None:
        raise HTTPException(status_code=409, detail="already_reversed")

    loser = db.execute(
        select(Member).where(
            Member.tenant_id == event.tenant_id, Member.member_key == event.merged_member_key
        )
    ).scalar_one_or_none()
    if loser is None or not loser.is_merged:
        raise HTTPException(status_code=409, detail="member_not_in_merged_state")

    loser.is_merged = False
    loser.merged_into_member_key = None
    loser.merge_decided_at = None

    event.reversed_at = datetime.now(timezone.utc)
    event.reversed_by = "admin"

    if event.duplicate_candidate_id is not None:
        candidate = db.get(DuplicateCandidate, event.duplicate_candidate_id)
        if candidate is not None:
            candidate.status = "rejected"
            candidate.decided_by = "admin (demerge)"
            candidate.decided_at = datetime.now(timezone.utc)

    db.commit()
    return {"status": "reversed", "member_key": loser.member_key}


@router.post("/v1/admin/identity-resolution/run", dependencies=[Depends(require_admin_key)])
def admin_run_identity_resolution(tenant_slug: str | None = Query(default=None), db: Session = Depends(get_db)):
    """Retroactive full re-scan: finds and processes duplicate-human
    candidates across ALL current members for one tenant (or every tenant,
    if tenant_slug is omitted) -- not just ones touched by a recent ingest.
    Safe to run repeatedly (idempotent: already-decided pairs are never
    re-classified)."""
    if tenant_slug:
        tenants = db.execute(select(Tenant).where(Tenant.slug == tenant_slug)).scalars().all()
        if not tenants:
            raise HTTPException(status_code=404, detail="tenant_not_found")
    else:
        tenants = db.execute(select(Tenant)).scalars().all()

    totals = {"auto_merged": 0, "parked_for_review": 0, "ignored_pairs": 0}
    per_tenant = []
    for tenant in tenants:
        result = scan_for_duplicates(db, tenant.id, touched_member_keys=None)
        for k in totals:
            totals[k] += result[k]
        per_tenant.append({"tenant_slug": tenant.slug, **result})

    return {"totals": totals, "by_tenant": per_tenant}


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
