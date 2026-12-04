from __future__ import annotations

import base64
import binascii
import json
import logging
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import Response

from pmcloud import repositories as repo
from pmcloud.models import Run
from pmcloud.queue import cancel_job
from pmcloud.storage import REPORT_FORMATS, ReportNotFound, ReportStore

from ..deps import CanMine, CanRead, SessionDep, StoreDep
from ..errors import ApiError
from ..schemas import ReportFormat, RunList, RunOut, RunStatus

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/runs", tags=["runs"])


def _encode_cursor(run: Run) -> str:
    raw = json.dumps([run.created_at.isoformat(), str(run.id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        created_at, run_id = json.loads(raw)
        return datetime.fromisoformat(created_at), uuid.UUID(run_id)
    except (ValueError, TypeError, binascii.Error):
        raise ApiError("validation_error", "cursor is not valid") from None


def _serialise(run: Run, store: ReportStore) -> RunOut:
    urls = None
    if run.status == "succeeded" and run.report_key:
        urls = {fmt: store.signed_report_url(run.tenant_id, run.id, fmt) for fmt in REPORT_FORMATS}
    return RunOut.from_run(run, urls)


def _not_found() -> ApiError:
    # Another tenant's run and a run that does not exist are indistinguishable.
    return ApiError("not_found", "run not found")


@router.get("", response_model=RunList)
def list_runs(
    principal: CanRead,
    session: SessionDep,
    store: StoreDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
    status: RunStatus | None = None,
) -> RunList:
    """Runs, newest first. Pass ``next_cursor`` back as ``cursor`` for the next page."""
    before = _decode_cursor(cursor) if cursor else None
    rows = repo.runs.list_page(
        session, principal.tenant.id, limit=limit + 1, status=status, before=before
    )
    page, more = rows[:limit], len(rows) > limit
    return RunList(
        data=[_serialise(run, store) for run in page],
        next_cursor=_encode_cursor(page[-1]) if more else None,
    )


@router.get("/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, principal: CanRead, session: SessionDep, store: StoreDep) -> RunOut:
    run = repo.runs.get(session, principal.tenant.id, run_id)
    if run is None:
        raise _not_found()
    return _serialise(run, store)


@router.get("/{run_id}/report")
def get_report(
    run_id: uuid.UUID,
    principal: CanRead,
    session: SessionDep,
    store: StoreDep,
    format: ReportFormat = "json",
) -> Response:
    """The evidence report, rejection log included, as json, md or html."""
    run = repo.runs.get(session, principal.tenant.id, run_id)
    if run is None:
        raise _not_found()
    if run.status != "succeeded" or not run.report_key:
        raise ApiError("not_found", f"no report yet: run is {run.status}")
    try:
        body, content_type = store.get_report(principal.tenant.id, run.id, format)
    except ReportNotFound:
        logger.error("report missing from storage", extra={"run_id": str(run.id)})
        raise ApiError("not_found", "report is no longer available") from None
    return Response(content=body, media_type=content_type)


@router.post("/{run_id}/cancel", response_model=RunOut)
def cancel_run(
    run_id: uuid.UUID, principal: CanMine, session: SessionDep, store: StoreDep
) -> RunOut:
    """Cancel a queued or running run. A cancelled run is never billed."""
    tenant_id = principal.tenant.id
    cancelled = repo.runs.mark_cancelled(session, tenant_id, run_id)
    if cancelled is None:
        run = repo.runs.get(session, tenant_id, run_id)
        if run is None:
            raise _not_found()
        if run.status == "cancelled":
            return _serialise(run, store)
        raise ApiError("validation_error", f"run is already {run.status}", status=409)
    session.commit()
    try:
        cancel_job(run_id)
    except Exception:
        # The row is the source of truth; the worker checks it before billing.
        logger.exception("could not remove job from queue", extra={"run_id": str(run_id)})
    logger.info("run cancelled", extra={"run_id": str(run_id)})
    return _serialise(cancelled, store)
