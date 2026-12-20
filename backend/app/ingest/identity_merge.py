"""Performs the actual identity merge once two member_keys have been
confirmed (Tier A, automatically) or approved (Tier B, by an admin) to be
the same human.

Survivor selection and field merge are both deterministic so the outcome
is reproducible and explainable, matching the rest of this system's merge
philosophy (see app/ingest/merge.py).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.ingest.identity import classify_pair, normalize_phone
from app.ingest.merge import MERGE_FIELDS
from app.logging_conf import get_logger
from app.models import Member, IdentityMergeEvent, MergeAuditEvent, DuplicateCandidate

logger = get_logger("ingest.identity_merge")


def _completeness(m: Member) -> int:
    return sum(1 for f in MERGE_FIELDS if getattr(m, f, None) not in (None, "", []))


def pick_survivor(member_a: Member, member_b: Member) -> tuple[Member, Member]:
    """Deterministic tie-break, in order: most non-null/non-empty fields,
    then most recent last_contact_at, then lexicographically smaller
    member_key. Documented in architecture.md; not configurable per-tenant
    today."""
    ca, cb = _completeness(member_a), _completeness(member_b)
    if ca != cb:
        return (member_a, member_b) if ca > cb else (member_b, member_a)

    la = member_a.last_contact_at
    lb = member_b.last_contact_at
    if la != lb:
        if la is None:
            return member_b, member_a
        if lb is None:
            return member_a, member_b
        return (member_a, member_b) if la > lb else (member_b, member_a)

    return (member_a, member_b) if member_a.member_key <= member_b.member_key else (member_b, member_a)


def _field_event_time(member: Member, field_name: str) -> Optional[str]:
    prov = (member.field_provenance or {}).get(field_name) or {}
    return prov.get("event_time")


def merge_member_fields(db: Session, survivor: Member, loser: Member, ingestion_run_id=None) -> None:
    """Fills gaps in the survivor using the loser's data, field by field,
    with the same event-time-wins rule used for ordinary snapshot merging.
    Writes MergeAuditEvent rows (source="identity_merge:<loser_key>") so
    the survivor's existing /v1/members/{key}/merge-history endpoint shows
    this too, without a separate audit viewer."""
    provenance = dict(survivor.field_provenance or {})
    now = datetime.now(timezone.utc).isoformat()
    source_tag = f"identity_merge:{loser.member_key}"

    for f in MERGE_FIELDS:
        survivor_value = getattr(survivor, f)
        loser_value = getattr(loser, f)
        if loser_value in (None, "", []):
            continue
        survivor_event_time = _field_event_time(survivor, f)
        loser_event_time = _field_event_time(loser, f)
        survivor_is_empty = survivor_value in (None, "", [])
        loser_is_newer = loser_event_time is not None and (
            survivor_event_time is None or loser_event_time > survivor_event_time
        )
        if survivor_is_empty or loser_is_newer:
            previous_value = survivor_value
            setattr(survivor, f, loser_value)
            provenance[f] = {"source": source_tag, "event_time": loser_event_time, "selected_at": now}
            db.add(
                MergeAuditEvent(
                    tenant_id=survivor.tenant_id,
                    member_key=survivor.member_key,
                    ingestion_run_id=ingestion_run_id,
                    source=source_tag,
                    field_name=f,
                    event_time=loser_event_time,
                    previous_value=previous_value,
                    new_value=loser_value,
                    applied=True,
                    reason="identity_merge_filled_gap" if survivor_is_empty else "identity_merge_newer_event_time",
                )
            )

    survivor.field_provenance = provenance
    survivor.updated_at = datetime.now(timezone.utc)


def perform_identity_merge(
    db: Session,
    tenant_id: uuid.UUID,
    member_a: Member,
    member_b: Member,
    tier: str,
    matched_fields: dict,
    reason: str,
    decided_by: str,
    duplicate_candidate_id: Optional[uuid.UUID] = None,
) -> Member:
    """Merges member_b into member_a (or vice versa, per survivor
    selection), flags the loser `is_merged`, and writes the identity audit
    row. Never deletes a row -- the loser's member_key keeps resolving
    (via merged_into_member_key) so historical references/lookups by the
    old key don't break."""
    survivor, loser = pick_survivor(member_a, member_b)
    merge_member_fields(db, survivor, loser)

    loser.is_merged = True
    loser.merged_into_member_key = survivor.member_key
    loser.merge_decided_at = datetime.now(timezone.utc)

    db.add(
        IdentityMergeEvent(
            tenant_id=tenant_id,
            survivor_member_key=survivor.member_key,
            merged_member_key=loser.member_key,
            tier=tier,
            matched_fields=matched_fields,
            reason=reason,
            decided_by=decided_by,
            duplicate_candidate_id=duplicate_candidate_id,
        )
    )
    return survivor


