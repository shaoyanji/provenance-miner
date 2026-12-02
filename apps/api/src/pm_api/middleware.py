"""Request-scoped plumbing, as one pure ASGI middleware.

* assigns the request id and puts ``X-Request-Id`` on every response;
* enforces the request body cap (spec section 9: body <= 8 MB);
* turns any unhandled exception into the standard ``internal_error`` shape;
* emits one structured access-log line per request.
"""

from __future__ import annotations

import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pmcloud.logging import request_id_var, tenant_id_var

from .errors import REQUEST_ID_HEADER, error_response

logger = logging.getLogger("pm_api.access")

# A caller-supplied id is honoured only if it is short and boring, so it can be
# logged and echoed without becoming an injection vector.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class _BodyTooLarge(Exception):
    pass


def new_request_id() -> str:
    return "req_" + uuid.uuid4().hex


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        supplied = headers.get(REQUEST_ID_HEADER, "")
        request_id = supplied if _SAFE_REQUEST_ID.match(supplied) else new_request_id()
        scope.setdefault("state", {})["request_id"] = request_id
        id_token = request_id_var.set(request_id)
        tenant_token = tenant_id_var.set(None)

        started = time.perf_counter()
        status = 500
        response_started = False
        received = 0

        async def send_wrapper(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        async def receive_wrapper() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    raise _BodyTooLarge
            return message

        async def reject_too_large() -> None:
            response = error_response(
                "validation_error",
                f"request body exceeds the {self.max_body_bytes} byte limit",
                413,
            )
            await response(scope, receive, send_wrapper)

        try:
            declared = headers.get("content-length", "")
            if declared.isdigit() and int(declared) > self.max_body_bytes:
                await reject_too_large()
                return
            try:
                await self.app(scope, receive_wrapper, send_wrapper)
            except _BodyTooLarge:
                if response_started:
                    raise
                await reject_too_large()
            except Exception:
                logger.exception("unhandled error")
                if response_started:
                    raise
                response = error_response("internal_error", "internal server error", 500)
                await response(scope, receive, send_wrapper)
        finally:
            logger.info(
                "request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            tenant_id_var.reset(tenant_token)
            request_id_var.reset(id_token)
