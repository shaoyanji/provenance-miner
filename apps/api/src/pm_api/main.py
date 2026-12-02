"""Application factory."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from pmcloud import __version__
from pmcloud.logging import configure_logging
from pmcloud.settings import get_settings

from .errors import install_error_handlers
from .middleware import RequestContextMiddleware
from .routes import health, keys, mine, runs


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
    for module in (health, mine, runs, keys):
        app.include_router(module.router)
    return app


app = create_app()
