import uuid
from datetime import datetime, date
from typing import Any

from sqlalchemy import (
    String,
    Integer,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    CheckConstraint,
    Index,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def uuid_pk():
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[uuid.UUID] = uuid_pk()
    slug: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    api_keys: Mapped[list["ApiKey"]] = relationship(back_populates="tenant")


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    key_hash: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    label: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tenant: Mapped["Tenant"] = relationship(back_populates="api_keys")

    __table_args__ = (Index("idx_api_keys_tenant", "tenant_id"),)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    file_name: Mapped[str] = mapped_column(String, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    total_records: Mapped[int] = mapped_column(Integer, default=0)
    processed_records: Mapped[int] = mapped_column(Integer, default=0)
    accepted_records: Mapped[int] = mapped_column(Integer, default=0)
    rejected_records: Mapped[int] = mapped_column(Integer, default=0)
    last_chunk_index: Mapped[int] = mapped_column(Integer, default=-1)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("status IN ('pending','running','completed','failed')", name="ck_ingestion_runs_status"),
        Index("idx_ingestion_runs_tenant", "tenant_id", "created_at"),
    )


class SourceMember(Base):
    __tablename__ = "source_members"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    member_key: Mapped[str] = mapped_column(String, nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "source", "member_key", name="uq_source_members_tenant_source_key"),
        Index("idx_source_members_tenant_key", "tenant_id", "member_key"),
    )


class Member(Base):
    """The golden record. member_key is already a stable per-person identity
    from this single source (verified: zero duplicate member_key across the
    three export pages), so Member maps 1:1 to SourceMember today. Per-field
    provenance is still tracked so a second source can be merged later
    without a redesign."""

    __tablename__ = "members"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    member_key: Mapped[str] = mapped_column(String, nullable=False)
    first_name: Mapped[str | None] = mapped_column(String, nullable=True)
    last_name: Mapped[str | None] = mapped_column(String, nullable=True)
    sex: Mapped[str | None] = mapped_column(String, nullable=True)
    birth_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(String, nullable=True)
    phone: Mapped[str | None] = mapped_column(String, nullable=True)
    care_manager: Mapped[str | None] = mapped_column(String, nullable=True)
    risk_tier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    open_gaps: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_contact_outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    contact_phone_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    contact_sms_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    deceased_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    field_provenance: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Identity resolution: member_key is a per-source identity, not
    # necessarily a per-person one (confirmed real cases: "Cliff"/"Clifford"
    # Castellano, "Mike"/"Michael" Montalvo -- same human, two member_keys).
    # A merged-away row is never deleted (old member_key lookups must keep
    # working); it is flagged so counts/listings treat it as one human, not
    # two. See app/ingest/identity.py and identity_merge.py.
    is_merged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    merged_into_member_key: Mapped[str | None] = mapped_column(String, nullable=True)
    merge_decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "member_key", name="uq_members_tenant_key"),
        Index("idx_members_tenant_care_manager", "tenant_id", "care_manager"),
        Index("idx_members_tenant_risk", "tenant_id", "risk_tier"),
        Index("idx_members_priority", "tenant_id", "do_not_contact", "deceased_date", "risk_tier"),
        Index("idx_members_is_merged", "tenant_id", "is_merged"),
    )


class Claim(Base):
    """Logical claim identity. This feed has no explicit claim ID or
    correction/reversal reference (verified against the actual
    recent_claims.json), so the natural key below is the documented,
    contract-supported dedup rule."""

    __tablename__ = "claims"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    member_key: Mapped[str] = mapped_column(String, nullable=False)
    code: Mapped[str] = mapped_column(String, nullable=False)
    service_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_date: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str | None] = mapped_column(String, nullable=True)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "member_key", "code", "service_date", "received_date", name="uq_claims_natural_key"
        ),
        Index("idx_claims_tenant_member", "tenant_id", "member_key"),
    )


