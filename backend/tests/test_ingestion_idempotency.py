"""Integration tests: idempotent replay of the same file must not create
duplicate members/claims or change counts, and crash/retry style replay
(partial processing then re-run) must not double-count."""

import json

from sqlalchemy import select, func

from app.ingest.pipeline import ingest_members_page, ingest_claims_file
from app.models import Member, Claim, IngestionRun, RejectedRecord, CareGapStatus


MEMBERS_PAGE = {
    "snapshot_date": "2026-12-09",
    "page": 1,
    "page_size": 2,
    "total_pages": 1,
    "next_page": None,
    "data": [
        {
            "member_key": "SYN-M-1001",
            "first_name": "Alice",
            "last_name": "Reyes",
            "sex": "F",
            "birth_year": 1970,
            "preferred_language": "en",
            "phone": "555-0100",
            "care_manager": "Ito M.",
            "risk_tier": 3,
            "open_gaps": ["CBP", "GSD"],
            "last_contact_at": None,
            "last_contact_outcome": None,
            "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
            "deceased_date": None,
        },
        {
            # malformed: missing required last_name
            "member_key": "SYN-M-1002",
            "first_name": "Bob",
            "birth_year": 1980,
            "risk_tier": 1,
        },
    ],
}

CLAIMS_FILE = {
    "data": [
        {"member_key": "SYN-M-1001", "code": "GSD", "service_date": "2026-12-01", "received_date": "2026-12-02", "note": "closes_gap"},
    ]
}


def test_ingest_members_page_accepts_valid_and_quarantines_invalid(db_session, tenant_id):
    result = ingest_members_page(db_session, tenant_id, "test_page.json", json.dumps(MEMBERS_PAGE))
    assert result.accepted == 1
    assert result.rejected == 1
    assert result.total == 2

    rejected = db_session.execute(select(RejectedRecord).where(RejectedRecord.tenant_id == tenant_id)).scalars().all()
    assert len(rejected) == 1
    assert rejected[0].record_ref == "SYN-M-1002"
    assert rejected[0].error_code == "MEMBER_SCHEMA_INVALID"


def test_replaying_same_file_is_a_no_op(db_session, tenant_id):
    content = json.dumps(MEMBERS_PAGE)
    first = ingest_members_page(db_session, tenant_id, "test_page.json", content)
    assert first.skipped is False

    second = ingest_members_page(db_session, tenant_id, "test_page.json", content)
    assert second.skipped is True

    member_count = db_session.execute(
        select(func.count()).select_from(Member).where(Member.tenant_id == tenant_id)
    ).scalar_one()
    assert member_count == 1  # not duplicated by replay

    run_count = db_session.execute(
        select(func.count()).select_from(IngestionRun).where(IngestionRun.tenant_id == tenant_id)
    ).scalar_one()
    assert run_count == 1  # second call short-circuited before creating another run


def test_claims_ingest_is_idempotent_and_does_not_double_count(db_session, tenant_id):
    ingest_members_page(db_session, tenant_id, "test_page.json", json.dumps(MEMBERS_PAGE))
    content = json.dumps(CLAIMS_FILE)

    first = ingest_claims_file(db_session, tenant_id, "test_claims.json", content)
    assert first.accepted == 1

    second = ingest_claims_file(db_session, tenant_id, "test_claims.json", content)
    assert second.skipped is True

    claim_count = db_session.execute(
        select(func.count()).select_from(Claim).where(Claim.tenant_id == tenant_id)
    ).scalar_one()
    assert claim_count == 1

    gap = db_session.execute(
        select(CareGapStatus).where(CareGapStatus.tenant_id == tenant_id, CareGapStatus.member_key == "SYN-M-1001")
    ).scalar_one()
    assert gap.status == "closed"

    # Original worklist snapshot must remain unchanged by claims evidence.
    member = db_session.execute(select(Member).where(Member.tenant_id == tenant_id)).scalar_one()
    assert set(member.open_gaps) == {"CBP", "GSD"}
