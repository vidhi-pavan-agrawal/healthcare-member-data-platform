from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session

from app.auth import get_tenant_context, TenantContext
from app.db import get_db
from app.logging_conf import get_logger
from app.models import Member, CareGapStatus, OutreachOutcome, MergeAuditEvent

router = APIRouter(prefix="/v1", tags=["members"])
logger = get_logger("api.members")


def _member_response(m: Member, derived_gaps: Optional[list] = None) -> dict:
    return {
        "member_key": m.member_key,
        "first_name": m.first_name,
        "last_name": m.last_name,
        "sex": m.sex,
        "birth_year": m.birth_year,
        "preferred_language": m.preferred_language,
        "phone": m.phone,
        "care_manager": m.care_manager,
        "risk_tier": m.risk_tier,
        "open_gaps": m.open_gaps,
        "last_contact_at": m.last_contact_at,
        "last_contact_outcome": m.last_contact_outcome,
        "consent": {
            "phone_ok": m.contact_phone_ok,
            "sms_ok": m.contact_sms_ok,
            "do_not_contact": m.do_not_contact,
        },
        "deceased_date": m.deceased_date,
        "snapshot_date": m.snapshot_date,
        "field_provenance": m.field_provenance,
        "updated_at": m.updated_at,
        **({"derived_care_gaps": derived_gaps} if derived_gaps is not None else {}),
    }


def _is_contact_eligible(m: Member) -> bool:
    return not m.do_not_contact and not m.deceased_date


def _resolve_member(db: Session, tenant_id, member_key: str) -> tuple[Optional[Member], bool]:
    """Looks up a member_key and follows merged_into_member_key if this key
    was merged away by identity resolution (see app/ingest/identity.py).
    Old member_keys are never deleted, so a stale link from before a merge
    (e.g. a care manager's bookmarked URL) keeps resolving to the current
    golden record instead of 404ing. Returns (member_or_none, was_redirected)."""
    member = db.execute(
        select(Member).where(Member.tenant_id == tenant_id, Member.member_key == member_key)
    ).scalar_one_or_none()
    if member is None:
        return None, False
    redirected = False
    hops = 0
    while member.is_merged and member.merged_into_member_key and hops < 5:
        next_member = db.execute(
            select(Member).where(Member.tenant_id == tenant_id, Member.member_key == member.merged_into_member_key)
        ).scalar_one_or_none()
        if next_member is None:
            break
        member = next_member
        redirected = True
        hops += 1
    return member, redirected


