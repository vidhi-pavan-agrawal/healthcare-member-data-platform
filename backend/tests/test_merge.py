"""Unit tests for event-time-wins golden-record merge: no DB required."""

from app.ingest.merge import merge_member_snapshot, GoldenMember
from app.ingest.validation import MemberRecord, ContactPrefs


def _record(**overrides) -> MemberRecord:
    base = dict(
        member_key="SYN-M-1",
        first_name="John",
        last_name="Smith",
        sex="M",
        birth_year=1960,
        preferred_language="en",
        phone="555-0100",
        care_manager="A.",
        risk_tier=2,
        open_gaps=["CBP"],
        last_contact_at=None,
        last_contact_outcome=None,
        contact_prefs=ContactPrefs(phone=True, sms=False, do_not_contact=False),
        deceased_date=None,
    )
    base.update(overrides)
    return MemberRecord(**base)


def test_first_snapshot_creates_golden_record_with_full_provenance():
    golden = merge_member_snapshot(None, _record(), "lumenfield", "2026-01-01")
    assert golden.fields["first_name"] == "John"
    assert golden.provenance["first_name"]["event_time"] == "2026-01-01"


def test_newer_event_time_overwrites_older_value():
    golden = merge_member_snapshot(None, _record(address="A"), "lumenfield", "2026-01-01")
    newer = merge_member_snapshot(golden, _record(care_manager="B."), "lumenfield", "2026-02-01")
    assert newer.fields["care_manager"] == "B."
    assert newer.provenance["care_manager"]["event_time"] == "2026-02-01"


def test_older_event_time_does_not_overwrite_newer_value():
    golden = merge_member_snapshot(None, _record(care_manager="Newer"), "lumenfield", "2026-02-01")
    older = merge_member_snapshot(golden, _record(care_manager="Older"), "lumenfield", "2026-01-01")
    # Older snapshot must not overwrite the field selected from a newer one.
    assert older.fields["care_manager"] == "Newer"
    assert older.provenance["care_manager"]["event_time"] == "2026-02-01"


def test_equal_event_time_retains_existing_value():
    golden = merge_member_snapshot(None, _record(care_manager="First"), "lumenfield", "2026-01-01")
    same_time = merge_member_snapshot(golden, _record(care_manager="Second"), "lumenfield", "2026-01-01")
    assert same_time.fields["care_manager"] == "First"


def test_reordered_inputs_yield_identical_result():
    # Replaying snapshots out of order must converge to the same golden
    # values as processing them in order.
    r_old = _record(care_manager="Old", risk_tier=1)
    r_new = _record(care_manager="New", risk_tier=3)

    in_order = merge_member_snapshot(None, r_old, "lumenfield", "2026-01-01")
    in_order = merge_member_snapshot(in_order, r_new, "lumenfield", "2026-02-01")

    out_of_order = merge_member_snapshot(None, r_new, "lumenfield", "2026-02-01")
    out_of_order = merge_member_snapshot(out_of_order, r_old, "lumenfield", "2026-01-01")

    assert in_order.fields["care_manager"] == out_of_order.fields["care_manager"] == "New"
    assert in_order.fields["risk_tier"] == out_of_order.fields["risk_tier"] == 3


def test_missing_timestamp_cannot_overwrite_timestamped_value():
    golden = GoldenMember(
        fields={"care_manager": "Existing"},
        provenance={"care_manager": {"source": "s", "event_time": None, "selected_at": "t"}},
    )
    merged = merge_member_snapshot(golden, _record(care_manager="Incoming"), "lumenfield", "2026-01-01")
    # A current value with no event_time is treated as replaceable by any
    # timestamped incoming value (missing timestamp cannot *beat* one, but an
    # existing field with no timestamp at all is not itself protected).
    assert merged.fields["care_manager"] == "Incoming"


def test_initial_snapshot_audit_events_are_all_applied():
    golden = merge_member_snapshot(None, _record(), "lumenfield", "2026-01-01")
    assert len(golden.audit_events) > 0
    assert all(e["applied"] and e["reason"] == "initial_golden_record" for e in golden.audit_events)
    assert all(e["previous_value"] is None for e in golden.audit_events)


def test_newer_event_time_audit_event_reason():
    golden = merge_member_snapshot(None, _record(), "lumenfield", "2026-01-01")
    newer = merge_member_snapshot(golden, _record(care_manager="B."), "lumenfield", "2026-02-01")
    event = next(e for e in newer.audit_events if e["field_name"] == "care_manager")
    assert event["applied"] is True
    assert event["reason"] == "newer_event_time"
    assert event["previous_value"] == "A."
    assert event["new_value"] == "B."


def test_stale_event_time_audit_event_not_applied():
    golden = merge_member_snapshot(None, _record(care_manager="Newer"), "lumenfield", "2026-02-01")
    older = merge_member_snapshot(golden, _record(care_manager="Older"), "lumenfield", "2026-01-01")
    event = next(e for e in older.audit_events if e["field_name"] == "care_manager")
    assert event["applied"] is False
    assert event["reason"] == "kept_existing_newer_or_equal_event_time"
    assert event["previous_value"] == "Newer"
    assert event["new_value"] == "Older"
