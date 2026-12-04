from __future__ import annotations

from fastapi import APIRouter

from ..deps import CanRead, SessionDep
from ..quota import usage_snapshot
from ..schemas import UsageOut

router = APIRouter(prefix="/v1", tags=["usage"])


@router.get("/usage", response_model=UsageOut)
def get_usage(principal: CanRead, session: SessionDep) -> UsageOut:
    """This billing period's usage against the plan's limits."""
    return usage_snapshot(session, principal.tenant)
