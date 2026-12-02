from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Tenant


def create(session: Session, *, name: str, slug: str, plan: str = "free") -> Tenant:
    tenant = Tenant(name=name, slug=slug, plan=plan)
    session.add(tenant)
    session.flush()
    session.refresh(tenant)
    return tenant


def find_by_slug(session: Session, slug: str) -> Tenant | None:
    return session.scalars(select(Tenant).where(Tenant.slug == slug)).one_or_none()


def get(session: Session, tenant_id: uuid.UUID) -> Tenant | None:
    return session.scalars(select(Tenant).where(Tenant.id == tenant_id)).one_or_none()


def lock(session: Session, tenant_id: uuid.UUID) -> Tenant | None:
    """Row-lock a tenant until the transaction ends.

    Serialises quota check-then-insert so two concurrent submissions cannot
    both squeeze past the same limit.
    """
    return session.scalars(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update()
    ).one_or_none()
