"""FastAPI dependencies: database session, authentication, scopes."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from pmcloud import repositories as repo
from pmcloud.db import new_session
from pmcloud.keys import KEY_PREFIX, hash_key, hashes_match
from pmcloud.logging import tenant_id_var
from pmcloud.models import ApiKey, Tenant
from pmcloud.storage import ReportStore, get_report_store

from .errors import ApiError

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def get_session() -> Iterator[Session]:
    """One session per request: commit on success, roll back on error."""
    session = new_session()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]
StoreDep = Annotated[ReportStore, Depends(get_report_store)]


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. ``tenant.id`` is what every repository call is scoped by."""

    tenant: Tenant
    key: ApiKey

    def has_scope(self, scope: str) -> bool:
        return scope in self.key.scopes


def _unauthorized(message: str) -> ApiError:
    return ApiError("unauthorized", message, headers=_UNAUTHORIZED_HEADERS)


def _authenticate(request: Request, session: Session) -> Principal:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized("missing API key; send 'Authorization: Bearer pm_live_...'")
    if not token.startswith(KEY_PREFIX):
        raise _unauthorized("invalid API key")

    key_hash = hash_key(token)
    found = repo.api_keys.find_active_by_hash(session, key_hash)
    # The lookup is by hash already; the constant-time compare is belt and braces
    # so nothing about a near-miss leaks through timing.
    if found is None or not hashes_match(found[0].key_hash, key_hash):
        raise _unauthorized("invalid or revoked API key")

    key, tenant = found
    if tenant.status == "cancelled":
        raise ApiError("forbidden", "this account has been cancelled")

    repo.api_keys.touch_last_used(session, tenant.id, key.id)
    return Principal(tenant=tenant, key=key)


async def authenticate(request: Request, session: SessionDep) -> Principal:
    principal = await run_in_threadpool(_authenticate, request, session)
    # Set here, on the request's own task, so the handler's logs and the access
    # log both carry it. Set inside the worker thread it would be lost.
    tenant_id_var.set(str(principal.tenant.id))
    return principal


PrincipalDep = Annotated[Principal, Depends(authenticate)]


def require_scope(scope: str) -> Callable[[Principal], Principal]:
    def dependency(principal: PrincipalDep) -> Principal:
        if not principal.has_scope(scope):
            raise ApiError("forbidden", f"this API key lacks the '{scope}' scope")
        return principal

    return dependency


CanMine = Annotated[Principal, Depends(require_scope("mine"))]
CanRead = Annotated[Principal, Depends(require_scope("read"))]
CanManageKeys = Annotated[Principal, Depends(require_scope("keys"))]
CanManageBilling = Annotated[Principal, Depends(require_scope("billing"))]
