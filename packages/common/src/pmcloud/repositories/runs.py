from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.orm import Session

from ..models import Run

_IN_FLIGHT = ("queued", "running")


def create(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    run_id: uuid.UUID,
    api_key_id: uuid.UUID | None,
    query: str,
    config: dict[str, Any],
    input_count: int,
) -> Run:
    run = Run(
        id=run_id,
        tenant_id=tenant_id,
        api_key_id=api_key_id,
        query=query,
        config=config,
        input_count=input_count,
    )
    session.add(run)
    session.flush()
    session.refresh(run)
    return run


def get(session: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> Run | None:
    return session.scalars(
        select(Run).where(Run.tenant_id == tenant_id, Run.id == run_id)
    ).one_or_none()


def list_page(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    status: str | None = None,
    before: tuple[datetime, uuid.UUID] | None = None,
) -> list[Run]:
    """Newest first. ``before`` is the (created_at, id) of the last row already seen."""
    stmt = select(Run).where(Run.tenant_id == tenant_id)
    if status is not None:
        stmt = stmt.where(Run.status == status)
    if before is not None:
        stmt = stmt.where(tuple_(Run.created_at, Run.id) < before)
    return list(session.scalars(stmt.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit)))


def in_flight(session: Session, tenant_id: uuid.UUID) -> tuple[int, int]:
    """(runs, claims) currently queued or running: quota already spoken for."""
    row = session.execute(
        select(func.count(Run.id), func.coalesce(func.sum(Run.input_count), 0)).where(
            Run.tenant_id == tenant_id, Run.status.in_(_IN_FLIGHT)
        )
    ).one()
    return int(row[0]), int(row[1])


def _transition(
    session: Session,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    from_statuses: tuple[str, ...],
    values: dict[str, Any],
) -> Run | None:
    """Compare-and-set a run's status. None if it was not in ``from_statuses``."""
    return session.scalars(
        update(Run)
        .where(Run.tenant_id == tenant_id, Run.id == run_id, Run.status.in_(from_statuses))
        .values(**values)
        .returning(Run)
        .execution_options(populate_existing=True)
    ).one_or_none()


def mark_running(session: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> Run | None:
    """Claim a run for execution.

    A run already ``running`` can be re-claimed: that is a job retried after a
    worker died mid-run. Terminal and cancelled runs cannot.
    """
    return _transition(
        session,
        tenant_id,
        run_id,
        from_statuses=_IN_FLIGHT,
        values={"status": "running", "started_at": func.now(), "error": None},
    )


def mark_succeeded(
    session: Session,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    input_count: int,
    accepted: int,
    rejected: int,
    report_key: str,
) -> Run | None:
    """Record a finished run. None if it was cancelled while it ran."""
    return _transition(
        session,
        tenant_id,
        run_id,
        from_statuses=("running",),
        values={
            "status": "succeeded",
            "input_count": input_count,
            "accepted": accepted,
            "rejected": rejected,
            "report_key": report_key,
            "error": None,
            "finished_at": func.now(),
        },
    )


def mark_failed(
    session: Session, tenant_id: uuid.UUID, run_id: uuid.UUID, *, error: str
) -> Run | None:
    return _transition(
        session,
        tenant_id,
        run_id,
        from_statuses=_IN_FLIGHT,
        values={"status": "failed", "error": error, "finished_at": func.now()},
    )


def mark_cancelled(session: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> Run | None:
    """Cancel a queued or running run. None if it had already finished."""
    return _transition(
        session,
        tenant_id,
        run_id,
        from_statuses=_IN_FLIGHT,
        values={"status": "cancelled", "finished_at": func.now()},
    )
