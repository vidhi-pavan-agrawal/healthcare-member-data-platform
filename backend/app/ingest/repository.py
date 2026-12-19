"""Data-access helpers for the ingestion pipeline. All functions take an
explicit SQLAlchemy Session so callers control the transaction boundary."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.ingest.merge import GoldenMember
from app.models import (
    IngestionRun,
    SourceMember,
    Member,
    RejectedRecord,
    Claim,
    CareGapStatus,
    MergeAuditEvent,
)


def get_latest_run_by_hash(db: Session, tenant_id: uuid.UUID, source: str, file_sha256: str) -> Optional[IngestionRun]:
    stmt = (
        select(IngestionRun)
        .where(
            IngestionRun.tenant_id == tenant_id,
            IngestionRun.source == source,
            IngestionRun.file_sha256 == file_sha256,
        )
        .order_by(IngestionRun.created_at.desc())
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def create_ingestion_run(
    db: Session, tenant_id: uuid.UUID, source: str, file_name: str, file_sha256: str, total_records: int
) -> IngestionRun:
    run = IngestionRun(
        tenant_id=tenant_id,
        source=source,
        file_name=file_name,
        file_sha256=file_sha256,
        status="running",
        total_records=total_records,
        started_at=datetime.now(timezone.utc),
    )
    db.add(run)
    db.flush()
    return run


def update_ingestion_progress(
    db: Session, run_id: uuid.UUID, chunk_index: int, processed_delta: int, accepted_delta: int, rejected_delta: int
) -> None:
    run = db.get(IngestionRun, run_id)
    run.last_chunk_index = chunk_index
    run.processed_records += processed_delta
    run.accepted_records += accepted_delta
    run.rejected_records += rejected_delta
    run.updated_at = datetime.now(timezone.utc)


def complete_ingestion_run(db: Session, run_id: uuid.UUID) -> None:
    run = db.get(IngestionRun, run_id)
    run.status = "completed"
    run.completed_at = datetime.now(timezone.utc)


def fail_ingestion_run(db: Session, run_id: uuid.UUID, message: str) -> None:
    run = db.get(IngestionRun, run_id)
    run.status = "failed"
    run.error_message = message[:2000]


def upsert_source_member(
    db: Session,
    tenant_id: uuid.UUID,
    source: str,
    member_key: str,
    snapshot_date: str,
    raw: dict,
    run_id: uuid.UUID,
) -> None:
    stmt = pg_insert(SourceMember).values(
        tenant_id=tenant_id,
        source=source,
        member_key=member_key,
        snapshot_date=snapshot_date,
        raw=raw,
        ingestion_run_id=run_id,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="uq_source_members_tenant_source_key",
        set_={
            "snapshot_date": stmt.excluded.snapshot_date,
            "raw": stmt.excluded.raw,
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "updated_at": datetime.now(timezone.utc),
        },
        where=(SourceMember.snapshot_date <= stmt.excluded.snapshot_date),
    )
    db.execute(stmt)


def get_golden_member(db: Session, tenant_id: uuid.UUID, member_key: str) -> Optional[GoldenMember]:
    stmt = select(Member).where(Member.tenant_id == tenant_id, Member.member_key == member_key)
    row = db.execute(stmt).scalar_one_or_none()
    if row is None:
        return None
    fields = {
        "first_name": row.first_name,
        "last_name": row.last_name,
        "sex": row.sex,
        "birth_year": row.birth_year,
        "preferred_language": row.preferred_language,
        "phone": row.phone,
        "care_manager": row.care_manager,
        "risk_tier": row.risk_tier,
        "open_gaps": row.open_gaps or [],
        "last_contact_at": row.last_contact_at.isoformat() if row.last_contact_at else None,
        "last_contact_outcome": row.last_contact_outcome,
        "contact_phone_ok": row.contact_phone_ok,
        "contact_sms_ok": row.contact_sms_ok,
        "do_not_contact": row.do_not_contact,
        "deceased_date": row.deceased_date.isoformat() if row.deceased_date else None,
        "snapshot_date": row.snapshot_date.isoformat() if row.snapshot_date else None,
    }
    return GoldenMember(fields=fields, provenance=row.field_provenance or {})


def upsert_golden_member(db: Session, tenant_id: uuid.UUID, member_key: str, golden: GoldenMember) -> None:
    f = golden.fields
    stmt = pg_insert(Member).values(
        tenant_id=tenant_id,
        member_key=member_key,
        first_name=f.get("first_name"),
        last_name=f.get("last_name"),
        sex=f.get("sex"),
        birth_year=f.get("birth_year"),
        preferred_language=f.get("preferred_language"),
        phone=f.get("phone"),
        care_manager=f.get("care_manager"),
        risk_tier=f.get("risk_tier"),
        open_gaps=f.get("open_gaps") or [],
        last_contact_at=f.get("last_contact_at"),
        last_contact_outcome=f.get("last_contact_outcome"),
        contact_phone_ok=f.get("contact_phone_ok"),
        contact_sms_ok=f.get("contact_sms_ok"),
        do_not_contact=f.get("do_not_contact") or False,
        deceased_date=f.get("deceased_date"),
        snapshot_date=f.get("snapshot_date"),
        field_provenance=golden.provenance,
    )
    update_cols = {
        c: getattr(stmt.excluded, c)
        for c in (
            "first_name",
            "last_name",
            "sex",
            "birth_year",
            "preferred_language",
            "phone",
            "care_manager",
            "risk_tier",
            "open_gaps",
            "last_contact_at",
            "last_contact_outcome",
            "contact_phone_ok",
            "contact_sms_ok",
            "do_not_contact",
            "deceased_date",
            "snapshot_date",
            "field_provenance",
        )
    }
    update_cols["updated_at"] = datetime.now(timezone.utc)
    stmt = stmt.on_conflict_do_update(constraint="uq_members_tenant_key", set_=update_cols)
    db.execute(stmt)


def insert_rejected_record(
    db: Session,
    tenant_id: uuid.UUID,
    source: str,
    run_id: Optional[uuid.UUID],
    record_ref: str,
    error_code: str,
    reason: str,
    retryable: bool,
    raw: Any,
) -> None:
    db.add(
        RejectedRecord(
            tenant_id=tenant_id,
            source=source,
            ingestion_run_id=run_id,
            record_ref=record_ref,
            error_code=error_code,
            reason=reason[:4000],
            retryable=retryable,
            raw=raw if isinstance(raw, (dict, list)) else None,
        )
    )


def insert_merge_audit_events(
    db: Session,
    tenant_id: uuid.UUID,
    member_key: str,
    ingestion_run_id: Optional[uuid.UUID],
    events: list[dict[str, Any]],
) -> None:
    """Persists only the subset of merge decisions that actually changed a
    field's value -- idempotent re-ingestion of identical data should not
    grow this table on every replay."""
    for e in events:
        if e["previous_value"] == e["new_value"]:
            continue
        db.add(
            MergeAuditEvent(
                tenant_id=tenant_id,
                member_key=member_key,
                ingestion_run_id=ingestion_run_id,
                source=e["source"],
                field_name=e["field_name"],
                event_time=e["event_time"],
                previous_value=e["previous_value"],
                new_value=e["new_value"],
                applied=e["applied"],
                reason=e["reason"],
            )
        )


def upsert_claim(db: Session, tenant_id: uuid.UUID, claim, run_id: uuid.UUID) -> Optional[uuid.UUID]:
    stmt = (
        pg_insert(Claim)
        .values(
            tenant_id=tenant_id,
            member_key=claim.member_key,
            code=claim.code,
            service_date=claim.service_date,
            received_date=claim.received_date,
            note=claim.note,
            ingestion_run_id=run_id,
        )
        .on_conflict_do_nothing(constraint="uq_claims_natural_key")
        .returning(Claim.id)
    )
    result = db.execute(stmt).scalar_one_or_none()
    return result


def member_has_open_gap(db: Session, tenant_id: uuid.UUID, member_key: str, code: str) -> bool:
    stmt = select(Member.id).where(
        Member.tenant_id == tenant_id,
        Member.member_key == member_key,
    )
    row = db.execute(stmt).scalar_one_or_none()
    if row is None:
        return False
    member = db.get(Member, row)
    return code in (member.open_gaps or [])


def upsert_care_gap_status(
    db: Session, tenant_id: uuid.UUID, member_key: str, code: str, status: str, evidence_claim_id: Optional[uuid.UUID]
) -> None:
    stmt = pg_insert(CareGapStatus).values(
        tenant_id=tenant_id,
        member_key=member_key,
        code=code,
        status=status,
        evidence_claim_id=evidence_claim_id,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["tenant_id", "member_key", "code"],
        set_={
            "status": stmt.excluded.status,
            "evidence_claim_id": stmt.excluded.evidence_claim_id,
            "updated_at": datetime.now(timezone.utc),
        },
    )
    db.execute(stmt)
