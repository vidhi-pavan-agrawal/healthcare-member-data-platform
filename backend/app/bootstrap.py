"""Run once on deploy/startup (after migrations): ensures the default tenant
and its API key exist, then synchronously ingests the bundled Coastal Bend
export files so a freshly deployed instance already has data — without
needing a separate upload step. Idempotent: safe to run on every boot."""

from __future__ import annotations

import os

from sqlalchemy import select

from app.auth import hash_api_key
from app.config import settings
from app.db import SessionLocal
from app.ingest.pipeline import ingest_members_page, ingest_claims_file
from app.logging_conf import configure_logging, get_logger
from app.models import Tenant, ApiKey

configure_logging()
logger = get_logger("bootstrap")


def ensure_default_tenant(db) -> Tenant:
    tenant = db.execute(select(Tenant).where(Tenant.slug == settings.default_tenant_slug)).scalar_one_or_none()
    if tenant is None:
        tenant = Tenant(slug=settings.default_tenant_slug, name="Coastal Bend Physician Alliance ACO")
        db.add(tenant)
        db.flush()
        logger.info("tenant_created", tenant_slug=tenant.slug)

    key_hash = hash_api_key(settings.default_tenant_api_key)
    existing_key = db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash)).scalar_one_or_none()
    if existing_key is None:
        db.add(ApiKey(tenant_id=tenant.id, key_hash=key_hash, label="default"))
        logger.info("api_key_created", tenant_slug=tenant.slug)
    db.commit()
    return tenant


def ingest_bundled_files(tenant_id) -> None:
    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # .../backend
    base_dir = settings.data_dir if os.path.isabs(settings.data_dir) else os.path.normpath(
        os.path.join(backend_dir, settings.data_dir)
    )

    files = [
        ("members_page_1.json", "members_page"),
        ("members_page_2.json", "members_page"),
        ("members_page_3.json", "members_page"),
        ("recent_claims.json", "claims"),
    ]
    for file_name, kind in files:
        path = os.path.join(base_dir, file_name)
        if not os.path.exists(path):
            logger.error("bootstrap_file_missing", file_name=file_name)
            continue
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
        db = SessionLocal()
        try:
            if kind == "members_page":
                result = ingest_members_page(db, tenant_id, file_name, content)
            else:
                result = ingest_claims_file(db, tenant_id, file_name, content)
            logger.info(
                "bootstrap_ingest_result",
                file_name=file_name,
                skipped=result.skipped,
                accepted=result.accepted,
                rejected=result.rejected,
            )
        finally:
            db.close()


def main() -> None:
    db = SessionLocal()
    try:
        tenant = ensure_default_tenant(db)
        tenant_id = tenant.id
    finally:
        db.close()
    ingest_bundled_files(tenant_id)
    logger.info("bootstrap_complete")


if __name__ == "__main__":
    main()
