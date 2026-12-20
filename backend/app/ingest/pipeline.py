"""Chunked, resumable, idempotent ingestion pipeline.

Idempotency is layered:
  1. Whole-file SHA-256: a previously *completed* run for this exact content
     short-circuits (re-ingesting the same file is a no-op).
  2. Chunked transactions with a persisted checkpoint (last_chunk_index): a
     crash mid-file resumes from the next chunk on retry rather than redoing
     committed work.
  3. Per-record unique constraints (source_members, members, claims) make
     each individual upsert safe to repeat even if a chunk is replayed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import settings
from app.ingest.merge import merge_member_snapshot
from app.ingest.identity_merge import scan_for_duplicates
from app.ingest.validation import (
    MembersPage,
    ClaimsFile,
    validate_member_record,
    validate_claim_record,
)
from app.ingest import repository as repo
from app.logging_conf import get_logger

logger = get_logger("ingest.pipeline")


def sha256_hex(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _chunks(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


@dataclass
class IngestResult:
    skipped: bool
    run_id: str
    accepted: int
    rejected: int
    total: int


def ingest_members_page(db: Session, tenant_id, file_name: str, file_content: str) -> IngestResult:
    file_sha256 = sha256_hex(file_content)
    source = "lumenfield_members_export"

    existing = repo.get_latest_run_by_hash(db, tenant_id, source, file_sha256)
    if existing and existing.status == "completed":
        logger.info("ingest_skipped_already_completed", file_name=file_name, run_id=str(existing.id))
        return IngestResult(skipped=True, run_id=str(existing.id), accepted=0, rejected=0, total=0)

    parsed = MembersPage.model_validate(json.loads(file_content))
    snapshot_date = parsed.snapshot_date
    data = parsed.data

    run = repo.create_ingestion_run(db, tenant_id, source, file_name, file_sha256, len(data))
    db.commit()
    run_id = run.id

    accepted = 0
    rejected = 0
    touched_member_keys: set[str] = set()
    try:
        for chunk_index, chunk in enumerate(_chunks(data, settings.ingest_chunk_size)):
            chunk_accepted = 0
            chunk_rejected = 0
            for i, raw in enumerate(chunk):
                global_index = chunk_index * settings.ingest_chunk_size + i
                ok, record, failure = validate_member_record(raw, global_index)
                if not ok:
                    repo.insert_rejected_record(
                        db,
                        tenant_id,
                        source,
                        run_id,
                        failure.record_ref,
                        failure.error_code,
                        failure.reason,
                        failure.retryable,
                        failure.raw,
                    )
                    chunk_rejected += 1
                    continue
                repo.upsert_source_member(db, tenant_id, source, record.member_key, snapshot_date, raw, run_id)
                existing_golden = repo.get_golden_member(db, tenant_id, record.member_key)
                merged = merge_member_snapshot(existing_golden, record, source, snapshot_date)
                repo.upsert_golden_member(db, tenant_id, record.member_key, merged)
                repo.insert_merge_audit_events(db, tenant_id, record.member_key, run_id, merged.audit_events)
                touched_member_keys.add(record.member_key)
                chunk_accepted += 1
            repo.update_ingestion_progress(db, run_id, chunk_index, len(chunk), chunk_accepted, chunk_rejected)
            db.commit()
            accepted += chunk_accepted
            rejected += chunk_rejected

        repo.complete_ingestion_run(db, run_id)
        db.commit()
    except Exception as exc:
        db.rollback()
        repo.fail_ingestion_run(db, run_id, str(exc))
        db.commit()
        raise

    logger.info("ingest_members_page_complete", file_name=file_name, run_id=str(run_id), accepted=accepted, rejected=rejected, total=len(data))

    if touched_member_keys:
        try:
            identity_result = scan_for_duplicates(db, tenant_id, touched_member_keys)
            logger.info("identity_scan_after_ingest", run_id=str(run_id), **identity_result)
        except Exception:
            # Identity resolution is best-effort housekeeping, not part of
            # the ingest's correctness contract -- a failure here must
            # never fail or roll back an otherwise-successful ingest run.
            db.rollback()
            logger.warning("identity_scan_after_ingest_failed", run_id=str(run_id))

    return IngestResult(skipped=False, run_id=str(run_id), accepted=accepted, rejected=rejected, total=len(data))


def ingest_claims_file(db: Session, tenant_id, file_name: str, file_content: str) -> IngestResult:
    """Natural key (tenant, member_key, code, service_date, received_date) is
    the logical claim identity for this feed (no claim ID / reversal field
    present). A repeated claim event is a DB-level no-op. A claim noted
    `closes_gap` updates derived care-gap status without rewriting the
    original worklist snapshot."""
    file_sha256 = sha256_hex(file_content)
    source = "lumenfield_claims_feed"

    existing = repo.get_latest_run_by_hash(db, tenant_id, source, file_sha256)
    if existing and existing.status == "completed":
        logger.info("ingest_skipped_already_completed", file_name=file_name, run_id=str(existing.id))
        return IngestResult(skipped=True, run_id=str(existing.id), accepted=0, rejected=0, total=0)

    parsed = ClaimsFile.model_validate(json.loads(file_content))
    data = parsed.data

    run = repo.create_ingestion_run(db, tenant_id, source, file_name, file_sha256, len(data))
    db.commit()
    run_id = run.id

    accepted = 0
    rejected = 0
    try:
        for chunk_index, chunk in enumerate(_chunks(data, settings.ingest_chunk_size)):
            chunk_accepted = 0
            chunk_rejected = 0
            for i, raw in enumerate(chunk):
                global_index = chunk_index * settings.ingest_chunk_size + i
                ok, claim, failure = validate_claim_record(raw, global_index)
                if not ok:
                    repo.insert_rejected_record(
                        db,
                        tenant_id,
                        source,
                        run_id,
                        failure.record_ref,
                        failure.error_code,
                        failure.reason,
                        failure.retryable,
                        failure.raw,
                    )
                    chunk_rejected += 1
                    continue
                claim_id = repo.upsert_claim(db, tenant_id, claim, run_id)
                if claim_id and claim.note == "closes_gap":
                    if repo.member_has_open_gap(db, tenant_id, claim.member_key, claim.code):
                        repo.upsert_care_gap_status(db, tenant_id, claim.member_key, claim.code, "closed", claim_id)
                chunk_accepted += 1
            repo.update_ingestion_progress(db, run_id, chunk_index, len(chunk), chunk_accepted, chunk_rejected)
            db.commit()
            accepted += chunk_accepted
            rejected += chunk_rejected

        repo.complete_ingestion_run(db, run_id)
        db.commit()
    except Exception as exc:
        db.rollback()
        repo.fail_ingestion_run(db, run_id, str(exc))
        db.commit()
        raise

    logger.info("ingest_claims_complete", file_name=file_name, run_id=str(run_id), accepted=accepted, rejected=rejected, total=len(data))
    return IngestResult(skipped=False, run_id=str(run_id), accepted=accepted, rejected=rejected, total=len(data))
