"""The Redis run queue (RQ).

The API enqueues by dotted path so it never imports the worker package.
"""

from __future__ import annotations

import logging
import uuid
from functools import lru_cache

from redis import Redis
from rq import Queue
from rq.command import send_stop_job_command
from rq.exceptions import InvalidJobOperation, NoSuchJobError
from rq.job import Job

from .settings import get_settings

logger = logging.getLogger(__name__)

PROCESS_RUN_JOB = "pm_worker.jobs.process_run"
# RQ's own timeout sits above ours only as a backstop; see pm_worker.jobs.
_FAILURE_TTL_SECONDS = 7 * 24 * 3600


@lru_cache
def get_redis() -> Redis:
    return Redis.from_url(get_settings().redis_url)


def get_queue() -> Queue:
    return Queue(get_settings().queue_name, connection=get_redis())


def enqueue_run(
    *, run_id: uuid.UUID, tenant_id: uuid.UUID, request_id: str | None, timeout_seconds: int
) -> None:
    """Queue a run. The RQ job id is the run id, so a run can be found and cancelled."""
    get_queue().enqueue(
        PROCESS_RUN_JOB,
        kwargs={"run_id": str(run_id), "tenant_id": str(tenant_id), "request_id": request_id},
        job_id=str(run_id),
        job_timeout=timeout_seconds,
        result_ttl=0,
        failure_ttl=_FAILURE_TTL_SECONDS,
    )


def cancel_job(run_id: uuid.UUID) -> None:
    """Best-effort removal of a run's job: dequeue it, or stop it if it is executing.

    The database row is the source of truth for cancellation; this only saves
    the worker from doing work whose result would be discarded anyway.
    """
    connection = get_redis()
    try:
        job = Job.fetch(str(run_id), connection=connection)
    except NoSuchJobError:
        return
    try:
        if job.is_started:
            send_stop_job_command(connection, job.id)
        else:
            job.cancel()
    except (InvalidJobOperation, NoSuchJobError) as exc:
        logger.info("job could not be cancelled", extra={"reason": str(exc)})
