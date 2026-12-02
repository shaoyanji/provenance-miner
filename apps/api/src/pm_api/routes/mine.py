from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter

from pmcloud import repositories as repo
from pmcloud.logging import log_context, request_id_var
from pmcloud.pipeline_config import build_pipeline_config
from pmcloud.plans import billing_period, limits_for, next_period
from pmcloud.queue import enqueue_run
from pmcloud.settings import get_settings
from pmcloud.ssrf import SSRFError, validate_url

from ..deps import CanMine, SessionDep, StoreDep
from ..errors import ApiError
from ..schemas import MineAccepted, MineRequest

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["mine"])


def _check_quota(session: SessionDep, tenant_id: uuid.UUID, plan: str, new_claims: int) -> None:
    """Refuse the run if this period's quota is spent.

    Runs that are queued or running count as already spent; otherwise a burst
    of submissions could all pass the check before any of them bills.
    """
    limits = limits_for(plan)
    period = billing_period()
    used = repo.usage.totals(session, tenant_id, period)
    pending_runs, pending_claims = repo.runs.in_flight(session, tenant_id)
    resets = next_period(period).isoformat()

    if limits.runs_per_month is not None and used["run"] + pending_runs >= limits.runs_per_month:
        raise ApiError(
            "quota_exceeded",
            f"the {plan} plan allows {limits.runs_per_month} runs per month; "
            f"quota resets on {resets}",
        )
    if limits.claims_per_month is not None:
        claims = used["claim"] + pending_claims
        if claims + new_claims > limits.claims_per_month or claims >= limits.claims_per_month:
            raise ApiError(
                "quota_exceeded",
                f"the {plan} plan allows {limits.claims_per_month} claims per month "
                f"({claims} used or in flight, {new_claims} requested); quota resets on {resets}",
            )


@router.post("/mine", status_code=201, response_model=MineAccepted)
def start_run(
    body: MineRequest, principal: CanMine, session: SessionDep, store: StoreDep
) -> MineAccepted:
    """Start a mine run. Returns immediately; poll ``poll_url`` for the result."""
    settings = get_settings()
    tenant = principal.tenant

    candidates = body.candidates or []
    if len(candidates) > settings.max_candidates_per_run:
        raise ApiError(
            "validation_error",
            f"at most {settings.max_candidates_per_run} candidates per run",
        )

    urls: list[str] = []
    if body.source is not None:
        if not limits_for(tenant.plan).url_sources:
            raise ApiError(
                "plan_required",
                "fetching from 'source.urls' requires a paid plan; "
                "send 'candidates' instead or upgrade",
            )
        urls = body.source.urls
        if len(urls) > settings.max_source_urls_per_run:
            raise ApiError(
                "validation_error",
                f"at most {settings.max_source_urls_per_run} source urls per run",
            )

    for field, url in [("source.urls", u) for u in urls] + (
        [("webhook_url", body.webhook_url)] if body.webhook_url else []
    ):
        try:
            validate_url(url)
        except SSRFError as exc:
            raise ApiError("validation_error", f"{field}: {exc}") from None

    config = body.config.model_dump(exclude_none=True)
    try:
        build_pipeline_config(config)
    except (ValueError, TypeError) as exc:
        raise ApiError("validation_error", f"config: {exc}") from None

    # A URL run has no candidates yet, but each page can yield up to
    # `max_claims_per_page` claims. Reserving zero would let a burst of pending
    # URL runs slip past the monthly claim cap entirely, because in_flight()
    # sums input_count and that would be 0 for every one of them.
    reserved_claims = len(candidates)
    if urls:
        reserved_claims = max(
            reserved_claims,
            len(urls) * settings.max_claims_per_page,
        )

    # Serialise this tenant's submissions so the quota check cannot be raced.
    repo.tenants.lock(session, tenant.id)
    _check_quota(session, tenant.id, tenant.plan, reserved_claims)

    run_id = uuid.uuid4()
    with log_context(run_id=str(run_id)):
        store.put_input(
            tenant.id,
            run_id,
            {
                "query": body.query,
                "candidates": [c.model_dump() for c in candidates],
                "source": {"urls": urls} if body.source is not None else None,
                "known": body.known,
                "webhook_url": body.webhook_url,
            },
        )
        repo.runs.create(
            session,
            tenant.id,
            run_id=run_id,
            api_key_id=principal.key.id,
            query=body.query,
            config=config,
            input_count=reserved_claims,
        )
        # The row must be visible to the worker before the job is.
        session.commit()

        try:
            enqueue_run(
                run_id=run_id,
                tenant_id=tenant.id,
                request_id=request_id_var.get(),
                timeout_seconds=settings.run_timeout_seconds,
            )
        except Exception:
            logger.exception("enqueue failed")
            repo.runs.mark_failed(session, tenant.id, run_id, error="could not be queued")
            session.commit()
            raise ApiError("internal_error", "the run could not be queued; retry") from None

        logger.info(
            "run queued",
            extra={
                "input_count": len(candidates),
                "reserved_claims": reserved_claims,
                "urls": len(urls),
            },
        )
    return MineAccepted(id=run_id, status="queued", poll_url=f"/v1/runs/{run_id}")
