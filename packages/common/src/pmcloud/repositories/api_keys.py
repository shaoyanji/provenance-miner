from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..keys import display_prefix, generate_key, hash_key
from ..models import ApiKey, Tenant

# last_used_at is advisory; do not turn every request into a write.
_TOUCH_INTERVAL = timedelta(minutes=1)


def find_active_by_hash(session: Session, key_hash: str) -> tuple[ApiKey, Tenant] | None:
    """Resolve a key hash to its key and tenant. Revoked keys do not resolve.

    Unscoped by necessity: this is the lookup that *establishes* the tenant.
    """
    row = session.execute(
        select(ApiKey, Tenant)
        .join(Tenant, Tenant.id == ApiKey.tenant_id)
        .where(ApiKey.key_hash == key_hash, ApiKey.revoked_at.is_(None))
    ).one_or_none()
    return (row[0], row[1]) if row else None


def create(
    session: Session, tenant_id: uuid.UUID, *, name: str, scopes: Sequence[str]
) -> tuple[ApiKey, str]:
    """Create a key. Returns the row and the plaintext, which is never stored."""
    plaintext = generate_key()
    key = ApiKey(
        tenant_id=tenant_id,
        name=name,
        prefix=display_prefix(plaintext),
        key_hash=hash_key(plaintext),
        scopes=list(scopes),
    )
    session.add(key)
    session.flush()
    session.refresh(key)
    return key, plaintext


def list_for_tenant(session: Session, tenant_id: uuid.UUID) -> list[ApiKey]:
    return list(
        session.scalars(
            select(ApiKey)
            .where(ApiKey.tenant_id == tenant_id)
            .order_by(ApiKey.created_at.desc(), ApiKey.id)
        )
    )


def revoke(session: Session, tenant_id: uuid.UUID, key_id: uuid.UUID) -> bool:
    """Revoke a key. False if the tenant has no such key. Idempotent."""
    key = session.scalars(
        select(ApiKey).where(ApiKey.tenant_id == tenant_id, ApiKey.id == key_id)
    ).one_or_none()
    if key is None:
        return False
    if key.revoked_at is None:
        session.execute(
            update(ApiKey)
            .where(ApiKey.tenant_id == tenant_id, ApiKey.id == key_id)
            .values(revoked_at=func.now())
        )
    return True


def touch_last_used(session: Session, tenant_id: uuid.UUID, key_id: uuid.UUID) -> None:
    session.execute(
        update(ApiKey)
        .where(
            ApiKey.tenant_id == tenant_id,
            ApiKey.id == key_id,
            (ApiKey.last_used_at.is_(None)) | (ApiKey.last_used_at < func.now() - _TOUCH_INTERVAL),
        )
        .values(last_used_at=func.now())
    )
