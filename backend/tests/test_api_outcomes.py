"""API-level tests for consent/deceased enforcement on the outreach-outcome
endpoint, using FastAPI's dependency override to inject the test DB session
and a fixed tenant context (bypassing real API-key hashing/lookup)."""

import json

import pytest
from fastapi.testclient import TestClient

from app.auth import get_tenant_context, TenantContext
from app.db import get_db
from app.ingest.pipeline import ingest_members_page
from app.main import app


MEMBERS_PAGE_TEMPLATE = {
    "snapshot_date": "2026-12-09",
    "page": 1,
    "page_size": 2,
    "total_pages": 1,
    "next_page": None,
    "data": [
        {
            "member_key": "SYN-M-2001",
            "first_name": "Carla",
            "last_name": "Nguyen",
            "sex": "F",
            "birth_year": 1965,
            "preferred_language": "en",
            "phone": "555-0200",
            "care_manager": "Brooks T.",
            "risk_tier": 2,
            "open_gaps": ["CBP"],
            "last_contact_at": None,
            "last_contact_outcome": None,
            "contact_prefs": {"phone": True, "sms": False, "do_not_contact": True},
            "deceased_date": None,
        },
        {
            "member_key": "SYN-M-2002",
            "first_name": "Derek",
            "last_name": "Olsen",
            "sex": "M",
            "birth_year": 1958,
            "preferred_language": "en",
            "phone": "555-0201",
            "care_manager": "Brooks T.",
            "risk_tier": 2,
            "open_gaps": ["CBP"],
            "last_contact_at": None,
            "last_contact_outcome": None,
            "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
            "deceased_date": None,
        },
    ],
}


@pytest.fixture()
def client(db_session, tenant_id):
    ingest_members_page(db_session, tenant_id, "api_test_page.json", json.dumps(MEMBERS_PAGE_TEMPLATE))

    def override_get_db():
        yield db_session

    def override_tenant():
        return TenantContext(tenant_id=tenant_id, tenant_slug="test-tenant")

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_tenant_context] = override_tenant
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_outcome_blocked_for_opted_out_member(client):
    resp = client.post("/v1/members/SYN-M-2001/outcomes", json={"outcome": "reached"})
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "contact_not_permitted"


def test_outcome_allowed_for_eligible_member(client):
    resp = client.post("/v1/members/SYN-M-2002/outcomes", json={"outcome": "reached", "channel": "phone"})
    assert resp.status_code == 201
    assert "id" in resp.json()


def test_member_lookup_returns_derived_care_gaps_field(client):
    resp = client.get("/v1/members/SYN-M-2002")
    assert resp.status_code == 200
    body = resp.json()
    assert body["member_key"] == "SYN-M-2002"
    assert "derived_care_gaps" in body


def test_member_not_found_returns_404(client):
    resp = client.get("/v1/members/SYN-M-DOES-NOT-EXIST")
    assert resp.status_code == 404
