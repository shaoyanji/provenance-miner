"""Application factory."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from pmcloud import __version__
from pmcloud.logging import configure_logging
from pmcloud.settings import get_settings

from .errors import install_error_handlers
from .middleware import RequestContextMiddleware
from .routes import billing, health, keys, mine, runs, usage


def _reap_stale_runs() -> None:
    """Fail runs that were committed but never enqueued.

    A run row is committed before its RQ job is enqueued, so a process that
    dies in between leaves a row that will never run and that keeps reserving
    the tenant's quota. Reaping on startup is the cheap half of an outbox: it
    does not retry the run, but it stops the leak and says what happened.
    """
    from pmcloud import repositories as repo
    from pmcloud.db import session_scope

    settings = get_settings()
    try:
        with session_scope() as session:
            count = repo.runs.reap_stale_queued(
                session, older_than_seconds=settings.stale_queued_run_seconds
            )
        if count:
            logging.getLogger(__name__).warning("reaped %d stale queued run(s)", count)
    except Exception:  # never block startup on housekeeping
        logging.getLogger(__name__).exception("stale-run reaper failed")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    # The middleware writes one structured access line per request.
    logging.getLogger("uvicorn.access").disabled = True

    app = FastAPI(
        title="provenance-miner Cloud",
        version=__version__,
        description=(
            "Turns candidate claims into accepted, sourced, scored facts, and returns a "
            "rejection log explaining every claim it dropped and why."
        ),
    )
    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware, max_body_bytes=settings.max_body_bytes)
    _reap_stale_runs()
    for module in (health, mine, runs, keys, usage, billing):
        app.include_router(module.router)
    return app


app = create_app()
