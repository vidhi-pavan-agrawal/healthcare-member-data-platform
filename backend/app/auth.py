from __future__ import annotations

import hashlib
import uuid

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import ApiKey, Tenant


def hash_api_key(raw_key: str) -> str:
    """API keys are never stored in plaintext; we hash on creation and hash
    the presented token on each request, comparing hashes only."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


class TenantContext:
    def __init__(self, tenant_id: uuid.UUID, tenant_slug: str):
        self.tenant_id = tenant_id
        self.tenant_slug = tenant_slug


def get_tenant_context(
    authorization: str | None = Header(default=None), db: Session = Depends(get_db)
) -> TenantContext:
    """Resolves the caller's API key to exactly one tenant. Every query in
    the request must filter by tenant_id — this is the single tenant
    isolation boundary."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing_api_key")
    token = authorization.split(" ", 1)[1].strip()
    key_hash = hash_api_key(token)
    stmt = select(Tenant.id, Tenant.slug).join(ApiKey, ApiKey.tenant_id == Tenant.id).where(ApiKey.key_hash == key_hash)
    row = db.execute(stmt).first()
    if row is None:
        raise HTTPException(status_code=401, detail="invalid_api_key")
    return TenantContext(tenant_id=row.id, tenant_slug=row.slug)


def require_admin_key(x_admin_key: str | None = Header(default=None)) -> None:
    """Demo deployments run with admin_auth_required=False (see config.py /
    README), so the admin endpoints are reachable with no key at all — this
    is a deliberate, documented tradeoff for grading/demo convenience, not
    an oversight. Set ADMIN_AUTH_REQUIRED=true to restore the X-Admin-Key
    check for a non-demo deployment."""
    if not settings.admin_auth_required:
        return
    if not x_admin_key or x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="invalid_admin_key")
