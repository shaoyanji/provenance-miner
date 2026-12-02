from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from pmcloud import repositories as repo
from pmcloud.db import session_scope
from pmcloud.logging import request_id_var
from pmcloud.queue import get_redis

from ..errors import error_body

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness: the process is up. Touches no dependency."""
    return {"status": "ok"}


def _check_postgres() -> None:
    with session_scope() as session:
        repo.health.ping(session)


def _check_redis() -> None:
    get_redis().ping()


@router.get("/readyz")
def readyz() -> JSONResponse:
    """Readiness: Postgres and Redis both answer."""
    checks: dict[str, str] = {}
    for name, check in (("postgres", _check_postgres), ("redis", _check_redis)):
        try:
            check()
            checks[name] = "ok"
        except Exception:
            logger.exception("readiness check failed", extra={"check": name})
            checks[name] = "unavailable"

    failed = sorted(name for name, state in checks.items() if state != "ok")
    if not failed:
        return JSONResponse({"status": "ready", "checks": checks})
    body = error_body("internal_error", f"not ready: {', '.join(failed)}", request_id_var.get())
    return JSONResponse(body, status_code=503)