class CareGapStatus(Base):
    """Derived care-gap status, kept separate from the original worklist
    snapshot (Member.open_gaps). Claims are evidence that can close a gap;
    they do not retroactively rewrite the snapshot itself."""

    __tablename__ = "care_gap_status"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    member_key: Mapped[str] = mapped_column(String, primary_key=True)
    code: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    evidence_claim_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("claims.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (CheckConstraint("status IN ('open','closed')", name="ck_care_gap_status_status"),)


class OutreachOutcome(Base):
    __tablename__ = "outreach_outcomes"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    member_key: Mapped[str] = mapped_column(String, nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    channel: Mapped[str | None] = mapped_column(String, nullable=True)
    note: Mapped[str | None] = mapped_column(String, nullable=True)
    actor: Mapped[str | None] = mapped_column(String, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("idx_outreach_outcomes_member", "tenant_id", "member_key", "occurred_at"),)


class RejectedRecord(Base):
    __tablename__ = "rejected_records"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    record_ref: Mapped[str] = mapped_column(String, nullable=False)
    error_code: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    raw: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    review_status: Mapped[str] = mapped_column(String, default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("review_status IN ('open','reviewed','ignored')", name="ck_rejected_records_review_status"),
        Index("idx_rejected_records_tenant", "tenant_id", "created_at"),
    )


class MergeAuditEvent(Base):
    """Immutable log of per-field golden-record merge decisions: what value
    was proposed, from which source/event_time, whether it was applied, and
    why (or why not). Only written when the proposed value actually differs
    from what's already on the golden record, so idempotent re-ingestion of
    unchanged data does not pile up duplicate rows (see
    repository.insert_merge_audit_events)."""

    __tablename__ = "merge_audit_events"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    member_key: Mapped[str] = mapped_column(String, nullable=False)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    field_name: Mapped[str] = mapped_column(String, nullable=False)
    event_time: Mapped[str | None] = mapped_column(String, nullable=True)
    previous_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    applied: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("idx_merge_audit_tenant_member", "tenant_id", "member_key", "created_at"),
        Index("idx_merge_audit_run", "ingestion_run_id"),
    )


class DuplicateCandidate(Base):
    """A possible same-human pair found by blocking on normalized phone
    number plus deterministic field-match rules (see app/ingest/identity.py).
    Tier A pairs are auto-merged on creation (status='auto_merged' records
    *what happened*, the decision itself lives in IdentityMergeEvent). Tier B
    pairs are parked here with status='pending_review' for an admin to
    Merge or Reject via /v1/admin/duplicate-candidates/{id}/*. The ordered
    pair (member_key_a < member_key_b) is unique per tenant so a re-scan
    does not keep re-surfacing an already-decided pair."""

    __tablename__ = "duplicate_candidates"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    member_key_a: Mapped[str] = mapped_column(String, nullable=False)
    member_key_b: Mapped[str] = mapped_column(String, nullable=False)
    tier: Mapped[str] = mapped_column(String, nullable=False)
    matched_fields: Mapped[dict] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending_review")
    decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "member_key_a", "member_key_b", name="uq_duplicate_candidates_pair"),
        CheckConstraint("tier IN ('A','B')", name="ck_duplicate_candidates_tier"),
        CheckConstraint(
            "status IN ('pending_review','auto_merged','merged_by_admin','rejected')",
            name="ck_duplicate_candidates_status",
        ),
        Index("idx_duplicate_candidates_tenant_status", "tenant_id", "status"),
    )


class IdentityMergeEvent(Base):
    """Append-only audit row for a person-level merge: which two member_keys
    were found to be the same human, which fields matched, how confident
    the tiering was, and who/what decided to merge them. Written once per
    merge -- survivors keep accumulating real golden-record field history
    via MergeAuditEvent as usual; this table only records the identity
    decision itself. The original decision fields (tier/reason/matched_fields)
    are never rewritten; `reversed_at`/`reversed_by` are the only fields an
    admin "demerge" action ever sets, so the full history (merged, then
    later reversed, by whom) stays intact rather than being deleted."""

    __tablename__ = "identity_merge_events"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    survivor_member_key: Mapped[str] = mapped_column(String, nullable=False)
    merged_member_key: Mapped[str] = mapped_column(String, nullable=False)
    tier: Mapped[str] = mapped_column(String, nullable=False)
    matched_fields: Mapped[dict] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    decided_by: Mapped[str] = mapped_column(String, nullable=False)
    duplicate_candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("duplicate_candidates.id", ondelete="SET NULL"), nullable=True
    )
    # "Demerge": an admin decided this merge was wrong. We never delete the
    # row (it stays as a record that a merge happened and was then undone);
    # we only unflag the member row (see routers/admin.py). Known
    # limitation, documented in README/cut list: this does NOT roll back
    # which source fields were copied onto the survivor during the merge --
    # only a full re-ingest would restore those. See architecture.md.
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reversed_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("idx_identity_merge_tenant_survivor", "tenant_id", "survivor_member_key"),
        Index("idx_identity_merge_tenant_merged", "tenant_id", "merged_member_key"),
    )


class ExportRun(Base):
    """One generation of an outbound vendor file (e.g. the Lumenfield SMS
    list). Stores counts and a file checksum, never phone numbers or names,
    so it is safe to show in the admin view and logs."""

    __tablename__ = "export_runs"
    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    batch_id: Mapped[str] = mapped_column(String, nullable=False)
    file_format: Mapped[str] = mapped_column(String, nullable=False)
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    suppress_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    members_considered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_exported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    excluded_counts: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    file_sha256: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("idx_export_runs_tenant_created", "tenant_id", "created_at"),)


class ExportRecipient(Base):
    """Who was in a given exported file. Lets us answer "was this member
    texted in batch X?", map a vendor reply's client_ref back to a member,
    and suppress people already exported recently."""

    __tablename__ = "export_recipients"
    id: Mapped[uuid.UUID] = uuid_pk()
    export_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("export_runs.id", ondelete="CASCADE"), nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    member_key: Mapped[str] = mapped_column(String, nullable=False)
    client_ref: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("export_run_id", "client_ref", name="uq_export_recipient_run_ref"),
        Index("idx_export_recipients_member", "tenant_id", "member_key", "created_at"),
        Index("idx_export_recipients_ref", "tenant_id", "client_ref"),
    )
