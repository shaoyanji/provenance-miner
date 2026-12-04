from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Response

from pmcloud import repositories as repo

from ..deps import CanManageKeys, SessionDep
from ..errors import ApiError
from ..schemas import KeyCreate, KeyCreated, KeyList, KeyOut

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/keys", tags=["keys"])


@router.post("", status_code=201, response_model=KeyCreated)
def create_key(body: KeyCreate, principal: CanManageKeys, session: SessionDep) -> KeyCreated:
    """Create an API key. The plaintext is in this response and nowhere else, ever."""
    scopes = sorted(set(body.scopes))
    escalation = sorted(set(scopes) - set(principal.key.scopes))
    if escalation:
        raise ApiError(
            "forbidden",
            f"a key cannot grant scopes it does not hold: {', '.join(escalation)}",
        )
    key, plaintext = repo.api_keys.create(
        session, principal.tenant.id, name=body.name, scopes=scopes
    )
    logger.info("api key created", extra={"key_id": str(key.id), "scopes": scopes})
    return KeyCreated(**KeyOut.model_validate(key).model_dump(), key=plaintext)


@router.get("", response_model=KeyList)
def list_keys(principal: CanManageKeys, session: SessionDep) -> KeyList:
    keys = repo.api_keys.list_for_tenant(session, principal.tenant.id)
    return KeyList(data=[KeyOut.model_validate(k) for k in keys])


@router.delete("/{key_id}", status_code=204)
def revoke_key(key_id: uuid.UUID, principal: CanManageKeys, session: SessionDep) -> Response:
    """Revoke a key. It stops authenticating immediately; the row is kept for audit."""
    if not repo.api_keys.revoke(session, principal.tenant.id, key_id):
        raise ApiError("not_found", "key not found")
    logger.info("api key revoked", extra={"key_id": str(key_id)})
    return Response(status_code=204)
