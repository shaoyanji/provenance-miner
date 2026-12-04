"""Structured JSON logging.

One JSON object per line. ``request_id``, ``tenant_id`` and ``run_id`` are
carried in context variables so every log line emitted while handling a request
or a run is attributable without each call site passing them along.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
tenant_id_var: ContextVar[str | None] = ContextVar("tenant_id", default=None)
run_id_var: ContextVar[str | None] = ContextVar("run_id", default=None)

_CONTEXT = {"request_id": request_id_var, "tenant_id": tenant_id_var, "run_id": run_id_var}

# Attributes every LogRecord has; anything else was passed via ``extra=``.
_RESERVED = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for name in _CONTEXT:
            payload[name] = getattr(record, name, None)
        for key, value in vars(record).items():
            if key not in _RESERVED and key not in _CONTEXT and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


_base_record_factory = logging.getLogRecordFactory()


def _record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    """Stamp the ids on the record when it is created, in the caller's context.

    Reading them at format time instead would lose them whenever a handler
    formats on another thread or after the context has been left.
    """
    record = _base_record_factory(*args, **kwargs)
    for name, var in _CONTEXT.items():
        setattr(record, name, var.get())
    return record


logging.setLogRecordFactory(_record_factory)


def configure_logging(level: str = "INFO") -> None:
    """Route every logger through one JSON handler on stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "rq.worker", "rq"):
        lib_logger = logging.getLogger(name)
        lib_logger.handlers[:] = []
        lib_logger.propagate = True


@contextmanager
def log_context(
    *, request_id: str | None = None, tenant_id: str | None = None, run_id: str | None = None
) -> Iterator[None]:
    """Bind ids to every log line emitted inside the block."""
    tokens = [
        (var, var.set(value))
        for var, value in (
            (request_id_var, request_id),
            (tenant_id_var, tenant_id),
            (run_id_var, run_id),
        )
        if value is not None
    ]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
