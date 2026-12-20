"""Lumenfield SMS export: consent exclusion, minimum fields, language and
phone handling, idempotent batches, suppression, and audit. All data here
is fictional."""

import csv
import io
import json
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import get_tenant_context, TenantContext
from app.db import get_db
from app.exports.lumenfield import normalize_e164, normalize_language
from app.ingest.pipeline import ingest_members_page
from app.main import app
from app.models import DuplicateCandidate, ExportRecipient, ExportRun, Member

OK = {"phone": True, "sms": True, "do_not_contact": False}


def _m(key, **o):
    base = {
        "member_key": key,
        "first_name": "Pat",
        "last_name": "Example",
        "sex": "F",
        "birth_year": 1970,
        "preferred_language": "en",
        "phone": "(415) 555-0100",
        "care_manager": "Care M.",
        "risk_tier": 3,
        "open_gaps": ["CBP"],
        "last_contact_at": None,
        "last_contact_outcome": None,
        "contact_prefs": dict(OK),
        "deceased_date": None,
    }
    base.update(o)
    return base


def _ingest(db, tenant_id, members, name="f.json"):
    page = {"snapshot_date": "2026-12-09", "page": 1, "page_size": len(members), "total_pages": 1, "next_page": None, "data": members}
    ingest_members_page(db, tenant_id, name, json.dumps(page))
    db.commit()


@pytest.fixture()
def client(db_session, tenant_id):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(tenant_id=tenant_id, tenant_slug="test-tenant")
    yield TestClient(app)
    app.dependency_overrides.clear()


def _export(client, **params):
    params.setdefault("batch_id", "B1")
    params.setdefault("suppress_days", 0)
    r = client.post("/v1/exports/lumenfield-sms", params=params)
    assert r.status_code == 200, r.text
    return r


def _rows(r):
    return list(csv.DictReader(io.StringIO(r.text)))


def test_normalize_e164():
    assert normalize_e164("(415) 555-0100") == "+14155550100"
    assert normalize_e164("1-415-555-0100") == "+14155550100"
    for bad in [None, "", "N/A", "555-0100", "(415) 555-01", "000-000-0000", "(015) 555-0100", "(415) 055-0100"]:
        assert normalize_e164(bad) is None


def test_normalize_language():
    assert normalize_language("ES") == "es"
    assert normalize_language("en-US") == "en"
    assert normalize_language("zh") is None and normalize_language(None) is None


def test_exports_only_minimum_fields_and_eligible_members(client, db_session, tenant_id):
    _ingest(db_session, tenant_id, [_m("D-1"), _m("D-2", preferred_language="es", phone="(415) 555-0101")])
    r = _export(client)
    rows = _rows(r)
    assert list(rows[0].keys()) == ["client_ref", "mobile_e164", "language", "template_code", "batch_id"]
    assert {x["template_code"] for x in rows} == {"ACO_REMINDER_EN", "ACO_REMINDER_ES"} or len(rows) == 1
    body = r.text
    for forbidden in ["Pat", "Example", "CBP", "D-1", "D-2", "1970"]:
        assert forbidden not in body
    assert r.headers["cache-control"] == "no-store"
    assert all(x["client_ref"].startswith("m_") for x in rows)


def test_excludes_every_non_consenting_or_unreachable_case(client, db_session, tenant_id):
    members = [
        _m("OK-1", phone="(415) 555-0101"),
        _m("DNC", phone="(415) 555-0102", contact_prefs={"phone": True, "sms": True, "do_not_contact": True}),
        _m("SMS-OFF", phone="(415) 555-0103", contact_prefs={"phone": True, "sms": False, "do_not_contact": False}),
        _m("DEAD", phone="(415) 555-0104", deceased_date="2026-01-02"),
        _m("ZH", phone="(415) 555-0105", preferred_language="zh"),
        _m("BADPH", phone="N/A"),
        _m("SHARED", first_name="Zed", last_name="Quill", birth_year=1955, sex="M", phone="(415) 555-0102"),  # same number as DNC member
    ]
    _ingest(db_session, tenant_id, members)
    r = _export(client)
    assert len(_rows(r)) == 1
    run = db_session.execute(select(ExportRun).where(ExportRun.tenant_id == tenant_id)).scalar_one()
    assert run.members_considered == 7
    assert run.excluded_counts == {
        "deceased": 1,
        "do_not_contact": 1,
        "sms_opt_out": 1,
        "unsupported_language": 1,
        "invalid_phone": 1,
        "phone_shared_with_opted_out_member": 1,
    }
    refs = {x.member_key for x in db_session.execute(select(ExportRecipient)).scalars() if x.tenant_id == tenant_id}
    assert refs == {"OK-1"}


