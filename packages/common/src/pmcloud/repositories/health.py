from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session


def ping(session: Session) -> None:
    """Round-trip to Postgres. Raises if the database is unreachable."""
    session.execute(text("SELECT 1"))
