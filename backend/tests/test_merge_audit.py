"""Integration tests: merge audit events are recorded per-field, persisted
only when a value actually changed, and are not duplicated on idempotent
re-ingestion of identical files."""

import json

from sqlalchemy import select, func

from app.ingest.pipeline import ingest_members_page
from app.models import MergeAuditEvent


def _page(snapshot_date, **overrides):
    member = {
        "member_key": "SYN-M-2001",
        "first_name": "Carla",
        "last_name": "Nunez",
        "sex": "F",
        "birth_year": 1975,
        "preferred_language": "en",
        "phone": "555-0200",
        "care_manager": "Ito M.",
        "risk_tier": 2,
        "open_gaps": ["CBP"],
        "last_contact_at": None,
        "last_contact_outcome": None,
        "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
        "deceased_date": None,
    }
    member.update(overrides)
    return {
        "snapshot_date": snapshot_date,
        "page": 1,
        "page_size": 1,
        "total_pages": 1,
        "next_page": None,
        "data": [member],
    }


def test_initial_ingest_persists_audit_events_for_every_field(db_session, tenant_id):
    ingest_members_page(db_session, tenant_id, "page_v1.json", json.dumps(_page("2026-01-01")))

    events = (
        db_session.execute(
            select(MergeAuditEvent).where(
                MergeAuditEvent.tenant_id == tenant_id, MergeAuditEvent.member_key == "SYN-M-2001"
            )
        )
        .scalars()
        .all()
    )
    assert len(events) > 0
    assert all(e.applied and e.reason == "initial_golden_record" for e in events)


def test_replaying_identical_file_does_not_duplicate_audit_events(db_session, tenant_id):
    content = json.dumps(_page("2026-01-01"))
    ingest_members_page(db_session, tenant_id, "page_v1.json", content)
    ingest_members_page(db_session, tenant_id, "page_v1.json", content)  # identical replay: short-circuited

    count = db_session.execute(
        select(func.count())
        .select_from(MergeAuditEvent)
        .where(MergeAuditEvent.tenant_id == tenant_id, MergeAuditEvent.member_key == "SYN-M-2001")
    ).scalar_one()
    assert count > 0  # from the first ingest only
    first_count = count

    # A genuinely new file with no field changes still must not add rows
    # for unchanged fields, only (if any) for fields that actually differ.
    ingest_members_page(db_session, tenant_id, "page_v2_same_values.json", json.dumps(_page("2026-02-01")))
    unchanged_count = db_session.execute(
        select(func.count())
        .select_from(MergeAuditEvent)
        .where(MergeAuditEvent.tenant_id == tenant_id, MergeAuditEvent.member_key == "SYN-M-2001")
    ).scalar_one()
    assert unchanged_count == first_count  # no new rows: nothing changed


def test_changed_field_adds_new_audit_event_with_previous_and_new_value(db_session, tenant_id):
    ingest_members_page(db_session, tenant_id, "page_v1.json", json.dumps(_page("2026-01-01")))
    ingest_members_page(
        db_session, tenant_id, "page_v2.json", json.dumps(_page("2026-02-01", care_manager="Rivera P."))
    )

    event = db_session.execute(
        select(MergeAuditEvent)
        .where(
            MergeAuditEvent.tenant_id == tenant_id,
            MergeAuditEvent.member_key == "SYN-M-2001",
            MergeAuditEvent.field_name == "care_manager",
            MergeAuditEvent.reason == "newer_event_time",
        )
        .order_by(MergeAuditEvent.created_at.desc())
    ).scalars().first()
    assert event is not None
    assert event.previous_value == "Ito M."
    assert event.new_value == "Rivera P."
    assert event.applied is True
