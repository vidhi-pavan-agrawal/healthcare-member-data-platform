"""Tests for identity resolution: deciding whether two different
member_keys are the same human, auto-merging high-confidence (Tier A)
pairs, parking ambiguous (Tier B) pairs for admin review, and the full
audit trail of what happened.

Fixtures intentionally mirror the real, hand-verified duplicate pairs
found in the Coastal Bend export: "Cliff"/"Clifford" Castellano and
"Mike"/"Michael" Montalvo (see architecture.md).
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import get_tenant_context, TenantContext
from app.db import get_db
from app.ingest import repository as repo
from app.ingest.identity import classify_pair, names_equivalent, normalize_phone
from app.ingest.identity_merge import scan_for_duplicates
from app.ingest.merge import merge_member_snapshot
from app.ingest.pipeline import ingest_members_page
from app.ingest.validation import validate_member_record
from app.main import app
from app.models import DuplicateCandidate, IdentityMergeEvent, Member


# ---------------------------------------------------------------------------
# Pure unit tests: normalization + tiering rules (no DB needed)
# ---------------------------------------------------------------------------


def test_normalize_phone_strips_formatting():
    assert normalize_phone("(216) 555-0105") == "2165550105"
    assert normalize_phone("216-555-0105") == "2165550105"


def test_normalize_phone_rejects_empty_and_placeholder_values():
    assert normalize_phone(None) is None
    assert normalize_phone("") is None
    assert normalize_phone("000-000-0000") is None
    assert normalize_phone("12") is None  # too short to be a real number


def test_names_equivalent_covers_known_nicknames():
    assert names_equivalent("Mike", "Michael")
    assert names_equivalent("Cliff", "Clifford")
    assert names_equivalent("Peggy", "Margaret")
    assert not names_equivalent("Mike", "Clifford")
    assert not names_equivalent("", "Michael")


class _FakeMember:
    def __init__(self, **kwargs):
        self.first_name = kwargs.get("first_name")
        self.last_name = kwargs.get("last_name")
        self.sex = kwargs.get("sex")
        self.birth_year = kwargs.get("birth_year")


def test_classify_pair_tier_a_exact_name_match():
    a = _FakeMember(first_name="Jane", last_name="Doe", sex="F", birth_year=1970)
    b = _FakeMember(first_name="Jane", last_name="Doe", sex="F", birth_year=1970)
    result = classify_pair(a, b)
    assert result.tier == "A"


def test_classify_pair_tier_a_nickname_match():
    a = _FakeMember(first_name="Cliff", last_name="Castellano", sex="M", birth_year=1963)
    b = _FakeMember(first_name="Clifford", last_name="Castellano", sex="M", birth_year=1963)
    result = classify_pair(a, b)
    assert result.tier == "A"
    assert result.matched_fields["name_detail"] == "nickname_equivalent_name"


def test_classify_pair_tier_b_when_last_name_differs_but_phone_and_birth_year_match():
    a = _FakeMember(first_name="Jane", last_name="Doe", sex="F", birth_year=1970)
    b = _FakeMember(first_name="Janet", last_name="Smith", sex="F", birth_year=1970)
    result = classify_pair(a, b)
    assert result.tier == "B"


def test_classify_pair_ignored_when_signal_too_weak():
    a = _FakeMember(first_name="Jane", last_name="Doe", sex="F", birth_year=1970)
    b = _FakeMember(first_name="John", last_name="Doe", sex="M", birth_year=1985)
    result = classify_pair(a, b)
    assert result.tier is None


# ---------------------------------------------------------------------------
# Integration: pipeline-triggered auto-merge on ingest
# ---------------------------------------------------------------------------


def _member(member_key, first_name, last_name, **overrides):
    base = {
        "member_key": member_key,
        "first_name": first_name,
        "last_name": last_name,
        "sex": "M",
        "birth_year": 1963,
        "preferred_language": "en",
        "phone": "(216) 555-0105",
        "care_manager": "Jackson D.",
        "risk_tier": 3,
        "open_gaps": ["CBP"],
        "last_contact_at": None,
        "last_contact_outcome": None,
        "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
        "deceased_date": None,
    }
    base.update(overrides)
    return base


def _page(members):
    return {
        "snapshot_date": "2026-12-09",
        "page": 1,
        "page_size": len(members),
        "total_pages": 1,
        "next_page": None,
        "data": members,
    }


def test_ingest_auto_merges_tier_a_duplicate_pair(db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-148539", "Cliff", "Castellano"),
            _member("SYN-M-140984", "Clifford", "Castellano"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "dup_page.json", json.dumps(page))

    members = {
        m.member_key: m
        for m in db_session.execute(select(Member).where(Member.tenant_id == tenant_id)).scalars().all()
    }
    assert members["SYN-M-148539"].is_merged is True
    assert members["SYN-M-148539"].merged_into_member_key == "SYN-M-140984"
    assert members["SYN-M-140984"].is_merged is False

    events = db_session.execute(
        select(IdentityMergeEvent).where(IdentityMergeEvent.tenant_id == tenant_id)
    ).scalars().all()
    assert len(events) == 1
    assert events[0].survivor_member_key == "SYN-M-140984"
    assert events[0].merged_member_key == "SYN-M-148539"
    assert events[0].tier == "A"
    assert events[0].decided_by == "system:auto"

    candidates = db_session.execute(
        select(DuplicateCandidate).where(DuplicateCandidate.tenant_id == tenant_id)
    ).scalars().all()
    assert len(candidates) == 1
    assert candidates[0].status == "auto_merged"


def test_rescan_is_idempotent_and_does_not_reprocess_decided_pairs(db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-148539", "Cliff", "Castellano"),
            _member("SYN-M-140984", "Clifford", "Castellano"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "dup_page.json", json.dumps(page))

    result = scan_for_duplicates(db_session, tenant_id, touched_member_keys=None)
    assert result == {"auto_merged": 0, "parked_for_review": 0, "ignored_pairs": 0}

    events = db_session.execute(
        select(IdentityMergeEvent).where(IdentityMergeEvent.tenant_id == tenant_id)
    ).scalars().all()
    assert len(events) == 1  # still just the one merge, not duplicated


def test_retroactive_scan_catches_duplicates_ingested_before_feature_existed(db_session, tenant_id):
    """Simulates data that predates this feature: two member rows inserted
    directly (bypassing the pipeline's scoped post-ingest scan), then
    caught by a full-tenant rescan."""
    snapshot_date = "2026-12-09"
    for raw in (
        _member("SYN-M-942630", "Mike", "Montalvo"),
        _member("SYN-M-606115", "Michael", "Montalvo"),
    ):
        ok, record, _ = validate_member_record(raw, 0)
        assert ok
        existing_golden = repo.get_golden_member(db_session, tenant_id, record.member_key)
        merged = merge_member_snapshot(existing_golden, record, "lumenfield_members_export", snapshot_date)
        repo.upsert_golden_member(db_session, tenant_id, record.member_key, merged)
    db_session.commit()

    members = db_session.execute(select(Member).where(Member.tenant_id == tenant_id)).scalars().all()
    assert all(not m.is_merged for m in members)  # not yet caught

    result = scan_for_duplicates(db_session, tenant_id, touched_member_keys=None)
    assert result["auto_merged"] == 1

    members = {
        m.member_key: m
        for m in db_session.execute(select(Member).where(Member.tenant_id == tenant_id)).scalars().all()
    }
    merged_rows = [m for m in members.values() if m.is_merged]
    assert len(merged_rows) == 1


def test_tier_b_pair_is_parked_for_review_not_auto_merged(db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-3001", "Jane", "Doe", sex="F", birth_year=1970, phone="(216) 555-0300"),
            _member("SYN-M-3002", "Janet", "Smith", sex="F", birth_year=1970, phone="(216) 555-0300"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "tier_b_page.json", json.dumps(page))

    candidates = db_session.execute(
        select(DuplicateCandidate).where(DuplicateCandidate.tenant_id == tenant_id)
    ).scalars().all()
    assert len(candidates) == 1
    assert candidates[0].tier == "B"
    assert candidates[0].status == "pending_review"

    members = db_session.execute(select(Member).where(Member.tenant_id == tenant_id)).scalars().all()
    assert all(not m.is_merged for m in members)


# ---------------------------------------------------------------------------
# API: admin review workflow + member-lookup redirect + listing exclusion
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(db_session, tenant_id):
    def override_get_db():
        yield db_session

    def override_tenant():
        return TenantContext(tenant_id=tenant_id, tenant_slug="test-tenant")

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_tenant_context] = override_tenant
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_admin_can_merge_a_tier_b_candidate(client, db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-4001", "Jane", "Doe", sex="F", birth_year=1970, phone="(216) 555-0400"),
            _member("SYN-M-4002", "Janet", "Smith", sex="F", birth_year=1970, phone="(216) 555-0400"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "tier_b_merge_page.json", json.dumps(page))
    db_session.commit()

    candidate = db_session.execute(
        select(DuplicateCandidate).where(DuplicateCandidate.tenant_id == tenant_id, DuplicateCandidate.tier == "B")
    ).scalar_one()

    resp = client.post(f"/v1/admin/duplicate-candidates/{candidate.id}/merge")
    assert resp.status_code == 200
    survivor_key = resp.json()["survivor_member_key"]

    db_session.expire_all()
    merged = db_session.execute(
        select(Member).where(Member.tenant_id == tenant_id, Member.member_key != survivor_key)
    ).scalar_one()
    assert merged.is_merged is True
    assert merged.merged_into_member_key == survivor_key


def test_admin_can_reject_a_tier_b_candidate(client, db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-5001", "Jane", "Doe", sex="F", birth_year=1970, phone="(216) 555-0500"),
            _member("SYN-M-5002", "Janet", "Smith", sex="F", birth_year=1970, phone="(216) 555-0500"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "tier_b_reject_page.json", json.dumps(page))
    db_session.commit()

    candidate = db_session.execute(
        select(DuplicateCandidate).where(DuplicateCandidate.tenant_id == tenant_id, DuplicateCandidate.tier == "B")
    ).scalar_one()

    resp = client.post(f"/v1/admin/duplicate-candidates/{candidate.id}/reject")
    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"

    db_session.expire_all()
    members = db_session.execute(select(Member).where(Member.tenant_id == tenant_id)).scalars().all()
    assert all(not m.is_merged for m in members)


def test_member_lookup_redirects_merged_away_key(client, db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-148539", "Cliff", "Castellano"),
            _member("SYN-M-140984", "Clifford", "Castellano"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "dup_page.json", json.dumps(page))
    db_session.commit()

    resp = client.get("/v1/members/SYN-M-148539")
    assert resp.status_code == 200
    body = resp.json()
    assert body["member_key"] == "SYN-M-140984"
    assert body["redirected_from"] == "SYN-M-148539"


def test_merged_away_member_excluded_from_search_and_priority_lists(client, db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-148539", "Cliff", "Castellano"),
            _member("SYN-M-140984", "Clifford", "Castellano"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "dup_page.json", json.dumps(page))
    db_session.commit()

    resp = client.get("/v1/members")
    keys = [m["member_key"] for m in resp.json()["data"]]
    assert "SYN-M-148539" not in keys
    assert "SYN-M-140984" in keys

    resp = client.get("/v1/members/priority")
    keys = [m["member_key"] for m in resp.json()["data"]]
    assert "SYN-M-148539" not in keys


def test_admin_can_undo_an_identity_merge(client, db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-148539", "Cliff", "Castellano"),
            _member("SYN-M-140984", "Clifford", "Castellano"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "demerge_page.json", json.dumps(page))
    db_session.commit()

    event = db_session.execute(
        select(IdentityMergeEvent).where(IdentityMergeEvent.tenant_id == tenant_id)
    ).scalar_one()
    assert event.reversed_at is None

    resp = client.post(f"/v1/admin/identity-merges/{event.id}/undo")
    assert resp.status_code == 200
    assert resp.json() == {"status": "reversed", "member_key": "SYN-M-148539"}

    db_session.expire_all()
    loser = db_session.execute(
        select(Member).where(Member.tenant_id == tenant_id, Member.member_key == "SYN-M-148539")
    ).scalar_one()
    assert loser.is_merged is False
    assert loser.merged_into_member_key is None
    assert loser.merge_decided_at is None

    reloaded_event = db_session.get(IdentityMergeEvent, event.id)
    assert reloaded_event.reversed_at is not None
    assert reloaded_event.reversed_by == "admin"

    if reloaded_event.duplicate_candidate_id is not None:
        candidate = db_session.get(DuplicateCandidate, reloaded_event.duplicate_candidate_id)
        assert candidate.status == "rejected"
        assert candidate.decided_by == "admin (demerge)"

    # The un-merged member_key is back to being its own independent record.
    resp = client.get("/v1/members/SYN-M-148539")
    assert resp.status_code == 200
    assert resp.json()["member_key"] == "SYN-M-148539"
    assert "redirected_from" not in resp.json()

    resp = client.get("/v1/members")
    keys = [m["member_key"] for m in resp.json()["data"]]
    assert "SYN-M-148539" in keys
    assert "SYN-M-140984" in keys


def test_undoing_an_already_reversed_merge_returns_409(client, db_session, tenant_id):
    page = _page(
        [
            _member("SYN-M-148539", "Cliff", "Castellano"),
            _member("SYN-M-140984", "Clifford", "Castellano"),
        ]
    )
    ingest_members_page(db_session, tenant_id, "demerge_twice_page.json", json.dumps(page))
    db_session.commit()

    event = db_session.execute(
        select(IdentityMergeEvent).where(IdentityMergeEvent.tenant_id == tenant_id)
    ).scalar_one()

    first = client.post(f"/v1/admin/identity-merges/{event.id}/undo")
    assert first.status_code == 200

    second = client.post(f"/v1/admin/identity-merges/{event.id}/undo")
    assert second.status_code == 409
    assert second.json()["detail"] == "already_reversed"


def test_undo_on_unknown_event_id_returns_404(client):
    resp = client.post("/v1/admin/identity-merges/00000000-0000-0000-0000-000000000000/undo")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "identity_merge_event_not_found"
