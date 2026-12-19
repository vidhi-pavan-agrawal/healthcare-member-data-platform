"""Integration test fixtures: spin up a dedicated test schema against the
same Postgres instance used for local dev (docker-compose), creating/
dropping a per-test-session database so tests never collide with dev data."""

import os
import uuid

import psycopg
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

TEST_DB_NAME = "healthcare_mdm_test"
ADMIN_DSN = os.environ.get("TEST_ADMIN_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/postgres")
TEST_DATABASE_URL = f"postgresql+psycopg://postgres:postgres@localhost:5432/{TEST_DB_NAME}"


@pytest.fixture(scope="session", autouse=True)
def _test_database():
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB_NAME}")
            cur.execute(f"CREATE DATABASE {TEST_DB_NAME}")

    os.environ["DATABASE_URL"] = TEST_DATABASE_URL

    from app.models import Base

    engine = create_engine(TEST_DATABASE_URL)
    Base.metadata.create_all(engine)
    yield
    engine.dispose()


@pytest.fixture()
def db_session():
    engine = create_engine(TEST_DATABASE_URL)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture()
def tenant_id(db_session):
    from app.models import Tenant

    tenant = Tenant(slug=f"test-tenant-{uuid.uuid4().hex[:8]}", name="Test Tenant")
    db_session.add(tenant)
    db_session.commit()
    return tenant.id
