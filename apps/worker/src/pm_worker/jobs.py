"""The run job: the loop in docs/SAAS-SPEC.md section 8.

    mark running → build PipelineConfig → gather candidates → run Pipeline
    → write the report bundle → update the run row + append usage events

Three properties matter more than the happy path:

* **Idempotent.** Usage events are inserted ``ON CONFLICT (run_id, kind) DO
  NOTHING`` in the same transaction that marks the run succeeded, so a retried
  job cannot double-bill and a run is never billed without a report.
* **Bounded.** RQ raises ``JobTimeoutException`` inside the job once the run's
  time limit passes; the run is marked failed with a message saying so.
* **Failures do not bill.** No usage is written unless the run succeeded.
"""

from __future__ import annotations

import logging
import time
import uuid

from rq import get_current_job
from rq.timeouts import JobTimeoutException

from pmcloud import repositories as repo
from pmcloud.db import session_scope
from pmcloud.logging import log_context
from pmcloud.pipeline_config import build_pipeline_config
from pmcloud.plans import billing_period
from pmcloud.settings import get_settings
from pmcloud.storage import get_report_store
from provminer import Gate, MiningReport, Pipeline, Rejection, RejectionReason, render_html

from .sources import Gathered, candidates_from_input, fetch_candidates

logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 500


def _record_fetch_errors(report: MiningReport, gathered: Gathered) -> None:
    """A URL that yielded nothing is a rejection, not a silent gap."""
    for err in gathered.errors:
        report.rejections.append(
            Rejection(
                claim=f"(nothing extracted from {err.url})",
                reason=RejectionReason.UNVERIFIABLE,
                gate=Gate.INGEST,
                detail=err.reason,
                source_url=err.url,
            )
        )


def _fail(tenant_id: uuid.UUID, run_id: uuid.UUID, error: str) -> None:
    with session_scope() as session:
        failed = repo.runs.mark_failed(session, tenant_id, run_id, error=error[:_MAX_ERROR_LENGTH])
    if failed is not None:
        logger.error("run failed", extra={"error": error[:_MAX_ERROR_LENGTH]})


def _execute(tenant_id: uuid.UUID, run_id: uuid.UUID) -> None:
    settings = get_settings()
    store = get_report_store()

    with session_scope() as session:
        run = repo.runs.mark_running(session, tenant_id, run_id)
    if run is None:
        # Cancelled before we got to it, already finished, or not ours.
        logger.info("run skipped: not queued")
        return
    logger.info("run started")
    started = time.monotonic()

    config = build_pipeline_config(run.config)
    payload = store.get_input(tenant_id, run_id)
    source = payload.get("source")
    if source:
        gathered = fetch_candidates(source["urls"], run.query, tenant_id, settings)
    else:
        gathered = Gathered(candidates_from_input(payload.get("candidates") or []))

    report = Pipeline(run.query, config).run(gathered.candidates, payload.get("known") or [])
    _record_fetch_errors(report, gathered)

    accepted, rejected = len(report.evidence), len(report.rejections)
    report_key = store.put_report_bundle(
        tenant_id,
        run_id,
        md=report.to_markdown(),
        json_text=report.to_json(),
        html=render_html(report),
    )

    period = billing_period()
    with session_scope() as session:
        finished = repo.runs.mark_succeeded(
            session,
            tenant_id,
            run_id,
            input_count=len(gathered.candidates),
            accepted=accepted,
            rejected=rejected,
            report_key=report_key,
        )
        if finished is None:
            logger.info("run was cancelled while running; result discarded, nothing billed")
            return
        usage = {"run": 1, "claim": accepted + rejected, "fetch": gathered.fetched}
        for kind, quantity in usage.items():
            if quantity > 0:
                repo.usage.record(
                    session, tenant_id, run_id=run_id, kind=kind, quantity=quantity, period=period
                )

    logger.info(
        "run succeeded",
        extra={
            "accepted": accepted,
            "rejected": rejected,
            "fetched": gathered.fetched,
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        },
    )


def process_run(run_id: str, tenant_id: str, request_id: str | None = None) -> None:
    """RQ entrypoint. Never raises for a run-level failure: the run row records it."""
    run_uuid, tenant_uuid = uuid.UUID(run_id), uuid.UUID(tenant_id)
    with log_context(run_id=run_id, tenant_id=tenant_id, request_id=request_id):
        try:
            _execute(tenant_uuid, run_uuid)
        except JobTimeoutException:
            job = get_current_job()
            limit = job.timeout if job is not None else get_settings().run_timeout_seconds
            _fail(tenant_uuid, run_uuid, f"run exceeded the hard time limit of {limit}s")
        except Exception as exc:
            logger.exception("run crashed")
            _fail(tenant_uuid, run_uuid, f"{type(exc).__name__}: {exc}")
