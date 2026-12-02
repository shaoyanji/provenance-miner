from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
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


def _stale_queued(session: Session, *, older_than_seconds: int, limit: int = 500) -> list[Run]:
    """Runs left ``queued`` long enough that no job can still be coming.

    A run row is committed before its RQ job is enqueued, so a process that
    dies in between leaves a row that will never be picked up and that keeps
    reserving quota forever. These are the rows this returns.

    The cutoff is computed in Python rather than as a SQL ``interval`` so the
    query stays portable and the comparison is a plain timestamp.
    """
    cutoff = datetime.now(UTC) - timedelta(seconds=int(older_than_seconds))
    return list(
        session.scalars(
            select(Run)
            .where(Run.status == "queued", Run.created_at < cutoff)
            .order_by(Run.created_at)
            .limit(limit)
        )
    )


def reap_stale_queued(session: Session, *, older_than_seconds: int) -> int:
    """Fail every run that was committed but never enqueued. Returns the count.

    The run is marked failed rather than retried: without an outbox there is no
    record of the original request beyond the stored input, and a failed run is
    honest about what happened while a stuck queued run silently eats quota.
    """
    stale = _stale_queued(session, older_than_seconds=older_than_seconds)
    for run in stale:
        _transition(
            session,
            run.tenant_id,
            run.id,
            from_statuses=("queued",),
            values={
                "status": "failed",
                "error": "the run was never queued (the API exited before enqueue)",
                "finished_at": func.now(),
            },
        )
    return len(stale)
