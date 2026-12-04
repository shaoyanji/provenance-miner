from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models import UsageEvent

KINDS = ("run", "claim", "fetch")


def record(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    run_id: uuid.UUID,
    kind: str,
    quantity: int,
    period: date,
) -> bool:
    """Append one usage event. Idempotent on ``(run_id, kind)``.

    Returns False when the event already existed, which is what happens when a
    job is retried: the unique index makes double-billing impossible rather
    than merely unlikely.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown usage kind {kind!r}")
    result = session.execute(
        insert(UsageEvent)
        .values(tenant_id=tenant_id, run_id=run_id, kind=kind, quantity=quantity, period=period)
        .on_conflict_do_nothing(index_elements=["run_id", "kind"])
        .returning(UsageEvent.id)
    )
    return result.first() is not None


def totals(session: Session, tenant_id: uuid.UUID, period: date) -> dict[str, int]:
    """Billed quantity per kind for one tenant in one billing period."""
    rows = session.execute(
        select(UsageEvent.kind, func.coalesce(func.sum(UsageEvent.quantity), 0))
        .where(UsageEvent.tenant_id == tenant_id, UsageEvent.period == period)
        .group_by(UsageEvent.kind)
    ).all()
    out = dict.fromkeys(KINDS, 0)
    out.update({kind: int(total) for kind, total in rows})
    return out


def list_for_run(session: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> list[UsageEvent]:
    return list(
        session.scalars(
            select(UsageEvent)
            .where(UsageEvent.tenant_id == tenant_id, UsageEvent.run_id == run_id)
            .order_by(UsageEvent.id)
        )
    )
