"""``python -m pm_worker``: consume the run queue."""

from __future__ import annotations

import logging

from rq import Worker

from pmcloud.logging import configure_logging
from pmcloud.queue import get_queue, get_redis
from pmcloud.settings import get_settings


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logging.getLogger(__name__).info("worker starting", extra={"queue": settings.queue_name})
    Worker([get_queue()], connection=get_redis()).work(logging_level=settings.log_level.upper())


if __name__ == "__main__":
    main()