def _ordered_pair(key_a: str, key_b: str) -> tuple[str, str]:
    return (key_a, key_b) if key_a <= key_b else (key_b, key_a)


def _candidate_already_decided(db: Session, tenant_id: uuid.UUID, key_a: str, key_b: str) -> bool:
    a, b = _ordered_pair(key_a, key_b)
    existing = db.execute(
        select(DuplicateCandidate.status).where(
            DuplicateCandidate.tenant_id == tenant_id,
            DuplicateCandidate.member_key_a == a,
            DuplicateCandidate.member_key_b == b,
        )
    ).scalar_one_or_none()
    return existing is not None


def scan_for_duplicates(
    db: Session, tenant_id: uuid.UUID, touched_member_keys: Optional[set[str]] = None
) -> dict:
    """Finds candidate same-human pairs by blocking on normalized phone
    number, classifies each pair (see app/ingest/identity.py), auto-merges
    Tier A pairs immediately, and parks Tier B pairs for admin review.

    `touched_member_keys`, when given, scopes this to blocks that contain
    at least one of those keys (used right after an ingest run, so the
    pass stays fast). Pass None for a full-tenant re-scan (used by the
    admin "re-scan" endpoint to retroactively catch duplicates that
    existed before this feature shipped).

    Idempotent: a pair already in `duplicate_candidates` (decided or
    pending) is never re-classified or re-inserted.
    """
    members = db.execute(
        select(Member).where(Member.tenant_id == tenant_id, Member.is_merged.is_(False))
    ).scalars().all()

    blocks: dict[str, list[Member]] = defaultdict(list)
    for m in members:
        key = normalize_phone(m.phone)
        if key:
            blocks[key].append(m)

    auto_merged = 0
    parked_for_review = 0
    ignored_pairs = 0

    for phone_key, group in blocks.items():
        if len(group) < 2:
            continue
        if touched_member_keys is not None and not any(m.member_key in touched_member_keys for m in group):
            continue

        active = {m.member_key: m for m in group}
        keys = sorted(active.keys())
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                key_a, key_b = keys[i], keys[j]
                member_a = active.get(key_a)
                member_b = active.get(key_b)
                if member_a is None or member_b is None or member_a.is_merged or member_b.is_merged:
                    continue  # one of them was already merged earlier in this same pass
                if _candidate_already_decided(db, tenant_id, key_a, key_b):
                    continue

                result = classify_pair(member_a, member_b)
                if result.tier is None:
                    ignored_pairs += 1
                    continue

                a, b = _ordered_pair(key_a, key_b)
                if result.tier == "A":
                    candidate = DuplicateCandidate(
                        tenant_id=tenant_id,
                        member_key_a=a,
                        member_key_b=b,
                        tier="A",
                        matched_fields=result.matched_fields,
                        reason=result.reason,
                        status="auto_merged",
                        decided_by="system:auto",
                        decided_at=datetime.now(timezone.utc),
                    )
                    db.add(candidate)
                    db.flush()
                    survivor = perform_identity_merge(
                        db,
                        tenant_id,
                        member_a,
                        member_b,
                        tier="A",
                        matched_fields=result.matched_fields,
                        reason=result.reason,
                        decided_by="system:auto",
                        duplicate_candidate_id=candidate.id,
                    )
                    loser_key = key_b if survivor.member_key == key_a else key_a
                    auto_merged += 1
                    logger.info(
                        "identity_auto_merged",
                        tenant_id=str(tenant_id),
                        survivor=survivor.member_key,
                        merged=loser_key,
                    )
                else:
                    stmt = (
                        pg_insert(DuplicateCandidate)
                        .values(
                            tenant_id=tenant_id,
                            member_key_a=a,
                            member_key_b=b,
                            tier="B",
                            matched_fields=result.matched_fields,
                            reason=result.reason,
                            status="pending_review",
                        )
                        .on_conflict_do_nothing(constraint="uq_duplicate_candidates_pair")
                    )
                    db.execute(stmt)
                    parked_for_review += 1
                    logger.info(
                        "identity_parked_for_review",
                        tenant_id=str(tenant_id),
                        member_key_a=a,
                        member_key_b=b,
                    )

    db.commit()
    return {
        "auto_merged": auto_merged,
        "parked_for_review": parked_for_review,
        "ignored_pairs": ignored_pairs,
    }