@router.get("/members/priority")
def list_priority_members(
    limit: int = Query(50, ge=1, le=200),
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Prioritized worklist: highest risk tier and most open gaps first,
    restricted to contact-eligible members (not opted out, not deceased) per
    the consent rules documented in metadata.json."""
    stmt = (
        select(Member)
        .where(
            Member.tenant_id == tenant.tenant_id,
            Member.is_merged.is_(False),
            Member.do_not_contact.is_(False),
            Member.deceased_date.is_(None),
            func.array_length(Member.open_gaps, 1) > 0,
        )
        .order_by(Member.risk_tier.desc(), func.array_length(Member.open_gaps, 1).desc(), Member.updated_at.asc())
        .limit(limit)
    )
    rows = db.execute(stmt).scalars().all()
    return {"data": [_member_response(m) for m in rows]}


@router.get("/members")
def search_members(
    care_manager: Optional[str] = None,
    q: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    conditions = [Member.tenant_id == tenant.tenant_id, Member.is_merged.is_(False)]
    if care_manager:
        conditions.append(Member.care_manager == care_manager)
    if q:
        like = f"%{q.lower()}%"
        conditions.append(or_(func.lower(Member.first_name).like(like), func.lower(Member.last_name).like(like)))

    base_stmt = select(Member).where(*conditions)
    total = db.execute(select(func.count()).select_from(base_stmt.subquery())).scalar_one()
    rows = (
        db.execute(
            base_stmt.order_by(Member.last_name, Member.first_name).limit(page_size).offset((page - 1) * page_size)
        )
        .scalars()
        .all()
    )
    return {"data": [_member_response(m) for m in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/members/{member_key}")
def get_member(member_key: str, tenant: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    member, redirected = _resolve_member(db, tenant.tenant_id, member_key)
    if member is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    gaps = db.execute(
        select(CareGapStatus.code, CareGapStatus.status, CareGapStatus.updated_at).where(
            CareGapStatus.tenant_id == tenant.tenant_id, CareGapStatus.member_key == member.member_key
        )
    ).all()
    derived = [{"code": g.code, "status": g.status, "updated_at": g.updated_at} for g in gaps]
    response = _member_response(member, derived_gaps=derived)
    if redirected:
        # This member_key was merged into another golden record by identity
        # resolution (same human, different source member_key). We still
        # serve the current record rather than 404ing, and say so.
        response["redirected_from"] = member_key
        response["note"] = f"{member_key} was merged into {member.member_key} as the same person; showing the current golden record."
    return response


@router.get("/members/{member_key}/merge-history")
def get_member_merge_history(
    member_key: str,
    limit: int = Query(200, ge=1, le=500),
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Audit trail of golden-record merges for this member: for each field
    that was actually changed by an ingestion run, which source supplied it,
    what event_time it carried, and why it won (or lost) against the value
    already on record. Only rows where the value actually changed are
    persisted (see repository.insert_merge_audit_events)."""
    exists = db.execute(
        select(Member.id).where(Member.tenant_id == tenant.tenant_id, Member.member_key == member_key)
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    stmt = (
        select(MergeAuditEvent)
        .where(MergeAuditEvent.tenant_id == tenant.tenant_id, MergeAuditEvent.member_key == member_key)
        .order_by(MergeAuditEvent.created_at.desc())
        .limit(limit)
    )
    rows = db.execute(stmt).scalars().all()
    return {
        "data": [
            {
                "field_name": r.field_name,
                "source": r.source,
                "event_time": r.event_time,
                "previous_value": r.previous_value,
                "new_value": r.new_value,
                "applied": r.applied,
                "reason": r.reason,
                "ingestion_run_id": str(r.ingestion_run_id) if r.ingestion_run_id else None,
                "created_at": r.created_at,
            }
            for r in rows
        ]
    }


class OutcomeIn(BaseModel):
    outcome: str
    channel: Optional[str] = None
    note: Optional[str] = None
    actor: Optional[str] = None
    occurred_at: Optional[datetime] = None


@router.post("/members/{member_key}/outcomes", status_code=201)
def post_outcome(
    member_key: str,
    body: OutcomeIn,
    tenant: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    member, redirected = _resolve_member(db, tenant.tenant_id, member_key)
    if member is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    if not _is_contact_eligible(member):
        # Consent/deceased enforcement per metadata.json: opted-out or
        # deceased members must not be contacted, so we refuse to persist an
        # outcome that implies contact happened.
        reason = (
            "Member is recorded as deceased; outreach is not permitted."
            if member.deceased_date
            else "Member has opted out of contact (do_not_contact); outreach is not permitted."
        )
        raise HTTPException(status_code=409, detail={"error": "contact_not_permitted", "message": reason})

    occurred_at = body.occurred_at or datetime.now(timezone.utc)
    record = OutreachOutcome(
        tenant_id=tenant.tenant_id,
        member_key=member.member_key,
        outcome=body.outcome,
        channel=body.channel,
        note=body.note,
        actor=body.actor,
        occurred_at=occurred_at,
    )
    db.add(record)
    member.last_contact_at = occurred_at
    member.last_contact_outcome = body.outcome
    db.commit()
    db.refresh(record)
    logger.info("outreach_outcome_recorded", tenant_id=str(tenant.tenant_id), outcome_id=str(record.id))
    response = {"id": str(record.id), "occurred_at": record.occurred_at, "member_key": member.member_key}
    if redirected:
        response["note"] = f"{member_key} was merged into {member.member_key}; outcome recorded against the current golden record."
    return response