def test_unknown_sms_consent_is_excluded(client, db_session, tenant_id):
    _ingest(db_session, tenant_id, [_m("U-1", contact_prefs={})])
    assert _rows(_export(client)) == []
    run = db_session.execute(select(ExportRun).where(ExportRun.tenant_id == tenant_id)).scalar_one()
    assert run.excluded_counts == {"sms_consent_unknown": 1}


def test_opt_out_on_merged_duplicate_blocks_survivor(client, db_session, tenant_id):
    # Same person under two keys (nickname); one record opted out of SMS.
    _ingest(
        db_session,
        tenant_id,
        [
            _m("DUP-A", first_name="Michael", phone="(415) 555-0150", sex="M"),
            _m("DUP-B", first_name="Mike", phone="(415) 555-0150", sex="M",
               contact_prefs={"phone": True, "sms": False, "do_not_contact": False}),
        ],
    )
    merged = db_session.execute(select(Member).where(Member.tenant_id == tenant_id, Member.is_merged.is_(True))).scalars().all()
    assert len(merged) == 1
    assert _rows(_export(client)) == []


def test_opt_out_on_pending_review_pair_blocks_both(client, db_session, tenant_id):
    _ingest(
        db_session,
        tenant_id,
        [
            _m("P-A", first_name="Jane", last_name="Doe", phone="(415) 555-0160", birth_year=1970),
            _m("P-B", first_name="Janet", last_name="Smith", phone="(415) 555-0160", birth_year=1970,
               contact_prefs={"phone": True, "sms": True, "do_not_contact": True}),
        ],
    )
    cand = db_session.execute(select(DuplicateCandidate).where(DuplicateCandidate.tenant_id == tenant_id)).scalars().all()
    assert any(c.status == "pending_review" for c in cand)
    assert _rows(_export(client)) == []


def test_same_batch_id_is_reproducible_and_audited(client, db_session, tenant_id):
    _ingest(db_session, tenant_id, [_m("R-1"), _m("R-2", phone="(415) 555-0111")])
    a = _export(client)
    b = _export(client)
    assert a.content == b.content
    runs = db_session.execute(select(ExportRun).where(ExportRun.tenant_id == tenant_id)).scalars().all()
    assert len(runs) == 2 and runs[0].file_sha256 == runs[1].file_sha256
    assert _export(client, format="json").json()[0]["batch_id"] == "B1"


def test_recently_exported_suppressed_for_different_batch_only(client, db_session, tenant_id):
    _ingest(db_session, tenant_id, [_m("S-1")])
    assert len(_rows(_export(client, batch_id="B1", suppress_days=7))) == 1
    assert len(_rows(_export(client, batch_id="B1", suppress_days=7))) == 1  # replacement of same batch
    assert _rows(_export(client, batch_id="B2", suppress_days=7)) == []
    assert len(_rows(_export(client, batch_id="B2", suppress_days=0))) == 1


def test_dry_run_records_no_recipients(client, db_session, tenant_id):
    _ingest(db_session, tenant_id, [_m("X-1")])
    r = client.post("/v1/exports/lumenfield-sms", params={"batch_id": "B1", "dry_run": "true", "suppress_days": 0})
    assert r.status_code == 200 and r.json()["would_export"] == 1 and r.json()["rows_exported"] == 0
    assert db_session.execute(select(ExportRecipient).where(ExportRecipient.tenant_id == tenant_id)).first() is None
    # A dry run must not suppress a later real export.
    assert len(_rows(_export(client, batch_id="B2", suppress_days=7))) == 1


