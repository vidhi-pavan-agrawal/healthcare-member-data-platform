"""Unit tests for member-record validation rules: no DB required."""

from datetime import date

from app.ingest.validation import validate_member_record

_BASE = {
    "member_key": "SYN-M-1",
    "first_name": "John",
    "last_name": "Smith",
    "sex": "M",
    "birth_year": 1960,
    "preferred_language": "en",
    "phone": "555-0100",
    "care_manager": "A.",
    "risk_tier": 2,
    "open_gaps": ["CBP"],
    "last_contact_at": None,
    "last_contact_outcome": None,
    "contact_prefs": {"phone": True, "sms": True, "do_not_contact": False},
    "deceased_date": None,
}


def test_birth_year_in_the_future_is_rejected():
    raw = {**_BASE, "birth_year": date.today().year + 1}
    ok, record, failure = validate_member_record(raw, 0)
    assert ok is False
    assert record is None
    assert failure.error_code == "MEMBER_SCHEMA_INVALID"


def test_birth_year_this_year_is_accepted():
    raw = {**_BASE, "birth_year": date.today().year}
    ok, record, failure = validate_member_record(raw, 0)
    assert ok is True
    assert failure is None
    assert record.birth_year == date.today().year


def test_birth_year_too_far_in_the_past_is_rejected():
    raw = {**_BASE, "birth_year": 1899}
    ok, record, failure = validate_member_record(raw, 0)
    assert ok is False
    assert failure.error_code == "MEMBER_SCHEMA_INVALID"


def test_birth_year_plausible_past_value_is_accepted():
    raw = {**_BASE, "birth_year": 1960}
    ok, record, failure = validate_member_record(raw, 0)
    assert ok is True
    assert record.birth_year == 1960
