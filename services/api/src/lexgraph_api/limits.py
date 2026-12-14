"""Request body limit, enforced before a body is buffered (declared or streamed).

The web proxy enforces the same limit (``services/web/nginx.conf``); this one also holds for
callers that reach the API directly. ``/mcp`` has its own lower limit.
"""

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 2 * 1024 * 1024
_DETAIL = f"the request body exceeds {MAX_BODY_BYTES} bytes"


def _declared(scope: Scope) -> int:
    value = dict(scope.get("headers", [])).get(b"content-length", b"")
    return int(value) if value.isdigit() else 0


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if _declared(scope) > MAX_BODY_BYTES:
            await JSONResponse({"detail": _DETAIL}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def limited() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                raise HTTPException(413, _DETAIL)  # rendered by the app's exception handler
            return message

        await self.app(scope, limited, send)