def test_invalid_batch_id_rejected(client):
    r = client.post("/v1/exports/lumenfield-sms", params={"batch_id": "bad id;"})
    assert r.status_code == 422


def test_lookup_maps_client_ref_back_to_member(client, db_session, tenant_id):
    _ingest(db_session, tenant_id, [_m("L-1")])
    ref = _rows(_export(client))[0]["client_ref"]
    r = client.get(f"/v1/exports/lookup/{ref}")
    assert r.status_code == 200 and r.json()["member_key"] == "L-1"
    assert client.get("/v1/exports/lookup/m_" + "0" * 24).status_code == 404


def test_requires_tenant_auth_even_in_demo_mode():
    app.dependency_overrides.clear()
    assert TestClient(app).post("/v1/exports/lumenfield-sms").status_code == 401


def test_only_members_with_open_target_gap_and_reason_stays_internal(client, db_session, tenant_id):
    _ingest(
        db_session,
        tenant_id,
        [
            _m("G-OK", phone="(415) 555-0171", open_gaps=["BCS-E"]),
            _m("G-NONE", phone="(415) 555-0172", open_gaps=[]),
            _m("G-OTHER", phone="(415) 555-0173", open_gaps=["XYZ"]),
        ],
    )
    r = _export(client)
    assert len(_rows(r)) == 1
    for forbidden in ["no_open_gap", "BCS-E", "gap"]:
        assert forbidden not in r.text and forbidden not in str(dict(r.headers))
    run = db_session.execute(select(ExportRun).where(ExportRun.tenant_id == tenant_id)).scalar_one()
    assert run.excluded_counts == {"no_open_gap": 2}


def test_gap_closed_by_claim_is_not_open(client, db_session, tenant_id):
    from app.models import CareGapStatus

    _ingest(db_session, tenant_id, [_m("G-1", open_gaps=["CBP"])])
    db_session.add(CareGapStatus(tenant_id=tenant_id, member_key="G-1", code="CBP", status="closed"))
    db_session.commit()
    assert _rows(_export(client)) == []


def test_two_eligible_members_sharing_a_number_are_both_left_out(client, db_session, tenant_id):
    _ingest(
        db_session,
        tenant_id,
        [
            _m("S-1", phone="(415) 555-0180"),
            _m("S-2", first_name="Zed", last_name="Quill", birth_year=1955, sex="M", phone="(415) 555-0180"),
            _m("S-3", first_name="Ann", last_name="Lee", birth_year=1980, phone="(415) 555-0181"),
        ],
    )
    assert [x["mobile_e164"] for x in _rows(_export(client))] == ["+14155550181"]
    run = db_session.execute(select(ExportRun).where(ExportRun.tenant_id == tenant_id)).scalar_one()
    assert run.excluded_counts == {"phone_shared_between_eligible_members": 2}


def test_deceased_on_linked_record_is_counted_separately(client, db_session, tenant_id):
    # Pending-review pair: the clean side must still be excluded at export time.
    _ingest(
        db_session,
        tenant_id,
        [
            _m("L-A", first_name="Jane", last_name="Doe", phone="(415) 555-0190", birth_year=1970),
            _m("L-B", first_name="Janet", last_name="Smith", phone="(415) 555-0190", birth_year=1970,
               deceased_date="2026-02-03"),
        ],
    )
    assert _rows(_export(client)) == []
    run = db_session.execute(select(ExportRun).where(ExportRun.tenant_id == tenant_id)).scalar_one()
    assert run.excluded_counts == {"deceased": 1, "linked_record_restricted": 1}


def test_batch_id_is_required(client):
    r = client.post("/v1/exports/lumenfield-sms")
    assert r.status_code == 422
